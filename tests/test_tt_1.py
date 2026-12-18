"""TT-1のBitboard置換表、境界、中断、分離設定を検証する。"""

from __future__ import annotations

import pytest

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tests.test_ai_phase3 import CASES
from tests.test_ai_phase8 import _oracle
from tests.test_ordering_1 import position

EVALUATOR = manual_evaluation.evaluator('manual-mobility')


def _legal(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """独立refereeの合法手列挙を返す。"""
    return tuple(referee.legal_moves(rows, color))


def _search(
    rows: ai_engine.BoardRows,
    color: str,
    depth: int,
    *,
    tt_capacity: int = 0,
    mode: str = 'adap-d3-ekh-m1',
    tt_move_ordering: bool = False,
    clock=None,
    iterations: list[timed_search.Iteration] | None = None,
) -> tuple[timed_search.TimedResult, ai_engine.TTDiagnostics]:
    """Bitboard・W0評価・固定深度で探索し、TT診断と反復を返す。"""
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
        tt_capacity=tt_capacity,
        tt_stats=stats,
        iterations=iterations,
        move_ordering=mode,
        board_backend='bitboard',
        bitboard_evaluator=EVALUATOR,
        tt_move_ordering=tt_move_ordering,
    )
    return result, stats


def test_bitboard_key_distinguishes_position_and_turn() -> None:
    """Bitboardキーは盤面と手番の両方を区別し、実体一致だけを再利用する。"""
    pos = bitboard.BitPosition.from_rows(referee.INITIAL_ROWS)
    other = pos.play('B', (3, 2))
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(8, stats)
    key = (pos, 'B')
    slot = table.index(key)
    table.store(slot, key, 2, 1.5, None, (3, 2))
    assert table.probe(slot, (pos, 'B'), 2, -10, 10) == 1.5
    assert table.probe(slot, (pos, 'W'), 2, -10, 10) is None
    assert table.probe(slot, (other, 'B'), 2, -10, 10) is None
    assert stats.state_hits == 1 and stats.collisions == 2
    assert table.move_for(slot, key) == (3, 2)
    assert table.move_for(slot, (pos, 'W')) is None


def test_bitboard_bound_windows_distinguish_exact_lower_upper() -> None:
    """BitboardキーでもEXACT・LOWER・UPPERを現在の探索窓へ安全な場合だけ返す。"""
    key = (bitboard.BitPosition.from_rows(referee.INITIAL_ROWS), 'B')
    cases = (
        (None, (10.0, 11.0), 2.5, True, 'exact'),
        ((0.0, 2.0), (0.0, 2.0), 2.0, True, 'lower'),
        ((0.0, 2.0), (0.0, 4.0), 2.0, False, None),
        ((2.0, 4.0), (2.0, 4.0), 2.0, True, 'upper'),
        ((2.0, 4.0), (1.0, 4.0), 2.0, False, None),
        ((1.0, 3.0), (3.0, 4.0), 2.5, True, 'exact'),
    )
    for store_window, probe_window, value, accepted, field in cases:
        stats = ai_engine.TTDiagnostics()
        table = ai_engine._TranspositionTable(1, stats)
        slot = table.index(key)
        assert table.probe(slot, key, 2, 1.0, 3.0) is None
        table.store(slot, key, 2, value, store_window, (3, 2))
        hit = table.probe(slot, key, 2, *probe_window)
        assert hit == (value if accepted else None)
        assert table.probe(slot, key, 1, *probe_window) is None
        assert stats.depth_misses == 1
        if field is not None:
            assert getattr(stats, field) == (1 if accepted else 0)
        assert stats.state_hits == 2
        assert table.move_for(slot, key) == (3, 2)


def test_bitboard_collision_replaces_without_reusing_other_state() -> None:
    """容量1で添字が衝突しても、別局面の値を返さない。"""
    pos = bitboard.BitPosition.from_rows(referee.INITIAL_ROWS)
    other = pos.play('B', (3, 2))
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(1, stats)
    first, second = (pos, 'B'), (other, 'B')
    assert table.index(first) == table.index(second) == 0
    table.store(0, first, 3, 4.0, None)
    assert table.probe(0, second, 3, -10, 10) is None
    table.store(0, second, 3, -2.0, None)
    assert table.probe(0, first, 3, -10, 10) is None
    assert table.probe(0, second, 3, -10, 10) == -2.0
    assert (stats.peak_entries, stats.replacements, stats.stores) == (1, 1, 2)


def test_best_move_validation_and_depth_priority() -> None:
    """不正な最善手形状を拒否し、同じ局面では深い値を優先する。"""
    key = (bitboard.BitPosition.from_rows(referee.INITIAL_ROWS), 'B')
    table = ai_engine._TranspositionTable(4, None)
    with pytest.raises(ValueError, match='invalid_tt_move'):
        table.store(0, key, 2, 1.0, None, (8, 0))
    with pytest.raises(ValueError, match='invalid_tt_move'):
        table.store(0, key, 2, 1.0, None, (True, 0))
    table.store(0, key, 2, 1.0, None, (3, 2))
    table.store(0, key, 1, 99.0, None, (2, 3))
    assert table.probe(0, key, 2, -10, 10) == 1.0
    assert table.move_for(0, key) == (3, 2)


def test_tt_off_and_on_match_fixed_depth_reference() -> None:
    """Bitboard固定深度D1〜D4でTT無効・有効・独立参照の値と着手が一致する。"""
    rows = tuple(CASES['late']['rows'])
    color = CASES['late']['color']

    def evaluate(board, turn):
        """独立oracle用にW0の黒視点値を返す。"""
        return EVALUATOR(bitboard.BitPosition.from_rows(board), turn)

    for depth in range(1, 5):
        oracle_value, oracle_move = _oracle(rows, color, depth, evaluate)
        expected_value = oracle_value if color == 'B' else -oracle_value
        off, off_stats = _search(rows, color, depth, tt_capacity=0)
        on, on_stats = _search(rows, color, depth, tt_capacity=1024)
        assert (off.move, off.value, off.completed_depth) == (
            oracle_move,
            expected_value,
            depth,
        )
        assert (on.move, on.value, on.completed_depth) == (off.move, off.value, depth)
        assert off_stats.probes == 0 and on_stats.probes > 0
        assert on_stats.peak_entries <= 1024


@pytest.mark.parametrize('label', ['pass', 'terminal_with_empty'])
@pytest.mark.parametrize('turn', ['B', 'W'])
def test_pass_and_terminal_with_bitboard_tt(label: str, turn: str) -> None:
    """パス・空きのある終局でもTT無効と有効の結果が一致する。"""
    rows = tuple(CASES[label]['rows'])
    off, _ = _search(rows, turn, 4, tt_capacity=0, mode='static')
    on, stats = _search(rows, turn, 4, tt_capacity=1024, mode='static')
    assert (on.move, on.value, on.completed_depth, on.stop_reason) == (
        off.move,
        off.value,
        off.completed_depth,
        off.stop_reason,
    )
    if off.move is None:
        assert stats.probes == 0
    else:
        assert stats.probes > 0


def test_timeout_keeps_last_complete_iteration_with_bitboard_tt() -> None:
    """Bitboard TTの途中中断で未完了反復の値を返さない。"""
    rows, color = position(951, 10)
    baseline, _ = _search(rows, color, 1, tt_capacity=1024)
    steps: list[timed_search.Iteration] = []
    ticks = 0

    def clock() -> int:
        """D1完了後のD2で期限を発火する。"""
        nonlocal ticks
        if not steps:
            return 0
        ticks += 1
        return 6_500_000_000 if ticks >= 5 else 0

    interrupted, stats = _search(
        rows,
        color,
        3,
        tt_capacity=1024,
        clock=clock,
        iterations=steps,
    )
    assert (interrupted.move, interrupted.value, interrupted.completed_depth) == (
        baseline.move,
        baseline.value,
        1,
    )
    assert interrupted.max_depth_started == 2
    assert interrupted.stop_reason in ('time_limit', 'new_depth_deadline')
    assert steps and steps[0].completed and not steps[-1].completed
    assert steps[-1].move is None and steps[-1].value is None
    assert stats.probes > 0


def test_illegal_stored_move_is_not_reused_by_ordering(monkeypatch) -> None:
    """座標として妥当でも現局面の合法手でないTT最善手はOrderingに使わない。"""
    rows, color = position(952, 12)
    baseline, _ = _search(rows, color, 4, tt_capacity=0, tt_move_ordering=False)
    original = ai_engine._TranspositionTable.move_for
    monkeypatch.setattr(
        ai_engine._TranspositionTable,
        'move_for',
        lambda self, index, key: (0, 0) if original(self, index, key) is not None else None,
    )
    result, stats = _search(rows, color, 4, tt_capacity=1024, tt_move_ordering=True)
    assert (result.move, result.value) == (baseline.move, baseline.value)
    assert result.move in _legal(rows, color)
    assert stats.best_move_stores > 0


def test_tt_move_ordering_flag_is_separate_and_preserves_values() -> None:
    """TT最善手Orderingは明示フラグ時だけ有効で、固定深度の値を変えない。"""
    rows, color = position(953, 14)
    off, _ = _search(rows, color, 4, tt_capacity=1024, tt_move_ordering=False)
    on, stats = _search(rows, color, 4, tt_capacity=1024, tt_move_ordering=True)
    assert (on.move, on.value, on.completed_depth) == (
        off.move,
        off.value,
        off.completed_depth,
    )
    assert stats.best_move_stores > 0
    with pytest.raises(ValueError, match='invalid_search_order_or_clock'):
        _search(rows, color, 2, tt_capacity=1024, tt_move_ordering=1)  # type: ignore[arg-type]


def test_tt_validation_is_limited_to_reference_ordering() -> None:
    """TTと同時に有効化できるのはstaticとadap-d3-ekh-m1だけである。"""
    assert timed_search.validate_move_ordering('adap-d3-ekh-m1', True, 1024) == 'adap-d3-ekh-m1'
    assert timed_search.validate_move_ordering('static', True, 1024) == 'static'
    with pytest.raises(ValueError, match='pv_requires'):
        timed_search.validate_move_ordering('adap-d4-ekh-m1', True, 1024)
    assert (
        timed_search.validate_board_backend('bitboard', True, 'adap-d3-ekh-m1', 1024) == 'bitboard'
    )
    with pytest.raises(ValueError, match='bitboard_requires'):
        timed_search.validate_board_backend('bitboard', True, 'adap-d4-ekh-m1', 1024)
    with pytest.raises(ValueError, match='bitboard_requires'):
        timed_search.validate_board_backend('bitboard', True, 'pv', 0)


def test_tt_off_bitboard_matches_explicit_zero_capacity() -> None:
    """TT無効時は診断なしと容量0で同じ決定的な結果になる。"""
    rows, color = position(954, 12)
    with_stats, stats = _search(rows, color, 4, tt_capacity=0)
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    without_stats = timed_search.search_iterative(
        rows,
        color,
        legal,
        _legal,
        referee.apply_move,
        command_received_ns=0,
        policy=timed_search.ResponsePolicy(max_depth=4),
        clock=lambda: 0,
        move_ordering='adap-d3-ekh-m1',
        board_backend='bitboard',
        bitboard_evaluator=EVALUATOR,
    )
    assert (with_stats.move, with_stats.value, with_stats.nodes) == (
        without_stats.move,
        without_stats.value,
        without_stats.nodes,
    )
    assert stats.probes == stats.stores == 0
