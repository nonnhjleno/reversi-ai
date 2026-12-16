"""Environment Calibrationの純粋集計と固定深度Smokeを確認する。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness import openings, referee
from tools import environment_calibration_measure as calibration, research_assets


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


def test_fixed_depth_search_matches_candidates_on_distinct_smoke_position() -> None:
    """公開凍結ZIPのworkerを使い、未使用局面でF/MTの探索応答を照合する。"""
    research_assets.preflight_test(
        'tests/test_environment_calibration_measure.py::'
        'test_fixed_depth_search_matches_candidates_on_distinct_smoke_position'
    )
    frozen, _ = calibration._frozen()
    entry = json.loads(calibration.SMOKE_POSITIONS.read_text(encoding='utf-8'))['entries'][0]
    frozen_result = calibration._launch_fixed('F', frozen, entry)
    mt_result = calibration._launch_fixed('MT', frozen, entry)
    for field in ('move', 'value', 'completed_depth', 'nodes', 'leaves'):
        assert frozen_result[field] == mt_result[field]
    assert frozen_result['completed_depth'] == calibration.P2_DEPTH


def test_actual_genmove_smoke_runs_both_candidates_in_separate_processes(
    tmp_path: Path,
) -> None:
    """公開凍結ZIPと現行候補が別Player processで合法なgenmoveを返す。"""
    research_assets.preflight_test(
        'tests/test_environment_calibration_measure.py::'
        'test_actual_genmove_smoke_runs_both_candidates_in_separate_processes'
    )
    frozen, config = calibration._frozen()
    frozen_dir = calibration._extract_frozen(tmp_path, frozen, config)
    entry = json.loads(calibration.SMOKE_POSITIONS.read_text(encoding='utf-8'))['entries'][0]
    traces = tmp_path / 'traces'
    traces.mkdir()
    results = {
        candidate: calibration._player_probe(candidate, entry, frozen_dir, traces, 'test-smoke')
        for candidate in ('F', 'MT')
    }
    assert results['F']['pid'] != results['MT']['pid']
    assert results['F']['depth_metrics'] is None
    assert isinstance(results['MT']['depth_metrics'], dict)
    assert results['MT']['depth_metrics']['completed_depth'] >= 1
    legal = set(referee.legal_moves(entry['board'], entry['to_move']))
    for result in results.values():
        x, y = (int(value) for value in result['response'][0].split())
        assert (x, y) in legal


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
