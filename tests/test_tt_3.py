"""TT-3のHash Move Ordering・値再利用・反復間再利用の契約を検証する。"""

from __future__ import annotations

import pytest

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tests.test_ai_phase3 import CASES
from tests.test_ai_phase8 import _oracle
from tests.test_ordering_1 import position
from tests.test_tt_2b import _key_for
from tools import tt_1

EVALUATOR = manual_evaluation.evaluator('manual-mobility')
BASE_TT = {
    'tt_capacity': 1024,
    'tt_key_mode': 'packed',
    'tt_replacement': 'always',
    'tt_ways': 1,
    'tt_min_probe_depth': 2,
    'tt_min_store_depth': 2,
}
CONDITIONS = {
    's0': {},
    's1': {**BASE_TT, 'tt_value_reuse': True, 'tt_move_ordering': False},
    's2': {
        **BASE_TT,
        'tt_value_reuse': False,
        'tt_move_ordering': True,
        'tt_iteration_reuse': False,
    },
    's3': {
        **BASE_TT,
        'tt_value_reuse': True,
        'tt_move_ordering': True,
        'tt_iteration_reuse': False,
    },
    's4': {
        **BASE_TT,
        'tt_value_reuse': True,
        'tt_move_ordering': True,
        'tt_iteration_reuse': True,
    },
}


def _legal(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """独立refereeの合法手列挙を返す。"""
    return tuple(referee.legal_moves(rows, color))


def _search(
    rows: ai_engine.BoardRows,
    color: str,
    depth: int,
    *,
    options: dict[str, object] | None = None,
    clock=None,
    iterations: list[timed_search.Iteration] | None = None,
    ordering_stats: timed_search.OrderingDiagnostics | None = None,
    hash_stats: timed_search.HashMoveDiagnostics | None = None,
) -> tuple[timed_search.TimedResult, ai_engine.TTDiagnostics]:
    """Bitboard・W0評価で探索し、結果とTT診断を返す。"""
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    stats = ai_engine.TTDiagnostics()
    result = timed_search.search_iterative(
        rows,
        color,
        legal,
        _legal,
        referee.apply_move,
        command_received_ns=0,
        policy=timed_search.ResponsePolicy(max_depth=depth),
        clock=clock if clock is not None else lambda: 0,
        tt_stats=stats,
        iterations=iterations,
        ordering_stats=ordering_stats,
        move_ordering='adap-d3-ekh-m1',
        board_backend='bitboard',
        bitboard_evaluator=EVALUATOR,
        hash_move_stats=hash_stats,
        **(options or {}),
    )
    return result, stats


@pytest.mark.parametrize(
    'mode', ['object', 'packed', 'dict', 'light', 'intkey', 'mixed', 'parallel', 'compact']
)
def test_move_for_depth_filter_and_hit_accounting(mode: str) -> None:
    """全キー方式で保存深度の一致だけを任意条件にでき、取得数を記録する。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(8, stats, key_mode=mode, replacement='always', ways=1)
    black, white, turn = 0x00FF00FF, 0xFF00FF00, 'B'
    key = _key_for(mode, black, white, turn)
    other = _key_for(mode, black, white, 'W')
    index = table.index(key)
    table.store(index, key, 2, 1.5, None, (3, 2))
    assert table.move_for(index, key) == (3, 2)
    assert table.last_move_depth() == 2
    assert table.move_for(index, key, depth=2) == (3, 2)
    assert table.last_move_depth() == 2
    assert table.move_for(index, key, depth=3) is None
    assert table.last_move_depth() is None
    assert table.move_for(table.index(other), other, depth=2) is None
    assert (stats.move_lookups, stats.move_hits) == (4, 2)
    table.store(index, key, 1, 2.5, None, (2, 3))
    assert table.move_for(index, key, depth=2) is None
    assert table.move_for(index, key, depth=1) == (2, 3)
    assert table.last_move_depth() == 1


def test_tt3_options_reject_non_bool_and_invalid_diagnostics() -> None:
    """値再利用・反復間再利用・Hash Move診断の不正型を拒否する。"""
    rows, color = position(953, 12)
    for name in ('tt_value_reuse', 'tt_iteration_reuse'):
        with pytest.raises(ValueError, match='invalid_search_order_or_clock'):
            _search(rows, color, 2, options={name: 1})
    with pytest.raises(ValueError, match='invalid_search_order_or_clock'):
        _search(rows, color, 2, hash_stats=object())  # type: ignore[arg-type]


@pytest.mark.parametrize('label', ['s0', 's1', 's2', 's3', 's4'])
def test_fixed_depths_one_through_six_match_independent_oracle(label: str) -> None:
    """PASSを含む終盤fixtureでD1〜D6の値・着手が独立oracleと一致する。"""
    fixture = tt_1._endgame_fixtures()[0]
    rows = tuple(str(row) for row in fixture['board'])
    color = str(fixture['to_move'])

    def evaluate(board: ai_engine.BoardRows, turn: str) -> float:
        """独立oracle用にW0の黒視点値を返す。"""
        return EVALUATOR(bitboard.BitPosition.from_rows(board), turn)

    for depth in range(1, 7):
        oracle_value, oracle_move = _oracle(rows, color, depth, evaluate)
        expected_value = oracle_value if color == 'B' else -oracle_value
        result, _ = _search(rows, color, depth, options=CONDITIONS[label])
        assert (result.move, result.value, result.completed_depth) == (
            oracle_move,
            expected_value,
            depth,
        )


def test_fixed_depth_match_on_tie_position_and_pass_terminal_cases() -> None:
    """同点規則・パス・空きのある終局で全TT-3条件がTT無効と一致する。"""
    fixture = tt_1._endgame_fixtures()[2]
    rows = tuple(str(row) for row in fixture['board'])
    color = str(fixture['to_move'])
    reference, _ = _search(rows, color, 4, options=CONDITIONS['s0'])
    for label in ('s1', 's2', 's3', 's4'):
        actual, stats = _search(rows, color, 4, options=CONDITIONS[label])
        assert (actual.move, actual.value, actual.completed_depth) == (
            reference.move,
            reference.value,
            reference.completed_depth,
        )
        assert stats.probes > 0 or label == 's2'
    for case in ('pass', 'terminal_with_empty'):
        case_rows = tuple(CASES[case]['rows'])
        for turn in ('B', 'W'):
            off, _ = _search(case_rows, turn, 4, options=CONDITIONS['s0'])
            for label in ('s2', 's3', 's4'):
                actual, _ = _search(case_rows, turn, 4, options=CONDITIONS[label])
                assert (actual.move, actual.value, actual.completed_depth) == (
                    off.move,
                    off.value,
                    off.completed_depth,
                )


def test_hmo_only_disables_value_reuse_but_uses_legal_stored_moves() -> None:
    """Hash Move Ordering単独は値照会なしで合法な保存手を先頭探索する。"""
    rows, color = position(953, 12)
    reference, _ = _search(rows, color, 5, options=CONDITIONS['s0'])
    hash_stats = timed_search.HashMoveDiagnostics()
    result, stats = _search(rows, color, 5, options=CONDITIONS['s2'], hash_stats=hash_stats)
    assert (result.move, result.value, result.completed_depth) == (
        reference.move,
        reference.value,
        reference.completed_depth,
    )
    assert stats.probes == 0 and stats.stores > 0
    assert hash_stats.lookups > 0 and hash_stats.hits > 0
    assert hash_stats.legal == hash_stats.hits and hash_stats.illegal == 0
    assert hash_stats.first_explored == hash_stats.legal
    assert hash_stats.first_cutoffs > 0
    assert hash_stats.duplicate_moves_avoided == hash_stats.legal
    assert hash_stats.cross_iteration_hits == 0
    assert hash_stats.same_iteration_hits == hash_stats.hits


def test_value_reuse_and_iteration_reuse_are_independent_and_preserve_values() -> None:
    """値再利用・同一反復内HMO・反復間HMOの効果を分離して値一致を保つ。"""
    rows, color = position(953, 12)
    reference, _ = _search(rows, color, 5, options=CONDITIONS['s0'])
    for label in ('s1', 's2', 's3', 's4'):
        result, _ = _search(rows, color, 5, options=CONDITIONS[label])
        assert (result.move, result.value, result.completed_depth) == (
            reference.move,
            reference.value,
            reference.completed_depth,
        )

    s3_stats = timed_search.HashMoveDiagnostics()
    _, s3_tt = _search(rows, color, 5, options=CONDITIONS['s3'], hash_stats=s3_stats)
    assert s3_tt.exact + s3_tt.lower + s3_tt.upper > 0
    assert s3_stats.same_iteration_hits > 0
    assert s3_stats.cross_iteration_hits == 0

    cross_stats = timed_search.HashMoveDiagnostics()
    cross_result, _ = _search(rows, color, 5, options=CONDITIONS['s4'], hash_stats=cross_stats)
    assert cross_stats.cross_iteration_hits > 0
    assert cross_result.value == reference.value


def test_illegal_stored_move_is_rejected_and_counted(monkeypatch) -> None:
    """合法手でないTT最善手は探索に使わず、不正候補として診断へ残す。"""
    rows, color = position(953, 12)
    legal = _legal(rows, color)
    illegal = next((y, x) for y in range(8) for x in range(8) if (y, x) not in legal)
    baseline, _ = _search(rows, color, 4, options=CONDITIONS['s4'])
    original = ai_engine._TranspositionTable.move_for

    def bad_move_for(self, index, key, *, depth=None):
        move = original(self, index, key, depth=depth)
        return illegal if move is not None else None

    monkeypatch.setattr(ai_engine._TranspositionTable, 'move_for', bad_move_for)
    hash_stats = timed_search.HashMoveDiagnostics()
    result, _ = _search(rows, color, 4, options=CONDITIONS['s4'], hash_stats=hash_stats)
    assert (result.move, result.value, result.completed_depth) == (
        baseline.move,
        baseline.value,
        baseline.completed_depth,
    )
    assert result.move in legal
    assert hash_stats.hits > 0 and hash_stats.illegal == hash_stats.hits
    assert hash_stats.legal == 0 and hash_stats.first_explored == 0
    assert hash_stats.first_cutoffs == 0


def test_store_window_is_kept_when_value_reuse_is_disabled(monkeypatch) -> None:
    """値再利用なしのHMO探索でも探査窓をTTへ渡し、境界値をEXACTにしない。"""
    rows, color = position(953, 12)
    stored: list[tuple[float, tuple[float, float] | None]] = []

    original = ai_engine._TranspositionTable.store

    def record_store(self, index, key, depth, value, window, move=None):
        stored.append((value, window))
        return original(self, index, key, depth, value, window, move)

    monkeypatch.setattr(ai_engine._TranspositionTable, 'store', record_store)
    result, stats = _search(rows, color, 5, options=CONDITIONS['s2'])
    assert result.completed_depth == 5 and stats.stores > 0
    assert any(window is not None for _, window in stored)
    assert any(
        window is not None and (value <= window[0] or value >= window[1])
        for value, window in stored
    )


def test_interrupted_iteration_keeps_last_complete_value_with_tt3() -> None:
    """TT-3利用中も途中中断では最後に完了した反復だけを返す。"""
    rows, color = position(951, 10)
    baseline, _ = _search(rows, color, 1, options=CONDITIONS['s4'])
    steps: list[timed_search.Iteration] = []
    ticks = 0

    def clock() -> int:
        """D1完了後のD2以降で期限を発火する。"""
        nonlocal ticks
        if not steps:
            return 0
        ticks += 1
        return 6_500_000_000 if ticks >= 5 else 0

    hash_stats = timed_search.HashMoveDiagnostics()
    result, _ = _search(
        rows,
        color,
        3,
        options=CONDITIONS['s4'],
        clock=clock,
        iterations=steps,
        hash_stats=hash_stats,
    )
    assert (result.move, result.value, result.completed_depth) == (
        baseline.move,
        baseline.value,
        1,
    )
    assert result.max_depth_started == 2
    assert result.stop_reason in ('time_limit', 'new_depth_deadline')
    assert steps and steps[0].completed and not steps[-1].completed
    assert steps[-1].move is None and steps[-1].value is None
