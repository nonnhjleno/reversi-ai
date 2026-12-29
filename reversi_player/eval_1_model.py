"""Eval-1 の整数係数を使う、依存ライブラリ不要の評価関数。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from reversi_player import manual_evaluation
    from reversi_player.bitboard import BitPosition
elif __package__:
    from reversi_player import manual_evaluation
    from reversi_player.bitboard import BitPosition
else:
    import manual_evaluation
    from bitboard import BitPosition

_SCALE = 1024
_EDGE = 0xFF818181818181FF
_CENTER = 0x00003C3C3C3C0000


def features(board: BitPosition, turn: str, move_mask: int | None = None) -> tuple[int, ...]:
    """黒視点で既存の8特徴とD4対称な追加特徴を返す。"""
    black, white = board.black, board.white
    mobility = None
    if move_mask is not None:
        if turn == 'B':
            mobility = move_mask.bit_count() - board.legal_mask('W').bit_count()
        else:
            mobility = board.legal_mask('B').bit_count() - move_mask.bit_count()
    core = manual_evaluation._features(board, mobility)
    return (
        *core,
        black.bit_count() - white.bit_count(),
        (black & _EDGE).bit_count() - (white & _EDGE).bit_count(),
        (black & _CENTER).bit_count() - (white & _CENTER).bit_count(),
        (64 - (black | white).bit_count()) % 2 * (1 if turn == 'B' else -1),
        1 if turn == 'B' else -1,
    )


@dataclass(frozen=True)
class Model:
    """占有石数から固定小数点係数を選び、黒視点の葉評価値を返す。"""

    weights: tuple[tuple[int, ...], ...]

    def __call__(self, board: BitPosition, turn: str) -> float:
        """Bitboard探索に通常の評価値を返す。"""
        return self.from_mask(board, turn, None)

    def from_mask(self, board: BitPosition, turn: str, move_mask: int | None) -> float:
        """合法手マスクが既計算なら再利用する。"""
        stones = (board.black | board.white).bit_count()
        value = sum(
            v * w
            for v, w in zip(features(board, turn, move_mask), self.weights[stones], strict=True)
        )
        return max(-1.0, min(1.0, value / (_SCALE * 64)))

    def unrolled(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """計算済みのマスクから特徴量を得て、同じ加重和を直接計算する。"""
        w = self.weights[(board.black | board.white).bit_count()]
        (
            corner,
            mobility,
            potential,
            frontier,
            stable,
            x_square,
            c_square,
            discs,
            edge,
            center,
            parity,
            tempo,
        ) = features(board, turn, move_mask)
        value = (
            corner * w[0]
            + mobility * w[1]
            + potential * w[2]
            + frontier * w[3]
            + stable * w[4]
            + x_square * w[5]
            + c_square * w[6]
            + discs * w[7]
            + edge * w[8]
            + center * w[9]
            + parity * w[10]
            + tempo * w[11]
        )
        return max(-1.0, min(1.0, value / (_SCALE * 64)))
