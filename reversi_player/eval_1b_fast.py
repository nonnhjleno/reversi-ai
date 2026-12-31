"""正式L4の全係数非ゼロ条件に合わせた完全同値の高速評価器。

汎用 ``SparseModel`` のゼロ係数省略は変更せず、L4専用の葉評価経路だけを
展開する。返す値は元の整数積和と除算・境界処理について完全に一致する。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from reversi_player import manual_evaluation as manual
    from reversi_player.bitboard import BitPosition
    from reversi_player.eval_1_model import _CENTER, _EDGE, _SCALE
    from reversi_player.eval_1b_sparse import SparseModel
elif __package__:
    from reversi_player import manual_evaluation as manual
    from reversi_player.eval_1b_sparse import SparseModel
    from reversi_player.eval_1_model import _CENTER, _EDGE, _SCALE
else:
    import manual_evaluation as manual
    from eval_1b_sparse import SparseModel
    from eval_1_model import _CENTER, _EDGE, _SCALE

_FULL = manual._FULL
_INNER = 0x7E7E7E7E7E7E7E7E
_CORNERS = manual._CORNERS
_LEFT = manual._LEFT
_RIGHT = manual._RIGHT
_PACK_FILE = manual._PACK_FILE
_NOT_LEFT = ~_LEFT
_NOT_RIGHT = ~_RIGHT
_EDGE_COUNTS = manual._EDGE_COUNTS
_MOBILITY_B = 'B'


def _legal_mask(own: int, opponent: int) -> int:
    """自色と相手色の集合から、合法手の集合を返す。

    ``BitPosition.legal_mask`` と同一の8方向ビット演算を、方向ループと
    メソッド呼出しを開いて実行する。4方向それぞれの ``other`` は
    横・斜めが内側列、縦が相手全体という既存契約を保つ。
    """
    inner = opponent & _INNER
    forward = inner & (own << 1)
    backward = inner & (own >> 1)
    forward |= inner & (forward << 1)
    backward |= inner & (backward >> 1)
    forward_pair = inner & (inner << 1)
    backward_pair = inner & (inner >> 1)
    forward |= forward_pair & (forward << 2)
    backward |= backward_pair & (backward >> 2)
    forward |= forward_pair & (forward << 2)
    backward |= backward_pair & (backward >> 2)
    result = (forward << 1) | (backward >> 1)

    forward = inner & (own << 7)
    backward = inner & (own >> 7)
    forward |= inner & (forward << 7)
    backward |= inner & (backward >> 7)
    forward_pair = inner & (inner << 7)
    backward_pair = inner & (inner >> 7)
    forward |= forward_pair & (forward << 14)
    backward |= backward_pair & (backward >> 14)
    forward |= forward_pair & (forward << 14)
    backward |= backward_pair & (backward >> 14)
    result |= (forward << 7) | (backward >> 7)

    forward = opponent & (own << 8)
    backward = opponent & (own >> 8)
    forward |= opponent & (forward << 8)
    backward |= opponent & (backward >> 8)
    forward_pair = opponent & (opponent << 8)
    backward_pair = opponent & (opponent >> 8)
    forward |= forward_pair & (forward << 16)
    backward |= backward_pair & (backward >> 16)
    forward |= forward_pair & (forward << 16)
    backward |= backward_pair & (backward >> 16)
    result |= (forward << 8) | (backward >> 8)

    forward = inner & (own << 9)
    backward = inner & (own >> 9)
    forward |= inner & (forward << 9)
    backward |= inner & (backward >> 9)
    forward_pair = inner & (inner << 9)
    backward_pair = inner & (inner >> 9)
    forward |= forward_pair & (forward << 18)
    backward |= backward_pair & (backward >> 18)
    forward |= forward_pair & (forward << 18)
    backward |= backward_pair & (backward >> 18)
    result |= (forward << 9) | (backward >> 9)
    return result & (_FULL ^ (own | opponent))


def _corner_masks(empty_corners: int) -> tuple[int, int]:
    """空き角の集合に対応するXマスクとCマスクを返す。"""
    mask_x = mask_c = 0
    for corner, x_square, c_squares in manual._CORNER_NEIGHBORS:
        if empty_corners & corner:
            mask_x |= x_square
            mask_c |= c_squares
    return mask_x, mask_c


# 角は4個なので、空き角の状態は16通りしかない。実行時の条件分岐を表参照へ置き換える。
_XC_MASKS: dict[int, tuple[int, int]] = {}
_corner_bits = tuple(corner for corner, _x, _c in manual._CORNER_NEIGHBORS)
for _state in range(16):
    _empty_corners = 0
    for _index, _corner_bit in enumerate(_corner_bits):
        if _state & (1 << _index):
            _empty_corners |= _corner_bit
    _XC_MASKS[_empty_corners] = _corner_masks(_empty_corners)
del _state, _empty_corners, _index, _corner_bit, _corner_bits


class L4FastModel(SparseModel):
    """L4全係数用に条件分岐と補助関数呼出しを省いた完全同値評価器。"""

    def from_mask(self, board: BitPosition, turn: str, move_mask: int | None) -> float:
        """合法手マスクなしの呼出しも、手番側マスクを求めて同じ高速経路を使う。"""
        if move_mask is None:
            move_mask = board.legal_mask(turn)
        return self.unrolled(board, turn, move_mask)

    def unrolled(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """計算済みマスクを使い、元の整数和と同一の葉評価値を返す。"""
        black = board.black
        white = board.white
        occupied = black | white
        stones = occupied.bit_count()
        empty = _FULL ^ occupied
        w = self.weights[stones]
        w0, w1, w2, w3, w4, w5, w6, w7, w8, w9, w10, w11 = w

        total = w0 * ((black & _CORNERS).bit_count() - (white & _CORNERS).bit_count())

        if turn == _MOBILITY_B:
            mobility = move_mask.bit_count() - _legal_mask(white, black).bit_count()
        else:
            mobility = _legal_mask(black, white).bit_count() - move_mask.bit_count()
        total += w1 * mobility

        # 8近傍のXOR和は左右の列ずれを1回だけ計算して使い回す。
        black_lateral = ((black & _NOT_LEFT) >> 1) | ((black & _NOT_RIGHT) << 1)
        black_row = black | black_lateral
        black_neighbors = (black_lateral | (black_row << 8) | (black_row >> 8)) & _FULL
        white_lateral = ((white & _NOT_LEFT) >> 1) | ((white & _NOT_RIGHT) << 1)
        white_row = white | white_lateral
        white_neighbors = (white_lateral | (white_row << 8) | (white_row >> 8)) & _FULL
        total += w2 * (
            (white_neighbors & empty).bit_count() - (black_neighbors & empty).bit_count()
        )

        empty_lateral = ((empty & _NOT_LEFT) >> 1) | ((empty & _NOT_RIGHT) << 1)
        empty_row = empty | empty_lateral
        empty_neighbors = (empty_lateral | (empty_row << 8) | (empty_row >> 8)) & _FULL
        total += w3 * (
            (black & empty_neighbors).bit_count() - (white & empty_neighbors).bit_count()
        )

        counts = _EDGE_COUNTS
        pack = _PACK_FILE
        black_edges = (
            counts[black & 255]
            + counts[(black >> 56) & 255]
            + counts[((black & _LEFT) * pack >> 56) & 255]
            + counts[(((black >> 7) & _LEFT) * pack >> 56) & 255]
        )
        white_edges = (
            counts[white & 255]
            + counts[(white >> 56) & 255]
            + counts[((white & _LEFT) * pack >> 56) & 255]
            + counts[(((white >> 7) & _LEFT) * pack >> 56) & 255]
        )
        total += w4 * (black_edges - white_edges)

        mask_x, mask_c = _XC_MASKS[empty & _CORNERS]
        total += w5 * ((black & mask_x).bit_count() - (white & mask_x).bit_count())
        total += w6 * ((black & mask_c).bit_count() - (white & mask_c).bit_count())
        total += w7 * (2 * black.bit_count() - stones)
        total += w8 * ((black & _EDGE).bit_count() - (white & _EDGE).bit_count())
        total += w9 * ((black & _CENTER).bit_count() - (white & _CENTER).bit_count())
        turn_value = 1 if turn == 'B' else -1
        total += (w10 * (stones & 1) + w11) * turn_value
        value = total / (_SCALE * 64)
        if value > 1.0:
            return 1.0
        if value < -1.0:
            return -1.0
        return value
