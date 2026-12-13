"""開発用ペアの順序、排他、破損検知と再取得を検証する。"""

from pathlib import Path
from time import sleep

import pytest

from tools import development_pairs


def _collect(attempt: Path, case: str) -> str:
    """終了順を予定順と変え、再開で照合する証拠を書く。"""
    if case == 'first':
        sleep(0.2)
    (attempt / 'raw.txt').write_text(case, encoding='utf-8')
    return case


def _verify(attempt: Path, case: str) -> str:
    """生データが予定された対局に属することを照合する。"""
    if (attempt / 'raw.txt').read_text(encoding='utf-8') != case:
        raise ValueError('wrong_case')
    return case


def _interrupt(attempt: Path, case: str) -> str:
    """一つ目のペアを完了し、二つ目を証拠の保存中に中断する。"""
    _collect(attempt, case)
    if case == 'second':
        raise KeyboardInterrupt
    return case


def test_parallel_order_and_reuse(tmp_path: Path):
    """完了順にかかわらず予定順で集計し、再開時の再取得を防ぐ。"""
    root = tmp_path / 'evaluation'
    tasks = {'01-ridge': 'first', '02-nn': 'second'}
    expected = ['first', 'second']
    assert development_pairs.run_pairs(root, tasks, {}, _collect, _verify, workers=2) == expected
    markers = sorted(root.glob('*/*/complete.json'))
    assert len(markers) == 2
    assert (
        development_pairs.run_pairs(root, tasks, {}, _interrupt, _verify, workers=2, resume=True)
        == expected
    )
    assert sorted(root.glob('*/*/complete.json')) == markers
    with pytest.raises(ValueError, match='pair_schedule_changed'):
        development_pairs.run_pairs(root, tasks, {}, _collect, _verify, workers=1, resume=True)


def test_partial_and_damaged_trials_are_preserved(tmp_path: Path):
    """未完了とハッシュ不一致を集計から除き、元の証拠を維持して再取得する。"""
    root = tmp_path / 'evaluation'
    tasks = {'01-ridge': 'first', '02-nn': 'second'}
    with pytest.raises(KeyboardInterrupt):
        development_pairs.run_pairs(root, tasks, {}, _interrupt, _verify, workers=1)
    (complete,) = root.glob('*/*/complete.json')
    (partial,) = root.glob('*/*/error.json')
    damaged = complete.parent / 'raw.txt'
    damaged.write_text('damaged', encoding='utf-8')
    assert development_pairs.run_pairs(
        root, tasks, {}, _collect, _verify, workers=1, resume=True
    ) == ['first', 'second']
    assert damaged.read_text(encoding='utf-8') == 'damaged'
    assert partial.is_file()
    assert len(list(root.glob('*/*/complete.json'))) == 3
    assert len(list(root.glob('*/*/rejected_attempts.json'))) == 1


def test_live_pair_lease_prevents_second_acquisition(tmp_path: Path):
    """前のワーカーがロックを保持しているとき、同じペアを開始しない。"""
    root = tmp_path / 'evaluation'
    tasks = {'01-ridge': 'first'}
    development_pairs.run_pairs(root, tasks, {}, _collect, _verify, workers=1)
    with development_pairs._lease(root / '01-ridge/pair.lock'):
        with pytest.raises((OSError, RuntimeError)):
            development_pairs.run_pairs(root, tasks, {}, _collect, _verify, workers=1, resume=True)
    assert len(list(root.glob('*/*/complete.json'))) == 1


def test_completed_environment_ineligible_attempt_is_preserved_and_not_reused(tmp_path: Path):
    calls = []

    def collect(attempt: Path, case: str) -> str:
        calls.append(attempt.name)
        _collect(attempt, f'{case}-{len(calls)}')
        return f'{case}-{len(calls)}'

    def verify(attempt: Path, _case: str) -> str:
        return (attempt / 'raw.txt').read_text(encoding='utf-8')

    root = tmp_path / 'pairs'
    root.mkdir()
    assert (
        development_pairs._pair(
            ('01-ridge', 'case'),
            root=root,
            collect=collect,
            verify=verify,
            environment=None,
            workers=1,
        )
        == 'case-1'
    )
    first = next(root.glob('01-ridge/*/complete.json')).parent
    original = first.joinpath('raw.txt').read_bytes()

    assert (
        development_pairs._pair(
            ('01-ridge', 'case'),
            root=root,
            collect=collect,
            verify=verify,
            environment=None,
            workers=1,
            reuse_completed=lambda _attempt, result: result == 'case-2',
        )
        == 'case-2'
    )

    assert first.joinpath('raw.txt').read_bytes() == original
    assert len(list(root.glob('01-ridge/*/complete.json'))) == 2
