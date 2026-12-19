"""探索内用の不変盤面と、8方向のビット演算による合法手・反転。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from reversi_player import ai_engine
elif __package__:
    from . import ai_engine
else:
    import ai_engine

_FULL = (1 << 64) - 1
_INNER_FILES = 0x7E7E7E7E7E7E7E7E
_FILE_BITS = tuple(1 << x for x in range(8))
_COORDINATES = tuple((index % 8, index // 8) for index in range(64))
# 前向きの4方向はビット番号が増え、後ろ向きの4方向は減る。
_FORWARD_DIRECTIONS = ((1, 0), (-1, 1), (0, 1), (1, 1))
_BACKWARD_DIRECTIONS = tuple((-dx, -dy) for dx, dy in _FORWARD_DIRECTIONS)


def _ray_masks(x: int, y: int, directions: tuple[tuple[int, int], ...]) -> tuple[int, ...]:
    """着手位置を除いた方向別のマスを、盤面端までビット集合にする。"""
    rays = []
    for dx, dy in directions:
        ray = 0
        ray_x, ray_y = x + dx, y + dy
        while 0 <= ray_x < 8 and 0 <= ray_y < 8:
            ray |= 1 << (8 * ray_y + ray_x)
            ray_x += dx
            ray_y += dy
        rays.append(ray)
    return tuple(rays)


_RAYS = tuple(
    (_ray_masks(x, y, _FORWARD_DIRECTIONS), _ray_masks(x, y, _BACKWARD_DIRECTIONS))
    for x, y in _COORDINATES
)


def legal_moves_from_mask(mask: int) -> ai_engine.LegalMoves:
    """合法手ビット集合を下位ビットから走査し、行・列順の座標列へ変換する。"""
    moves = []
    while mask:
        bit = mask & -mask
        moves.append(_COORDINATES[bit.bit_length() - 1])
        mask ^= bit
    return tuple(moves)


def _move_bit(move: ai_engine.Move) -> int:
    """妥当な(x,y)をビットへ変換し、範囲外やboolを拒否する。"""
    if type(move) is not tuple or len(move) != 2:
        raise ValueError('invalid_move')
    x, y = move
    if type(x) is not int or type(y) is not int or not (0 <= x < 8 and 0 <= y < 8):
        raise ValueError('invalid_move')
    return 1 << (8 * y + x)


@dataclass(frozen=True)
class BitPosition:
    """黒・白の64bit集合を持つ盤面。2つの集合は重ならない。"""

    black: int
    white: int

    def __post_init__(self) -> None:
        """不正な整数、盤外ビット、2色の重なりを拒否する。"""
        if (
            type(self.black) is not int
            or type(self.white) is not int
            or not 0 <= self.black <= _FULL
            or not 0 <= self.white <= _FULL
            or self.black & self.white
        ):
            raise ValueError('invalid_bit_position')

    @classmethod
    def from_rows(cls, rows: ai_engine.BoardRows) -> BitPosition:
        """検証済み形式の行を黒・白の集合へ変換する。"""
        ai_engine.validate_position(rows, 'B')
        black = white = 0
        for y, row in enumerate(rows):
            for x, cell in enumerate(row):
                if cell == 'B':
                    black |= 1 << (8 * y + x)
                elif cell == 'W':
                    white |= 1 << (8 * y + x)
        return cls(black, white)

    def to_rows(self) -> ai_engine.BoardRows:
        """既存評価関数が読む、行順の不変盤面を生成する。"""
        rows = []
        for offset in range(0, 64, 8):
            black, white = self.black >> offset, self.white >> offset
            rows.append(
                ''.join('B' if black & bit else 'W' if white & bit else 'E' for bit in _FILE_BITS)
            )
        return tuple(rows)

    def _sides(self, color: str) -> tuple[int, int]:
        """指定した色の石と相手石をこの順で返す。"""
        if color == 'B':
            return self.black, self.white
        if color == 'W':
            return self.white, self.black
        raise ValueError('invalid_color')

    def legal_mask(self, color: str) -> int:
        """自色と空きで挟む相手石を各方向に見つけ、合法手の集合を返す。"""
        own, opponent = self._sides(color)
        # 横・斜めの連続範囲に端列を含めると、隣の行に折り返す。
        # 端列の石は起点または着手先になれるが、挟まれる途中の相手石にはならない。
        inner_opponent = opponent & _INNER_FILES
        result = 0
        for shift, other in (
            (1, inner_opponent),
            (7, inner_opponent),
            (8, opponent),
            (9, inner_opponent),
        ):
            forward = other & (own << shift)
            backward = other & (own >> shift)
            forward |= other & (forward << shift)
            backward |= other & (backward >> shift)

            # 相手石2個の連続を使い、長さ2以下の範囲を長さ4、6以下へ広げる。
            forward_pair = other & (other << shift)
            backward_pair = other & (other >> shift)
            twice = shift * 2
            forward |= forward_pair & (forward << twice)
            backward |= backward_pair & (backward >> twice)
            forward |= forward_pair & (forward << twice)
            backward |= backward_pair & (backward >> twice)
            result |= (forward << shift) | (backward >> shift)
        return result & (_FULL ^ (own | opponent))

    def legal_moves(self, color: str) -> ai_engine.LegalMoves:
        """合法手を下位ビットから走査し、行・列順に返す。"""
        return legal_moves_from_mask(self.legal_mask(color))

    def _flips(self, own: int, opponent: int, start: int) -> int:
        """着手ビットから、自色で閉じた相手石の集合を返す。"""
        if start & (own | opponent):
            return 0
        forward, backward = _RAYS[start.bit_length() - 1]
        blockers = ~opponent
        result = 0
        # 着手位置に最も近い相手石以外のマスが自石なら、その手前を反転する。
        for ray in forward:
            candidates = ray & blockers
            first = candidates & -candidates
            if first & own:
                result |= ray & (first - 1)
        for ray in backward:
            candidates = ray & blockers
            if candidates:
                first = 1 << (candidates.bit_length() - 1)
                if first & own:
                    result |= ray & -(first << 1)
        return result

    def flips(self, color: str, move: ai_engine.Move) -> int:
        """試験・診断用に反転集合を返す。着手できない位置の集合は空。"""
        own, opponent = self._sides(color)
        return self._flips(own, opponent, _move_bit(move))

    def play(self, color: str, move: ai_engine.Move) -> BitPosition:
        """合法な着手を適用して新しい盤面を作る。元盤面は保持する。"""
        own, opponent = self._sides(color)
        start = _move_bit(move)
        flipped = self._flips(own, opponent, start)
        if not flipped:
            raise ValueError('illegal_move')
        own |= start | flipped
        opponent ^= flipped
        return BitPosition(own, opponent) if color == 'B' else BitPosition(opponent, own)

    def _play_known_coordinate(self, color: str, move: ai_engine.Move) -> BitPosition:
        """探索で検査済みの手番・盤内座標から不変の子盤面を作る。"""
        own, opponent = self._sides(color)
        x, y = move
        start = 1 << (8 * y + x)
        flipped = self._flips(own, opponent, start)
        if not flipped:
            raise ValueError('illegal_move')
        own |= start | flipped
        opponent ^= flipped
        return BitPosition(own, opponent) if color == 'B' else BitPosition(opponent, own)

    def disc_difference(self, color: str) -> int:
        """指定色の石数から相手色の石数を引く。CPython 3.7でも利用できる。"""
        own, opponent = self._sides(color)
        return bin(own).count('1') - bin(opponent).count('1')
