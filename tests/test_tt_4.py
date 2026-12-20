"""TT-4の実行順と再開時の証拠照合を検査する。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools import speed_1, tt_4


def test_schedule_rotates_and_reverses_without_losing_conditions() -> None:
    """登録した4条件が局面・反復ごとに一度ずつ現れる。"""
    rows = list(tt_4._schedule(['x', 'y'], 2))
    assert rows == [
        ('x', 0, ['A', 'B', 'C', 'D']),
        ('y', 0, ['B', 'C', 'D', 'A']),
        ('x', 1, ['A', 'D', 'C', 'B']),
        ('y', 1, ['B', 'A', 'D', 'C']),
    ]


def test_trial_reuses_complete_and_rejects_changed_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """完了試行を再実行せず、後から変わった証拠を拒否する。"""
    calls: list[str] = []

    def worker(
        output: Path,
        plan: dict[str, object],
        position: speed_1._Position,
        label: str,
        budget: str,
        mode: str,
        repeat: int,
    ) -> None:
        """1試行の代わりに固定ファイルを保存する。"""
        calls.append(label)
        (output / 'sample.json').write_text('{"value":1}', encoding='utf-8')

    monkeypatch.setattr(speed_1, '_trial', worker)
    position: speed_1._Position = {
        'id': 'SQ-001',
        'split': 'development',
        'board': ['E' * 8] * 8,
        'to_move': 'B',
    }
    plan: dict[str, object] = {
        'tt_common': {},
        'conditions': {'A': {'tt': {'tt_capacity': 0}, 'speed_options': []}},
    }
    first = tt_4._trial(tmp_path, 'stage', 'A', position, 0, 'fixed6.5', 'plain', plan)
    second = tt_4._trial(tmp_path, 'stage', 'A', position, 0, 'fixed6.5', 'plain', plan)
    assert first == second
    assert calls == ['A']
    (first / 'sample.json').write_text('{"value":2}', encoding='utf-8')
    with pytest.raises(ValueError, match='completed_trial_changed'):
        tt_4._trial(tmp_path, 'stage', 'A', position, 0, 'fixed6.5', 'plain', plan)


def test_trial_preserves_incomplete_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """中断済みディレクトリを上書きせず、次の試行番号を使う。"""

    def worker(
        output: Path,
        plan: dict[str, object],
        position: speed_1._Position,
        label: str,
        budget: str,
        mode: str,
        repeat: int,
    ) -> None:
        """成功した新試行を最小の証拠で表す。"""
        (output / 'sample.json').write_text('{}', encoding='utf-8')

    monkeypatch.setattr(speed_1, '_trial', worker)
    position: speed_1._Position = {
        'id': 'SQ-001',
        'split': 'development',
        'board': ['E' * 8] * 8,
        'to_move': 'B',
    }
    plan: dict[str, object] = {
        'tt_common': {},
        'conditions': {'A': {'tt': {'tt_capacity': 0}, 'speed_options': []}},
    }
    old = tmp_path / 'stage' / 'A' / 'SQ-001-0' / 'try-00'
    old.mkdir(parents=True)
    (old / 'partial.txt').write_text('previous error', encoding='utf-8')
    result = tt_4._trial(tmp_path, 'stage', 'A', position, 0, 'fixed6.5', 'plain', plan)
    assert result.name == 'try-01'
    assert (old / 'partial.txt').read_text(encoding='utf-8') == 'previous error'
