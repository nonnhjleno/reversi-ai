"""Integration-1 のTT併用Ordering契約と固定深度一致を検証する。"""

from __future__ import annotations

import pytest

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search
from tests.test_ordering_1 import position

_TT_ORDERINGS = (
    'adap-tt-d2-ekh-m1',
    'adap-tt-d4-ekh-m1',
    'adap-tt-d5-ekh-m1',
    'adap-tt-int-ekh-m1',
    'adap-tt-rootpv-d3-ekh-m1',
)


@pytest.mark.parametrize('ordering', _TT_ORDERINGS)
def test_tt_compatible_ordering_is_accepted_with_tt(ordering: str) -> None:
    """統合実験用OrderingはTT有効時も受理される。"""
    assert timed_search.validate_move_ordering(ordering, True, 64) == ordering
    assert timed_search.validate_board_backend('bitboard', True, ordering, 64) == 'bitboard'


def test_existing_non_tt_ordering_remains_rejected() -> None:
    """既存のTT非対応Ordering拒否契約を緩めない。"""
    with pytest.raises(ValueError, match='pv_requires_static_order_and_disabled_tt'):
        timed_search.validate_move_ordering('adap-d2-ekh-m1', True, 64)


def _search(rows, color: str, mode: str, *, tt_capacity: int = 0):
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    return timed_search.search_iterative(
        rows,
        color,
        legal,
        lambda b, c: tuple(referee.legal_moves(b, c)),
        referee.apply_move,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.ResponsePolicy(max_depth=4),
        board_backend='bitboard',
        bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
        move_ordering=mode,
        tt_capacity=tt_capacity,
        tt_key_mode='packed',
        tt_replacement='always',
        tt_min_probe_depth=2,
        tt_min_store_depth=2,
    )


@pytest.mark.parametrize('seed', [941, 942])
def test_tt_orderings_keep_fixed_depth_value_and_depth(seed: int) -> None:
    """TT併用Orderingが固定深度の値・完了深度を変えない。"""
    rows, color = position(seed, 10)
    baseline = _search(rows, color, 'adap-d3-ekh-m1')
    for ordering in _TT_ORDERINGS:
        result = _search(rows, color, ordering, tt_capacity=64)
        assert result.value == baseline.value
        assert result.completed_depth == baseline.completed_depth
        assert result.move in referee.legal_moves(rows, color)
