"""Ordering-4のd2〜d5閾値設定が定義どおりに適用されることを検証する。"""

from __future__ import annotations

import pytest

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search
from tests.test_ordering_1 import position

MODES = (
    'adap-int-ekh-m1',
    'adap-d2-ekh-m1',
    'adap-d3-ekh-m1',
    'adap-d4-ekh-m1',
    'adap-d5-ekh-m1',
)


def _search(rows, color, depth, mode):
    """固定深度で探索し、結果とOrdering診断を返す。"""
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    stats = timed_search.OrderingDiagnostics()
    result = timed_search.search_iterative(
        rows,
        color,
        legal,
        lambda b, c: tuple(referee.legal_moves(b, c)),
        referee.apply_move,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.ResponsePolicy(max_depth=depth),
        board_backend='bitboard',
        bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
        move_ordering=mode,
        ordering_stats=stats,
    )
    return result, stats


@pytest.mark.parametrize('seed', [941, 942])
def test_adaptive_five_modes_match_static_at_fixed_depth(seed: int) -> None:
    """5構成が固定深度D5でStaticと同じ値・着手・完了深度を返す。"""
    rows, color = position(seed, 10)
    baseline, _ = _search(rows, color, 5, 'static')
    for mode in MODES:
        result, _ = _search(rows, color, 5, mode)
        assert (result.move, result.value, result.completed_depth) == (
            baseline.move,
            baseline.value,
            baseline.completed_depth,
        )


@pytest.mark.parametrize(
    'depth,expected',
    [
        (2, {'adap-d2-ekh-m1'}),
        (3, {'adap-d2-ekh-m1', 'adap-d3-ekh-m1'}),
        (4, {'adap-d2-ekh-m1', 'adap-d3-ekh-m1', 'adap-d4-ekh-m1'}),
        (5, {'adap-d2-ekh-m1', 'adap-d3-ekh-m1', 'adap-d4-ekh-m1', 'adap-d5-ekh-m1'}),
    ],
)
def test_depth_threshold_controls_board_evaluation(depth: int, expected: set[str]) -> None:
    """残り深度閾値以上のd構成だけが固定深度で盤面評価を行う。"""
    rows, color = position(943, 14)
    for mode in ('adap-d2-ekh-m1', 'adap-d3-ekh-m1', 'adap-d4-ekh-m1', 'adap-d5-ekh-m1'):
        _, stats = _search(rows, color, depth, mode)
        if mode in expected:
            assert stats.board_evals > 0
        else:
            assert stats.board_evals == 0
