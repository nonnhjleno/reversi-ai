"""Environment Calibrationの純粋集計と固定深度Smokeを確認する。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness import openings
from tools import environment_calibration_measure as calibration


def test_calibration_position_sets_are_development_and_disjoint() -> None:
    """実験局面とSmoke局面が開発用で、D4対称重複を持たないことを確認する。"""
    production = json.loads(calibration.POSITIONS.read_text(encoding='utf-8'))
    smoke = json.loads(calibration.SMOKE_POSITIONS.read_text(encoding='utf-8'))
    assert production['purpose'] == smoke['purpose'] == 'development'
    production_orbits = {entry['orbit_id'] for entry in production['entries']}
    smoke_orbits = {entry['orbit_id'] for entry in smoke['entries']}
    assert len(production_orbits) == len(production['entries']) == 4
    assert len(smoke_orbits) == len(smoke['entries']) == 2
    assert production_orbits.isdisjoint(smoke_orbits)
    for entry in [*production['entries'], *smoke['entries']]:
        openings.validate_entry(
            {key: entry[key] for key in ('case_id', 'orbit_id', 'moves', 'board', 'to_move')},
            entry['placements'],
        )


def test_stats_report_empty_and_distribution_values() -> None:
    """中央値、p95、端点、標準偏差、CVを固定定義で集計する。"""
    assert calibration._stats([])['count'] == 0
    result = calibration._stats([1.0, 2.0, 3.0, 4.0, 5.0])
    assert result['count'] == 5
    assert result['median'] == 3.0
    assert result['p95'] == 5.0
    assert result['minimum'] == 1.0
    assert result['maximum'] == 5.0
    assert result['coefficient_of_variation'] == 0.47140452079103173


def test_symmetric_ratio_is_order_independent() -> None:
    """CPU比は候補の順序に依存せず、1.20境界を含まない。"""
    assert calibration._sym_ratio(10.0, 12.0) == 1.2
    assert calibration._sym_ratio(12.0, 10.0) == 1.2


def test_current_process_policy_is_readable_without_changing_it() -> None:
    """環境依存の優先度値を固定せず、読み取り前後の値が不変と確認する。"""
    before = calibration._process_policy()
    policy = calibration._process_policy()
    after = calibration._process_policy()
    assert policy == before == after
    assert isinstance(policy['process_affinity_mask'], int)
    assert policy['process_affinity_mask'] > 0


def test_process_policy_reads_non_normal_priority_without_changing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal以外の優先度もそのまま読み取り、環境適合性判定と分離する。"""

    def set_affinity_masks(_handle, process_mask, system_mask):
        process_mask._obj.value = 3
        system_mask._obj.value = 7
        return 1

    kernel = SimpleNamespace(
        GetCurrentProcess=Mock(return_value=1),
        GetPriorityClass=Mock(return_value=0x4000),
        GetProcessAffinityMask=Mock(side_effect=set_affinity_masks),
    )
    monkeypatch.setattr(calibration.ctypes, 'WinDLL', lambda *args, **kwargs: kernel)

    policy = calibration._process_policy()

    assert policy == {
        'priority_class': 0x4000,
        'process_affinity_mask': 3,
        'system_affinity_mask': 7,
    }


@pytest.mark.parametrize('priority_class', [0x4000, 0x80])
def test_non_normal_priority_is_rejected_by_experiment_contract(
    priority_class: int,
) -> None:
    """Normal以外の環境値を正式実験の開始条件が拒否する。"""
    with pytest.raises(RuntimeError, match='calibration_process_priority_is_not_normal'):
        calibration._require_normal_priority(
            {
                'priority_class': priority_class,
                'process_affinity_mask': 1,
                'system_affinity_mask': 1,
            }
        )
