"""根PVの値、同点規則、Bitboardを独立refereeで検証する。"""

import random

import pytest

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search


def position(seed, empties):
    """固定seedの合法な終盤局面を作る。"""
    rng = random.Random(seed)
    rows, color = referee.INITIAL_ROWS, 'B'
    while sum(row.count('E') for row in rows) > empties and referee.result(rows) == 'NG':
        legal = referee.legal_moves(rows, color)
        if legal:
            rows = referee.apply_move(rows, color, rng.choice(legal))
        color = 'W' if color == 'B' else 'B'
    return rows, color


@pytest.mark.parametrize(
    'mode', ['root-pv', 'root-pv-line', 'root-rank', 'killer', 'history', 'killer-history']
)
@pytest.mark.parametrize('seed', [801, 802, 803, 804])
def test_root_pv_keeps_fixed_depth_values_and_ties(mode, seed):
    rows, color = position(seed, 6)
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    evaluator = manual_evaluation.evaluator('manual-mobility')

    def search(order):
        iterations = []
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
        )
        return result, [(item.depth, item.move, item.value) for item in iterations]

    baseline, base_steps = search('static')
    result, steps = search(mode)
    assert (result.move, result.value, result.completed_depth) == (
        baseline.move,
        baseline.value,
        baseline.completed_depth,
    )
    assert steps == base_steps


@pytest.mark.parametrize(
    'mode', ['root-pv', 'root-pv-line', 'root-rank', 'killer', 'history', 'killer-history']
)
@pytest.mark.parametrize('label', ['pass', 'terminal_with_empty', 'initial'])
def test_ordering_pass_terminal_and_ties(mode, label):
    """パス、終局、同点で基準探索を保持する。"""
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


@pytest.mark.parametrize(
    'mode', ['root-pv', 'root-pv-line', 'root-rank', 'killer', 'history', 'killer-history']
)
def test_ordering_timeout_preserves_last_completed_iteration(mode):
    """中断反復の途中結果で完了済みの値と着手を上書きしない。"""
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
    steps = []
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
