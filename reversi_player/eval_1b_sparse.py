"""不使用特徴を計算しない、固定小数点評価器の同値実装。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from reversi_player import manual_evaluation as manual
    from reversi_player.bitboard import BitPosition
    from reversi_player.eval_1_model import _CENTER, _EDGE, _SCALE, Model
elif __package__:
    from reversi_player import manual_evaluation as manual
    from reversi_player.bitboard import BitPosition
    from reversi_player.eval_1_model import _CENTER, _EDGE, _SCALE, Model
else:
    import manual_evaluation as manual
    from bitboard import BitPosition
    from eval_1_model import _CENTER, _EDGE, _SCALE, Model


class SparseModel(Model):
    """各石数で係数がゼロの特徴を省略する。"""

    def from_mask(self, board: BitPosition, turn: str, move_mask: int | None) -> float:
        """旧実装と同じ整数積和を、必要な特徴だけで求める。"""
        black, white = board.black, board.white
        occupied = black | white
        stones = occupied.bit_count()
        empty = manual._FULL ^ occupied
        w = self.weights[stones]
        total = 0
        if w[0]:
            corners = manual._CORNERS
            total += w[0] * ((black & corners).bit_count() - (white & corners).bit_count())
        if w[1]:
            if move_mask is None:
                mobility = manual._mobility(board)
            elif turn == 'B':
                mobility = move_mask.bit_count() - board.legal_mask('W').bit_count()
            else:
                mobility = board.legal_mask('B').bit_count() - move_mask.bit_count()
            total += w[1] * mobility
        if w[2]:
            total += w[2] * (
                (manual._neighbors(white) & empty).bit_count()
                - (manual._neighbors(black) & empty).bit_count()
            )
        if w[3]:
            frontier = manual._neighbors(empty)
            total += w[3] * ((black & frontier).bit_count() - (white & frontier).bit_count())
        if w[4]:
            total += w[4] * (manual._stable_edges(black) - manual._stable_edges(white))
        if w[5] or w[6]:
            mask_x = mask_c = 0
            for corner, x, c in manual._CORNER_NEIGHBORS:
                if empty & corner:
                    mask_x |= x
                    mask_c |= c
            if w[5]:
                total += w[5] * ((black & mask_x).bit_count() - (white & mask_x).bit_count())
            if w[6]:
                total += w[6] * ((black & mask_c).bit_count() - (white & mask_c).bit_count())
        if w[7]:
            total += w[7] * (2 * black.bit_count() - stones)
        if w[8]:
            total += w[8] * ((black & _EDGE).bit_count() - (white & _EDGE).bit_count())
        if w[9]:
            total += w[9] * ((black & _CENTER).bit_count() - (white & _CENTER).bit_count())
        turn_value = 1 if turn == 'B' else -1
        total += (w[10] * (stones & 1) + w[11]) * turn_value
        return max(-1.0, min(1.0, total / (_SCALE * 64)))

    def unrolled(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """既存の速度オプションの葉で、計算済みマスクをそのまま使用する。"""
        return self.from_mask(board, turn, move_mask)
