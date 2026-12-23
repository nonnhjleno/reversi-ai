"""Eval-2パターンの段階別疎特徴を、学習用の列番号と係数へ変換する。"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from reversi_player.bitboard import BitPosition
    from reversi_player.eval_2_patterns import Pattern, indexes
elif __package__:
    from .bitboard import BitPosition
    from .eval_2_patterns import Pattern, indexes
else:
    from bitboard import BitPosition
    from eval_2_patterns import Pattern, indexes

PhaseMode = Literal['step', 'linear']
SparseRow = tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class FeatureSpec:
    """順序付きパターンと占有石数anchorから列配置を確定する。"""

    patterns: tuple[Pattern, ...]
    anchors: tuple[int, ...]
    mode: PhaseMode
    offsets: tuple[int, ...] = field(init=False)
    phase_width: int = field(init=False)
    width: int = field(init=False)

    def __post_init__(self) -> None:
        """重複・順序・型の不正な定義を拒否し、各offsetを求める。"""
        if (
            type(self.patterns) is not tuple
            or not self.patterns
            or any(not isinstance(pattern, Pattern) for pattern in self.patterns)
            or len({pattern.name for pattern in self.patterns}) != len(self.patterns)
        ):
            raise ValueError('invalid_feature_patterns')
        if (
            type(self.anchors) is not tuple
            or not self.anchors
            or any(type(anchor) is not int or not 0 <= anchor <= 64 for anchor in self.anchors)
            or any(left >= right for left, right in zip(self.anchors, self.anchors[1:]))
        ):
            raise ValueError('invalid_phase_anchors')
        if self.mode not in ('step', 'linear'):
            raise ValueError('invalid_phase_mode')
        offsets = []
        width = 0
        for pattern in self.patterns:
            offsets.append(width)
            width += pattern.table_size
        object.__setattr__(self, 'offsets', tuple(offsets))
        object.__setattr__(self, 'phase_width', width)
        object.__setattr__(self, 'width', width * len(self.anchors))

    def phase_weights(self, stones: int) -> tuple[tuple[int, float], ...]:
        """占有石数の段階基底を返す。中点のstepは後段階へ割り当てる。"""
        if type(stones) is not int or not 0 <= stones <= 64:
            raise ValueError('invalid_stone_count')
        anchors = self.anchors
        if stones <= anchors[0]:
            return ((0, 1.0),)
        if stones >= anchors[-1]:
            return ((len(anchors) - 1, 1.0),)
        right = bisect_right(anchors, stones)
        left = right - 1
        low, high = anchors[left], anchors[right]
        if stones == low:
            return ((left, 1.0),)
        if self.mode == 'step':
            return ((left if 2 * stones < low + high else right, 1.0),)
        right_weight = (stones - low) / (high - low)
        return ((left, 1.0 - right_weight), (right, right_weight))

    def row(self, position: BitPosition, turn: str) -> SparseRow:
        """重複を集約し、段階ごとの列番号と非零係数を昇順で返す。"""
        if not isinstance(position, BitPosition):
            raise ValueError('invalid_bitboard_position')
        if type(turn) is not str or turn not in ('B', 'W'):
            raise ValueError('invalid_turn')
        phases = self.phase_weights((position.black | position.white).bit_count())
        values = []
        for offset, pattern in zip(self.offsets, self.patterns, strict=True):
            counts = Counter(indexes(position, turn, pattern))
            for phase, phase_weight in phases:
                base = phase * self.phase_width + offset
                for index, count in counts.items():
                    coefficient = phase_weight * count / pattern.multiplicity
                    values.append((base + index, coefficient))
        return tuple(sorted(values))
