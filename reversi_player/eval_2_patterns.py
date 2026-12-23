"""Eval-2の研究用パターンを手番視点の3進indexへ変換する。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from reversi_player import ntuple
    from reversi_player.bitboard import BitPosition
elif __package__:
    from . import ntuple
    from .bitboard import BitPosition
else:
    import ntuple
    from bitboard import BitPosition

Coordinates = tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Pattern:
    """検証済みの座標順を保つD4像と、同じマス集合の出現回数。"""

    name: str
    coordinates: Coordinates
    masks: tuple[tuple[int, ...], ...] = field(init=False)
    multiplicity: int = field(init=False)
    table_size: int = field(init=False)

    def __post_init__(self) -> None:
        """入力の座標を検証し、D4像とテーブル容量を確定する。"""
        if type(self.name) is not str or not self.name:
            raise ValueError('invalid_pattern_name')
        coordinates = self.coordinates
        if (
            type(coordinates) is not tuple
            or not 2 <= len(coordinates) <= 10
            or any(
                type(cell) is not tuple
                or len(cell) != 2
                or any(type(axis) is not int or not 0 <= axis < 8 for axis in cell)
                for cell in coordinates
            )
            or len(set(coordinates)) != len(coordinates)
        ):
            raise ValueError('invalid_pattern_coordinates')
        variants = tuple(sorted(set(ntuple._orbit(coordinates))))
        counts = Counter(frozenset(variant) for variant in variants)
        if len(set(counts.values())) != 1:
            raise ValueError('inconsistent_pattern_multiplicity')
        masks = tuple(tuple(1 << (8 * y + x) for x, y in variant) for variant in variants)
        object.__setattr__(self, 'masks', masks)
        object.__setattr__(self, 'multiplicity', next(iter(counts.values())))
        object.__setattr__(self, 'table_size', 3 ** len(coordinates))


def compile_patterns(specifications: Iterable[tuple[str, Coordinates]]) -> tuple[Pattern, ...]:
    """重複名と空集合を拒否し、検証済みパターン列を作る。"""
    result: list[Pattern] = []
    names: set[str] = set()
    for name, coordinates in specifications:
        pattern = Pattern(name, coordinates)
        if name in names:
            raise ValueError('invalid_pattern_name')
        result.append(pattern)
        names.add(name)
    if not result:
        raise ValueError('empty_patterns')
    return tuple(result)


def indexes(position: BitPosition, turn: str, pattern: Pattern) -> tuple[int, ...]:
    """各D4像を空0・自分1・相手2の3進数にし、index列を返す。"""
    if not isinstance(position, BitPosition):
        raise ValueError('invalid_bitboard_position')
    if type(turn) is not str or turn not in ('B', 'W'):
        raise ValueError('invalid_turn')
    if not isinstance(pattern, Pattern):
        raise ValueError('invalid_pattern')
    own, other = (
        (position.black, position.white) if turn == 'B' else (position.white, position.black)
    )
    result = []
    for variant in pattern.masks:
        index = 0
        for mask in variant:
            index = 3 * index + (1 if own & mask else 2 if other & mask else 0)
        result.append(index)
    return tuple(result)


INITIAL_PATTERNS = compile_patterns(
    (
        ('line4', tuple((x, 0) for x in range(4))),
        ('edge8', tuple((x, 0) for x in range(8))),
        ('diagonal8', tuple((x, x) for x in range(8))),
        ('corner3x3', tuple((x, y) for y in range(3) for x in range(3))),
    )
)
