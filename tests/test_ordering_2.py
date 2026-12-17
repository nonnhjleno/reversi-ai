"""Ordering-2の盤面情報Ordering、再利用、境界・視点・中断契約を検証する。"""

from __future__ import annotations

import pytest

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search
from tests.test_ordering_1 import position

STANDALONE_MODES = (
    'm1-mobility',
    'm2-potential',
    'm3-mob-pot',
    'm4-light-eval',
    'm5-w0-eval',
    'm6-shallow-search',
)

INTEGRATED_AND_ADAPTIVE_MODES = (
    'killer-m1',
    'killer-history-m1',
    'killer-m3',
    'killer-history-m3',
    'eager-killer-m1',
    'eager-killer-history-m1',
    'eager-killer-m3',
    'eager-killer-history-m3',
    'adap-d2-ekh-m1',
    'adap-d3-ekh-m1',
    'adap-d4-ekh-m1',
    'adap-d5-ekh-m1',
    'adap-int-ekh-m1',
    'adap-histfirst-ekh-m1',
    'adap-end10-ekh-m1',
)

ALL_NEW_MODES = STANDALONE_MODES + INTEGRATED_AND_ADAPTIVE_MODES


def _naive_opponent_potential(rows: tuple[str, ...], mover_color: str) -> int:
    """8近傍を盤面配列から独立に走査し、重複なし潜在合法手数を数える。"""
    count = 0
    for y in range(8):
        for x in range(8):
            if rows[y][x] != 'E':
                continue
            adjacent = False
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < 8 and 0 <= ny < 8 and rows[ny][nx] == mover_color:
                        adjacent = True
                        break
                if adjacent:
                    break
            if adjacent:
                count += 1
    return count


@pytest.mark.parametrize('seed', [901, 902, 903, 904])
def test_potential_mobility_matches_independent_grid_scan(seed: int) -> None:
    """Bitboardの潜在合法手数が独立2重ループの重複なし集計と一致する。"""
    rows, turn = position(seed, 24)
    pos = bitboard.BitPosition.from_rows(rows)
    for move in pos.legal_moves(turn):
        child_pos = pos.play(turn, move)
        child_rows = referee.apply_move(rows, turn, move)
        expected = _naive_opponent_potential(child_rows, turn)
        assert manual_evaluation.opponent_potential_mobility(child_pos, turn) == expected
        assert bitboard.legal_moves_from_mask(child_pos.legal_mask('B')) == child_pos.legal_moves(
            'B'
        )
        assert bitboard.legal_moves_from_mask(child_pos.legal_mask('W')) == child_pos.legal_moves(
            'W'
        )


def test_light_ordering_score_viewpoint_pass_and_terminal() -> None:
    """軽量Ordering評価が着手側視点、パス、終局を正しく扱う。"""
    from tests.test_ai_phase4 import CASES

    # 終局勝ち/負けが着手側視点で反転すること
    win_black_rows = ('BBBBBBBB',) * 7 + ('BBBBWWWW',)
    win_black = bitboard.BitPosition.from_rows(win_black_rows)
    assert win_black.legal_mask('B') == 0 and win_black.legal_mask('W') == 0
    assert manual_evaluation.light_ordering_score(win_black, 'B', 0, 0) > 5_000_000
    assert manual_evaluation.light_ordering_score(win_black, 'W', 0, 0) < -5_000_000

    draw_rows = ('BBBBBBBB',) * 4 + ('WWWWWWWW',) * 4
    draw_pos = bitboard.BitPosition.from_rows(draw_rows)
    assert manual_evaluation.light_ordering_score(draw_pos, 'B', 0, 0) == 0
    assert manual_evaluation.light_ordering_score(draw_pos, 'W', 0, 0) == 0

    # パス局面（相手合法手0・自分合法手あり）は非終局としてW0対応重みを使う
    pass_rows = tuple(CASES['pass']['rows'])
    pass_pos = bitboard.BitPosition.from_rows(pass_rows)
    b_mask = pass_pos.legal_mask('B')
    w_mask = pass_pos.legal_mask('W')
    if b_mask and not w_mask:
        score = manual_evaluation.light_ordering_score(pass_pos, 'B', b_mask, w_mask)
        assert -5_000 < score < 5_000
        assert score > 0  # Bが合法手多数かつ相手0手


@pytest.mark.parametrize('mode', ALL_NEW_MODES)
@pytest.mark.parametrize('seed', [801, 802, 803, 804])
def test_m1_to_m6_preserve_fixed_depth_values_and_ties(mode: str, seed: int) -> None:
    """M1〜M6は根同点・パス・終局を含め基準Staticと値・着手が一致する。"""
    rows, color = position(seed, 6)
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    evaluator = manual_evaluation.evaluator('manual-mobility')

    def run_search(
        order: str, *, reuse: bool = True
    ) -> tuple[timed_search.TimedResult, list[tuple[int, object, object]]]:
        iterations: list[timed_search.Iteration] = []
        result = timed_search.search_iterative(
            rows,
            color,
            legal,
            lambda b, c: tuple(referee.legal_moves(b, c)),
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: 0,
            policy=timed_search.ResponsePolicy(max_depth=6, research_depth=6),
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
            move_ordering=order,
            iterations=iterations,
            reuse_ordering_children=reuse,
        )
        return result, [(item.depth, item.move, item.value) for item in iterations]

    baseline, base_steps = run_search('static')
    result, steps = run_search(mode)
    assert (result.move, result.value, result.completed_depth) == (
        baseline.move,
        baseline.value,
        baseline.completed_depth,
    )
    assert steps == base_steps

    # 再利用なしでも同一の結果・ノード数となること
    no_reuse, _ = run_search(mode, reuse=False)
    assert (no_reuse.move, no_reuse.value, no_reuse.nodes, no_reuse.leaves, no_reuse.cutoffs) == (
        result.move,
        result.value,
        result.nodes,
        result.leaves,
        result.cutoffs,
    )


@pytest.mark.parametrize('mode', ALL_NEW_MODES)
@pytest.mark.parametrize('label', ['pass', 'terminal_with_empty', 'initial'])
def test_m1_to_m6_pass_terminal_and_ties_array_backend(mode: str, label: str) -> None:
    """arrayバックエンドでもパス、終局、完全同点で基準探索と一致する。"""
    from tests.test_ai_phase4 import CASES
    from tests.test_ai_phase9b import _search

    rows = referee.INITIAL_ROWS if label == 'initial' else tuple(CASES[label]['rows'])
    depth = 3 if label == 'initial' else 6
    for turn in ('B', 'W'):
        options = {'leaf_evaluator': lambda _rows, _turn: 0.0}
        base = _search(rows, turn, depth, **options)
        candidate = _search(rows, turn, depth, move_ordering=mode, **options)
        assert (candidate.move, candidate.value, candidate.completed_depth) == (
            base.move,
            base.value,
            base.completed_depth,
        )


@pytest.mark.parametrize('mode', ALL_NEW_MODES)
def test_m1_to_m6_timeout_preserves_last_completed_iteration(mode: str) -> None:
    """M1〜M6は時間切れ時に完了済み反復の着手・値を保持する。"""
    from tests.test_ai_phase9b import _legal, _near_end, _search

    rows = _near_end()
    turn = 'B' if _legal(rows, 'B') else 'W'
    count = 0

    def apply(board, color, move):
        nonlocal count
        count += 1
        assert move in referee.legal_moves(board, color)
        return referee.apply_move(board, color, move)

    completed = _search(rows, turn, 4, apply=apply, move_ordering=mode)
    threshold = count + 2
    count = 0
    steps: list[timed_search.Iteration] = []
    interrupted = _search(
        rows,
        turn,
        5,
        apply=apply,
        move_ordering=mode,
        iterations=steps,
        clock=lambda: 6_500_000_000 if count >= threshold else 0,
    )
    assert interrupted.stop_reason == 'time_limit'
    assert not steps[-1].completed
    assert (interrupted.move, interrupted.value, interrupted.completed_depth) == (
        completed.move,
        completed.value,
        completed.completed_depth,
    )


def test_m6_counts_shallow_nodes_and_keeps_terminal_completion() -> None:
    """M6の追加探索費用が計上され、終局証明のstop_reasonを壊さない。"""
    rows, color = position(810, 4)
    pos = bitboard.BitPosition.from_rows(rows)
    legal = pos.legal_moves(color)
    evaluator = manual_evaluation.evaluator('manual-mobility')
    stats = timed_search.OrderingDiagnostics()
    result = timed_search.search_iterative(
        rows,
        color,
        legal,
        lambda b, c: tuple(referee.legal_moves(b, c)),
        referee.apply_move,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.ResponsePolicy(research_depth='time'),
        board_backend='bitboard',
        bitboard_evaluator=evaluator,
        move_ordering='m6-shallow-search',
        ordering_stats=stats,
    )
    assert result.stop_reason == 'terminal_depth_completed'
    assert stats.board_evals > 0
    assert stats.ordering_ns >= 0


def test_child_reuse_diagnostics_populated() -> None:
    """M1・M3・M4・M5で子局面と合法手マスクの再利用が記録される。"""
    rows = referee.INITIAL_ROWS
    legal = bitboard.BitPosition.from_rows(rows).legal_moves('B')
    evaluator = manual_evaluation.evaluator('manual-mobility')
    for mode in ('m1-mobility', 'm3-mob-pot', 'm4-light-eval', 'm5-w0-eval'):
        stats = timed_search.OrderingDiagnostics()
        result = timed_search.search_iterative(
            rows,
            'B',
            legal,
            lambda b, c: tuple(referee.legal_moves(b, c)),
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: 0,
            policy=timed_search.ResponsePolicy(max_depth=4),
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
            move_ordering=mode,
            ordering_stats=stats,
        )
        assert result.completed_depth == 4
        assert stats.children_reused > 0
        if mode != 'm2-potential':
            assert stats.legal_masks_reused > 0


def test_unordered_rejects_non_static_ordering() -> None:
    """Ordering無効（ordered=False）時は非static指定を拒否する。"""
    rows = referee.INITIAL_ROWS
    legal = bitboard.BitPosition.from_rows(rows).legal_moves('B')
    with pytest.raises(ValueError, match='pv_requires'):
        timed_search.search_iterative(
            rows,
            'B',
            legal,
            lambda b, c: tuple(referee.legal_moves(b, c)),
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: 0,
            policy=timed_search.ResponsePolicy(max_depth=2),
            ordered=False,
            move_ordering='m1-mobility',
        )


@pytest.mark.parametrize(
    'base_mode,eager_mode',
    [
        ('killer-m1', 'eager-killer-m1'),
        ('killer-history-m1', 'eager-killer-history-m1'),
        ('killer-m3', 'eager-killer-m3'),
        ('killer-history-m3', 'eager-killer-history-m3'),
    ],
)
def test_eager_killer_skips_ordering_on_cutoff_with_identical_tree(
    base_mode: str, eager_mode: str
) -> None:
    """先行Killer探索がβカット時に残りOrderingを省略し、探索木は通常版と一致する。"""
    rows, color = position(920, 24)
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    evaluator = manual_evaluation.evaluator('manual-mobility')

    def run_d5(order: str) -> tuple[timed_search.TimedResult, timed_search.OrderingDiagnostics]:
        stats = timed_search.OrderingDiagnostics()
        res = timed_search.search_iterative(
            rows,
            color,
            legal,
            lambda b, c: tuple(referee.legal_moves(b, c)),
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: 0,
            policy=timed_search.ResponsePolicy(max_depth=5),
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
            move_ordering=order,
            ordering_stats=stats,
        )
        return res, stats

    base_res, base_stats = run_d5(base_mode)
    eager_res, eager_stats = run_d5(eager_mode)
    assert (eager_res.move, eager_res.value) == (base_res.move, base_res.value)
    if 'history' not in base_mode:
        # History未使用時は残り手の順序が完全一致するため、探索木も同形となる。
        assert (eager_res.nodes, eager_res.leaves) == (base_res.nodes, base_res.leaves)
    assert eager_stats.eager_attempts > 0
    assert eager_stats.eager_cutoffs > 0
    assert eager_stats.board_evals < base_stats.board_evals


def test_adaptive_endgame_static_switch_skips_board_evals() -> None:
    """残り空き10以下でStaticへ切り替わり、終盤の盤面Ordering評価を省略する。"""
    rows, color = position(805, 8)
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    evaluator = manual_evaluation.evaluator('manual-mobility')
    stats = timed_search.OrderingDiagnostics()
    static_stats = timed_search.OrderingDiagnostics()
    end_res = timed_search.search_iterative(
        rows,
        color,
        legal,
        lambda b, c: tuple(referee.legal_moves(b, c)),
        referee.apply_move,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.ResponsePolicy(max_depth=6, research_depth=6),
        board_backend='bitboard',
        bitboard_evaluator=evaluator,
        move_ordering='adap-end10-ekh-m1',
        ordering_stats=stats,
    )
    static_res = timed_search.search_iterative(
        rows,
        color,
        legal,
        lambda b, c: tuple(referee.legal_moves(b, c)),
        referee.apply_move,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.ResponsePolicy(max_depth=6, research_depth=6),
        board_backend='bitboard',
        bitboard_evaluator=evaluator,
        move_ordering='static',
        ordering_stats=static_stats,
    )
    assert (end_res.move, end_res.value, end_res.nodes) == (
        static_res.move,
        static_res.value,
        static_res.nodes,
    )
    assert stats.board_evals == 0
    assert stats.eager_attempts == 0
