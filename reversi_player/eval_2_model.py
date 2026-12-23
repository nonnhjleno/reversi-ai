"""Eval-2の段階別パターン特徴を、整数テーブルで評価する研究用モデル。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from reversi_player import eval_2_patterns as patterns
    from reversi_player.bitboard import BitPosition
    from reversi_player.eval_2_features import FeatureSpec
elif __package__:
    from . import eval_2_patterns as patterns
    from .bitboard import BitPosition
    from .eval_2_features import FeatureSpec
else:
    import eval_2_patterns as patterns
    from bitboard import BitPosition
    from eval_2_features import FeatureSpec

PhaseMode = Literal['step', 'linear']
_FORMAT = 'eval-2-pattern-model-v1'
_MAX_WEIGHT = 2**31 - 1
_MAX_SCALE = 2**20


@dataclass(frozen=True)
class _Group:
    """1バイト内の連続する最大4マスを3進桁へ写す参照表。"""

    shift: int
    mask: int
    width: int
    table: tuple[int, ...]


def _variant_ops(
    variant: tuple[int, ...], cell_count: int
) -> tuple[_Group, ...]:
    """1つのD4像を、バイト単位の参照表列へ変換する。

    バイトをまたぐセルは個別の参照に分ける。同じバイトの昇順・降順に連続する
    セルは最大4マスまでまとめ、表の大きさを256以下に抑える。
    """
    ordered: list[tuple[int, int, int]] = []
    for position, bit in enumerate(variant):
        byte = bit >> 3
        offset = bit & 7
        power = 3 ** (cell_count - 1 - position)
        ordered.append((byte, offset, power))
    groups: list[_Group] = []
    index = 0
    while index < len(ordered):
        byte = ordered[index][0]
        run = [ordered[index]]
        index += 1
        direction = 0
        # 同じバイト内で同じ向きに連続するビット位置だけをまとめる。
        while index < len(ordered):
            other = ordered[index]
            if other[0] != byte or len(run) == 4:
                break
            delta = other[1] - run[-1][1]
            if abs(delta) != 1 or (direction and delta != direction):
                break
            direction = delta
            run.append(other)
            index += 1
        offsets = [offset for _, offset, _ in run]
        first = min(offsets)
        shift = 8 * byte + first
        width = len(run)
        mask = (1 << width) - 1
        by_offset = {offset: power for _, offset, power in run}
        powers = tuple(by_offset[first + bit_index] for bit_index in range(width))
        tsize = 1 << (2 * width)
        table = [0] * tsize
        for own_bits in range(1 << width):
            for other_bits in range(1 << width):
                state = own_bits | (other_bits << width)
                value = 0
                for bit_index, power in enumerate(powers):
                    if own_bits & (1 << bit_index):
                        value += power
                    elif other_bits & (1 << bit_index):
                        value += 2 * power
                table[state] = value
        groups.append(_Group(shift, mask, width, tuple(table)))
    return tuple(groups)


@dataclass(frozen=True)
class _CompiledPattern:
    """パターンの列offset、重複度、D4像ごとの参照列。"""

    offset: int
    multiplicity: int
    variants: tuple[tuple[_Group, ...], ...]


def _validate_int(value: object, message: str) -> int:
    """boolを除く整数を検証して返す。"""
    if type(value) is not int:
        raise ValueError(message)
    return value


class Eval2Model:
    """手番視点の石差推定を返す、pure Pythonのパターン評価器。

    係数は局面段階ごとの整数テーブルで保持する。各パターンのD4像の和を
    幾何学的重複度で割り、段階基底を掛けて足す。葉評価では黒視点へ符号を
    そろえ、石差64を1とする[-1, 1]へ丸める。
    """

    def __init__(
        self, spec: FeatureSpec, weights: Sequence[int], scale: int
    ) -> None:
        """検証済みの特徴仕様・全列係数・固定小数点倍率から参照表を構築する。"""
        if not isinstance(spec, FeatureSpec):
            raise ValueError('invalid_feature_spec')
        if type(scale) is not int or not 1 <= scale <= _MAX_SCALE:
            raise ValueError('invalid_model_scale')
        if len(weights) != spec.width:
            raise ValueError('invalid_model_width')
        checked: list[int] = []
        for value in weights:
            if type(value) is not int or abs(value) > _MAX_WEIGHT:
                raise ValueError('invalid_model_weight')
            checked.append(value)
        self._spec = spec
        self._weights = tuple(checked)
        self._scale = scale
        self._phase_width = spec.phase_width
        compiled: list[_CompiledPattern] = []
        for offset, pattern in zip(spec.offsets, spec.patterns, strict=True):
            variants = []
            for masks in pattern.masks:
                bits = tuple(mask.bit_length() - 1 for mask in masks)
                variants.append(_variant_ops(bits, len(pattern.coordinates)))
            compiled.append(_CompiledPattern(offset, pattern.multiplicity, tuple(variants)))
        self._patterns = tuple(compiled)
        terms: list[tuple[tuple[int, float], ...]] = []
        for stones in range(65):
            terms.append(spec.phase_weights(stones))
        self._phase_terms = tuple(terms)

    @property
    def spec(self) -> FeatureSpec:
        """学習時と同じ特徴仕様を返す。"""
        return self._spec

    @property
    def weights(self) -> tuple[int, ...]:
        """段階と列順の固定小数点係数を返す。"""
        return self._weights

    @property
    def scale(self) -> int:
        """整数係数の倍率を返す。"""
        return self._scale

    def own_value(self, board: BitPosition, turn: str) -> float:
        """手番側の視点で、パターン評価の石差推定を返す。"""
        if not isinstance(board, BitPosition):
            raise ValueError('invalid_bitboard_position')
        if type(turn) is not str or turn not in ('B', 'W'):
            raise ValueError('invalid_turn')
        own, other = (
            (board.black, board.white)
            if turn == 'B'
            else (board.white, board.black)
        )
        stones = (own | other).bit_count()
        total = 0.0
        weights = self._weights
        for phase, phase_weight in self._phase_terms[stones]:
            base = phase * self._phase_width
            phase_total = 0.0
            for pattern in self._patterns:
                column = base + pattern.offset
                varied = 0
                for groups in pattern.variants:
                    index = 0
                    for group in groups:
                        shifted = own >> group.shift
                        shifted_other = other >> group.shift
                        state = (shifted & group.mask) | (
                            (shifted_other & group.mask) << group.width
                        )
                        index += group.table[state]
                    varied += weights[column + index]
                phase_total += varied / pattern.multiplicity
            total += phase_weight * phase_total
        return total / self._scale

    def black_value(self, board: BitPosition, turn: str) -> float:
        """黒視点の石差推定を返す。"""
        value = self.own_value(board, turn)
        return value if turn == 'B' else -value

    def __call__(self, board: BitPosition, turn: str) -> float:
        """探索の葉評価用に、黒視点の[-1, 1]正規化値を返す。"""
        value = self.black_value(board, turn) / 64.0
        return -1.0 if value < -1.0 else 1.0 if value > 1.0 else value

    def from_mask(
        self, board: BitPosition, turn: str, move_mask: int
    ) -> float:
        """共用マスク付きの葉評価口。パターン評価ではマスクを使わない。"""
        if type(move_mask) is not int:
            raise ValueError('invalid_move_mask')
        return self(board, turn)

    def unrolled(
        self, board: BitPosition, turn: str, move_mask: int
    ) -> float:
        """既存速度オプションの葉評価口として同じ評価を返す。"""
        return self.from_mask(board, turn, move_mask)

    def predict_row(
        self, row: Sequence[tuple[int, float]]
    ) -> float:
        """疎特徴行と整数係数の内積を石差尺度で返す。"""
        total = 0.0
        for column, coefficient in row:
            if (
                type(column) is not int
                or not 0 <= column < self._spec.width
                or type(coefficient) not in (int, float)
                or not isfinite(coefficient)
            ):
                raise ValueError('invalid_sparse_row')
            total += coefficient * self._weights[column]
        return total / self._scale

    def to_dict(self) -> dict[str, Any]:
        """検証可能なJSON形式のモデル辞書を返す。"""
        spec = self._spec
        return {
            'format': _FORMAT,
            'patterns': [
                {
                    'name': pattern.name,
                    'coordinates': [list(cell) for cell in pattern.coordinates],
                }
                for pattern in spec.patterns
            ],
            'anchors': list(spec.anchors),
            'mode': spec.mode,
            'phase_width': spec.phase_width,
            'width': spec.width,
            'scale': self._scale,
            'weights': list(self._weights),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Eval2Model:
        """外部JSONの型・形状・境界を検証し、モデルを再構築する。"""
        if type(raw) is not dict or raw.get('format') != _FORMAT:
            raise ValueError('invalid_model_format')
        definitions = raw.get('patterns')
        if type(definitions) is not list or not definitions:
            raise ValueError('invalid_model_patterns')
        specs: list[tuple[str, tuple[tuple[int, int], ...]]] = []
        for item in definitions:
            if type(item) is not dict:
                raise ValueError('invalid_model_pattern')
            name = item.get('name')
            coordinates = item.get('coordinates')
            if type(name) is not str or type(coordinates) is not list:
                raise ValueError('invalid_model_pattern')
            cells: list[tuple[int, int]] = []
            for cell in coordinates:
                if type(cell) is not list or len(cell) != 2:
                    raise ValueError('invalid_model_pattern')
                x = _validate_int(cell[0], 'invalid_model_pattern')
                y = _validate_int(cell[1], 'invalid_model_pattern')
                cells.append((x, y))
            specs.append((name, tuple(cells)))
        compiled = patterns.compile_patterns(specs)
        anchors_raw = raw.get('anchors')
        if type(anchors_raw) is not list:
            raise ValueError('invalid_model_anchors')
        anchors = tuple(_validate_int(value, 'invalid_model_anchors') for value in anchors_raw)
        mode = raw.get('mode')
        if mode not in ('step', 'linear'):
            raise ValueError('invalid_model_mode')
        spec = FeatureSpec(compiled, anchors, mode)
        if raw.get('phase_width') != spec.phase_width or raw.get('width') != spec.width:
            raise ValueError('invalid_model_dimensions')
        scale = _validate_int(raw.get('scale'), 'invalid_model_scale')
        weights = raw.get('weights')
        if type(weights) is not list:
            raise ValueError('invalid_model_weights')
        model = cls(spec, weights, scale)
        if model.to_dict() != raw:
            raise ValueError('invalid_model_format')
        return model

    def digest(self) -> str:
        """モデル辞書の正規化JSONのSHA-256を返す。"""
        encoded = json.dumps(
            self.to_dict(),
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(',', ':'),
        ).encode()
        return hashlib.sha256(encoded).hexdigest()


def load_model(path: Path, expected_sha256: str | None = None) -> Eval2Model:
    """モデルファイルの実bytes hashを照合し、検証済みモデルを返す。"""
    if not isinstance(path, Path):
        raise ValueError('invalid_model_path')
    raw_bytes = path.read_bytes()
    if expected_sha256 is not None:
        if (
            type(expected_sha256) is not str
            or len(expected_sha256) != 64
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
        ):
            raise ValueError('model_hash_mismatch')

    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        """重複JSONキーを拒否して辞書を作る。"""
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate_model_key')
            result[key] = value
        return result

    raw = json.loads(raw_bytes, object_pairs_hook=unique_pairs)
    model = Eval2Model.from_dict(raw)
    return model


__all__ = ['Eval2Model', 'load_model', 'PhaseMode']
