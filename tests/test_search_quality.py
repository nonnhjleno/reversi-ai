"""Search Qualityの参照値・品質指標・終盤完全読みを検証する。"""

from __future__ import annotations

import random

import pytest

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search
from tools import search_quality


def _position(empties: int, seed: int = 4102):
    """固定seedで指定空き数まで合法な自然局面を進める。"""
    generator = random.Random(seed)
    rows = referee.INITIAL_ROWS
    color = 'B'
    while sum(row.count('E') for row in rows) > empties:
        moves = referee.legal_moves(rows, color)
        if moves:
            rows = referee.apply_move(rows, color, generator.choice(moves))
        elif not referee.legal_moves(rows, 'W' if color == 'B' else 'B'):
            raise AssertionError('position terminated before target empties')
        color = 'W' if color == 'B' else 'B'
    return rows, color


def _exact_oracle(rows, turn, root):
    """小盤面用に独立refereeで終局石差をminimaxする。"""
    moves = referee.legal_moves(rows, turn)
    other = 'W' if turn == 'B' else 'B'
    if not moves:
        if not referee.legal_moves(rows, other):
            diff = ''.join(rows).count('B') - ''.join(rows).count('W')
            return diff if root == 'B' else -diff
        return _exact_oracle(rows, other, root)
    values = [_exact_oracle(referee.apply_move(rows, turn, move), other, root) for move in moves]
    return max(values) if turn == root else min(values)


def _manual_oracle(rows, turn, root, depth):
    """深度制限値を独立な配列minimaxで求める。"""
    moves = referee.legal_moves(rows, turn)
    other = 'W' if turn == 'B' else 'B'
    if depth == 0 or (not moves and not referee.legal_moves(rows, other)):
        evaluator = manual_evaluation.evaluator('manual-mobility')
        return evaluator(bitboard.BitPosition.from_rows(rows), root)
    if not moves:
        return _manual_oracle(rows, other, root, depth)
    values = [
        _manual_oracle(referee.apply_move(rows, turn, move), other, root, depth - 1)
        for move in moves
    ]
    return max(values) if turn == root else min(values)


def test_each_fixed_depth_root_value_is_exact_and_uses_root_perspective():
    rows, color = _position(6)
    values = search_quality.fixed_root_values(rows, color, max_depth=2)
    assert [item['move'] for item in values] == referee.legal_moves(rows, color)
    for item in values:
        expected = _manual_oracle(
            referee.apply_move(rows, color, item['move']),
            'W' if color == 'B' else 'B',
            color,
            1,
        )
        assert item['completion']['2'] is True
        assert item['values']['2'] == pytest.approx(expected)


def test_endgame_solver_matches_independent_array_minimax():
    rows, color = _position(4, seed=4104)
    answer = search_quality.exact_endgame(rows, color, max_empties=4)
    assert answer['status'] == 'complete'
    assert answer['margin'] == _exact_oracle(rows, color, color)
    for coordinate, value in answer['move_values'].items():
        x, y = (int(part) for part in coordinate.split())
        expected = _exact_oracle(
            referee.apply_move(rows, color, (x, y)),
            'W' if color == 'B' else 'B',
            color,
        )
        assert value == expected
    assert answer['optimal_moves']


def test_rank_metrics_use_candidate_rank_and_reference_scale():
    answer = search_quality.metrics(
        (4, 4),
        {'1 1': 9.0, '4 4': 8.0, '5 5': 1.0},
        {'1 1': 3.0, '4 4': 1.0, '5 5': 2.0},
    )
    assert answer['regret'] == 2.0
    assert answer['best_move_accuracy'] is False
    top_k = answer['top_k']
    assert isinstance(top_k, dict)
    assert top_k['1']['hit'] is True
    assert top_k['3']['recall'] == 1.0
    assert answer['reference_scale'] == 'manual_mobility_heuristic'


def test_root_action_trace_labels_fail_low_bounds_and_does_not_change_answer():
    rows, color = _position(6)
    legal = tuple(referee.legal_moves(rows, color))
    evaluator = manual_evaluation.evaluator('manual-mobility')

    def run(trace):
        iterations = []
        result = timed_search.search_iterative(
            rows,
            color,
            legal,
            lambda board, side: tuple(referee.legal_moves(board, side)),
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: 0,
            policy=timed_search.ResponsePolicy(
                target_ns=100_000_000,
                new_depth_margin_ns=1_000_000,
                stop_margin_ns=500_000,
                max_depth=6,
                research_depth=6,
            ),
            iterations=iterations,
            root_action_trace=trace,
            move_ordering='static',
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
        )
        return result, iterations

    traced = []
    reference, iterations = run(None)
    observed, observed_iterations = run(traced)
    assert (observed.move, observed.value, observed.nodes) == (
        reference.move,
        reference.value,
        reference.nodes,
    )
    assert [asdict for asdict in observed_iterations] == [asdict for asdict in iterations]
    assert traced
    assert {event.depth for event in traced} == set(range(1, 7))
    assert all(event.bound in ('EXACT', 'UPPER') for event in traced if event.completed)
    assert all(event.value is None for event in traced if not event.completed)
