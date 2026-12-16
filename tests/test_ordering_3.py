"""Ordering-3の品質ゲート・性能canary・集計表示を検証する。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tools import experiment_environment, ordering_3


def _write_quality_report(
    root: Path,
    *,
    passed: bool = True,
    failed_step: str | None = None,
    forced_hash: str | None = None,
) -> Path:
    """一時ルートに品質レポートと対応するsourceを書き、レポート置き場を返す。"""
    source = root / 'harness/source.py'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b'source-bytes')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if forced_hash is not None:
        digest = forced_hash
    steps = [
        {
            'name': name,
            'command': [f'internal:{name}'],
            'exit_code': 0 if name != failed_step else 1,
            'seconds': 0.0,
            'log': f'{name}.txt',
            'error': None if name != failed_step else 'failed',
            'passed': name != failed_step,
        }
        for name in ordering_3.QUALITY_STEPS
    ]
    report = {
        'report_kind': 'quality_gate',
        'format_version': 1,
        'passed': passed,
        'planned_steps': [step['name'] for step in steps],
        'steps': steps,
        'model_errors': [],
        'environment': {},
        'source_hashes': {'harness/source.py': digest},
        'source_hashes_end': {'harness/source.py': digest},
    }
    report_dir = root / 'evaluation_results/quality-test'
    report_dir.mkdir(parents=True)
    (report_dir / 'quality.json').write_text(json.dumps(report), encoding='utf-8')
    return report_dir


def test_quality_evidence_accepts_passed_report(tmp_path: Path) -> None:
    """全step PASSかつsource hash一致の品質レポートを採用する。"""
    _write_quality_report(tmp_path)
    evidence = ordering_3._quality_evidence(
        {'quality': {'report': 'evaluation_results/quality-test'}}, root=tmp_path
    )
    assert evidence['run'] == 'quality-test'
    assert evidence['source_files'] == 1
    assert evidence['report_sha256']


@pytest.mark.parametrize(
    'kwargs',
    [
        {'passed': False},
        {'failed_step': 'pytest'},
        {'forced_hash': '0' * 64},
    ],
)
def test_quality_evidence_rejects_invalid_report(tmp_path: Path, kwargs: dict[str, object]) -> None:
    """FAIL・step失敗・現在sourceとのhash不一致を本番起動条件にしない。"""
    _write_quality_report(tmp_path, **kwargs)
    with pytest.raises(ValueError):
        ordering_3._quality_evidence(
            {'quality': {'report': 'evaluation_results/quality-test'}}, root=tmp_path
        )


def test_quality_evidence_requires_registered_report(tmp_path: Path) -> None:
    """品質レポートの登録が無い設定を拒否する。"""
    with pytest.raises(ValueError, match='quality gate evidence is required'):
        ordering_3._quality_evidence({}, root=tmp_path)


def _sample(
    *, startup: float = 1.0, cpu: float = 0.020, error: str | None = None
) -> dict[str, object]:
    return {
        'startup_s': startup,
        'cpu_median_s': cpu,
        'cpu_samples_s': [cpu],
        'error': error,
        'at': 'test',
    }


def test_canary_faults_distinguishes_absolute_and_relative_slowdown() -> None:
    """起動上限・絶対CPU上限・基準比を別々のfaultとして判定する。"""
    canary = ordering_3.CANARY_DEFAULTS
    reference = {'median_s': 0.020}
    assert ordering_3._canary_faults(_sample(), reference, canary) == []
    assert ordering_3._canary_faults(_sample(startup=3.01), reference, canary) == ['startup_slow']
    assert ordering_3._canary_faults(_sample(cpu=0.051), reference, canary) == ['cpu_slow']
    assert ordering_3._canary_faults(_sample(cpu=0.045), reference, canary) == ['cpu_slow_relative']
    assert ordering_3._canary_faults(_sample(error='timeout'), reference, canary) == [
        'startup_error'
    ]


def test_measure_reference_stops_after_persistent_degradation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """劣化試料しか得られない場合は本番を開始せずEnvironmentStopにする。"""
    monkeypatch.setattr(ordering_3, '_canary_sample', lambda work, runtime: _sample(cpu=0.060))
    monkeypatch.setattr(ordering_3, 'sleep', lambda seconds: None)
    with pytest.raises(experiment_environment.EnvironmentStop, match='performance_degraded'):
        ordering_3._measure_reference(tmp_path, tmp_path, ordering_3.CANARY_DEFAULTS)


def test_canary_limits_rejects_relaxed_threshold() -> None:
    """登録済みの安全域から緩めた閾値を設定として受け付けない。"""
    value = dict(ordering_3.CANARY_DEFAULTS)
    value['cpu_cap_s'] = 0.5
    with pytest.raises(ValueError, match='safety envelope'):
        ordering_3._validate_canary(value)


def test_analysis_separates_fault_labels_from_error_records(tmp_path: Path) -> None:
    """診断表示がfaultラベル延べ数と実エラー記録数を混同しない。"""
    config = {
        'experiment': '20261216-04',
        'smoke_experiment': '20261216-05',
        'statistics': {'replicates': 10, 'confidence': 0.95},
        'seeds': {'bootstrap': 1},
        'matchups': [{'key': 's1', 'a': 'static', 'b': 'killer'}],
    }
    job = {'key': '01-s1', 'matchup': 's1'}
    attempt = tmp_path / 'pairs/01-s1/attempt'
    attempt.mkdir(parents=True)
    (attempt / 'complete.json').write_text('{}', encoding='utf-8')
    (attempt / 'pair-result.json').write_text(
        json.dumps(
            {
                'status': 'diagnostic',
                'legs': [],
                'over7': 0,
                'over6_5': 0,
                'faults': ['timeout', 'incomplete'],
                'errors': [{'leg': 0, 'error': 'timeout'}],
            }
        ),
        encoding='utf-8',
    )
    payload = ordering_3._analysis(config, [job], [{}], tmp_path, '0' * 64)
    assert payload['protocol']['fault_labels'] == 2
    assert payload['protocol']['error_records'] == 1
    text = (tmp_path / 'analysis.md').read_text(encoding='utf-8')
    assert 'faultラベル延べ: 2件' in text
    assert '実エラー記録: 1件' in text
