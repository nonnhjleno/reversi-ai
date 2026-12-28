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
_M_DIAG = 0x0101010101010101
_M_VCOL = 0x0102040810204080
_LINE_TABLE_CACHE: dict[tuple[int, tuple[int, ...]], tuple[int, ...]] = {}


def _line_table(cell_count: int, offsets: tuple[int, ...]) -> tuple[int, ...]:
    """8ビット以下の座標列に対する16-bit (own|other<<8) -> 3進index変換表を返す。"""
    key = (cell_count, offsets)
    cached = _LINE_TABLE_CACHE.get(key)
    if cached is not None:
        return cached
    powers = tuple(3 ** (cell_count - 1 - pos) for pos in range(cell_count))
    # バイトごとの寄与を先に集計し、65,536通りの組合わせは参照だけで作る。
    # 味方優先（own が立つマスでは other を数えない）を other_byte & ~own_byte で保つ。
    own_part = [0] * 256
    other_part = [0] * 256
    for byte in range(256):
        own = 0
        other = 0
        for pos, bit_offset in enumerate(offsets):
            if (byte >> bit_offset) & 1:
                own += powers[pos]
                other += 2 * powers[pos]
        own_part[byte] = own
        other_part[byte] = other
    result = tuple(
        own_part[own_byte] + other_part[other_byte & ~own_byte]
        for other_byte in range(256)
        for own_byte in range(256)
    )
    _LINE_TABLE_CACHE[key] = result
    return result


@dataclass(frozen=True)
class _Group:
    """1バイト内の連続する最大4マスを3進桁へ写す参照表。"""

    shift: int
    mask: int
    width: int
    table: tuple[int, ...]


def _variant_ops(variant: tuple[int, ...], cell_count: int) -> tuple[_Group, ...]:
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


_RawGroup = tuple[int, int, int, tuple[int, ...]]


class Eval2Model:
    """手番視点の石差推定を返す、pure Pythonのパターン評価器。

    係数は局面段階ごとの整数テーブルで保持する。各パターンのD4像の和を
    幾何学的重複度で割り、段階基底を掛けて足す。葉評価では黒視点へ符号を
    そろえ、石差64を1とする[-1, 1]へ丸める。
    """

    def __init__(self, spec: FeatureSpec, weights: Sequence[int], scale: int) -> None:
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

        # 重複度とscaleを事前除算し、評価時の除算と重複度別集計を省く。
        scaled = [0.0] * len(checked)
        for phase in range(len(spec.anchors)):
            base = phase * spec.phase_width
            for offset, pattern in zip(spec.offsets, spec.patterns, strict=True):
                inv = 1.0 / (pattern.multiplicity * scale)
                start = base + offset
                end = start + pattern.table_size
                for index in range(start, end):
                    scaled[index] = checked[index] * inv
        self._scaled_weights = tuple(scaled)

        flat_row: list[tuple[int, int, tuple[int, ...]]] = []
        flat_vcol: list[tuple[int, int, tuple[int, ...]]] = []
        flat_diag: list[tuple[int, int, tuple[int, ...]]] = []
        ops_2: list[tuple[int, _RawGroup, _RawGroup]] = []
        ops_3: list[tuple[int, _RawGroup, _RawGroup, _RawGroup]] = []
        ops_other: list[tuple[int, tuple[_RawGroup, ...]]] = []

        for offset, pattern in zip(spec.offsets, spec.patterns, strict=True):
            cell_count = len(pattern.coordinates)
            for masks in pattern.masks:
                bits = tuple(mask.bit_length() - 1 for mask in masks)
                xs = tuple(bit & 7 for bit in bits)
                ys = tuple(bit >> 3 for bit in bits)
                if len(set(ys)) == 1 and cell_count <= 8:
                    flat_row.append((offset, 8 * ys[0], _line_table(cell_count, xs)))
                elif len(set(xs)) == 1 and cell_count <= 8:
                    flat_vcol.append((offset, xs[0], _line_table(cell_count, ys)))
                elif len(set(xs)) == cell_count and cell_count <= 8:
                    bit_mask = 0
                    for mask in masks:
                        bit_mask |= mask
                    flat_diag.append((offset, bit_mask, _line_table(cell_count, xs)))
                else:
                    groups = _variant_ops(bits, cell_count)
                    raw_groups = tuple((g.shift, g.mask, g.width, g.table) for g in groups)
                    if len(raw_groups) == 2:
                        ops_2.append((offset, raw_groups[0], raw_groups[1]))
                    elif len(raw_groups) == 3:
                        ops_3.append((offset, raw_groups[0], raw_groups[1], raw_groups[2]))
                    else:
                        ops_other.append((offset, raw_groups))

        self._t_row = tuple(flat_row)
        self._t_vcol = tuple(flat_vcol)
        self._t_diag = tuple(flat_diag)
        self._t_op2 = tuple(ops_2)
        self._t_op3 = tuple(ops_3)
        self._t_opn = tuple(ops_other)
        self._phase_terms = tuple(spec.phase_weights(stones) for stones in range(65))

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

    def _evaluate_own(self, own: int, other: int, stones: int) -> float:
        """1回のindex計算で段階参照・補間をまとめて石差推定を返す。"""
        terms = self._phase_terms[stones]
        sw = self._scaled_weights
        phase_width = self._phase_width
        m_diag = _M_DIAG
        m_vcol = _M_VCOL
        if len(terms) == 1:
            base = terms[0][0] * phase_width
            pw = terms[0][1]
            acc = 0.0
            for off, sh, tbl in self._t_row:
                acc += sw[base + off + tbl[((own >> sh) & 0xFF) | (((other >> sh) & 0xFF) << 8)]]
            for off, cx, tbl in self._t_vcol:
                ob = ((((own >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
                tb = ((((other >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
                acc += sw[base + off + tbl[ob | (tb << 8)]]
            for off, bm, tbl in self._t_diag:
                ob = (((own & bm) * m_diag) >> 56) & 0xFF
                tb = (((other & bm) * m_diag) >> 56) & 0xFF
                acc += sw[base + off + tbl[ob | (tb << 8)]]
            for off, (s0, m0, w0, t0), (s1, m1, w1, t1) in self._t_op2:
                idx = (
                    t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0)]
                    + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1)]
                )
                acc += sw[base + off + idx]
            for off, (s0, m0, w0, t0), (s1, m1, w1, t1), (s2, m2, w2, t2) in self._t_op3:
                idx = (
                    t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0)]
                    + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1)]
                    + t2[((own >> s2) & m2) | (((other >> s2) & m2) << w2)]
                )
                acc += sw[base + off + idx]
            for off, gs in self._t_opn:
                idx = 0
                for s, m, w, t in gs:
                    idx += t[((own >> s) & m) | (((other >> s) & m) << w)]
                acc += sw[base + off + idx]
            return pw * acc

        (p0, pw0), (p1, pw1) = terms
        b0 = p0 * phase_width
        b1 = p1 * phase_width
        a0 = 0.0
        a1 = 0.0
        for off, sh, tbl in self._t_row:
            col = off + tbl[((own >> sh) & 0xFF) | (((other >> sh) & 0xFF) << 8)]
            a0 += sw[b0 + col]
            a1 += sw[b1 + col]
        for off, cx, tbl in self._t_vcol:
            ob = ((((own >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
            tb = ((((other >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
            col = off + tbl[ob | (tb << 8)]
            a0 += sw[b0 + col]
            a1 += sw[b1 + col]
        for off, bm, tbl in self._t_diag:
            ob = (((own & bm) * m_diag) >> 56) & 0xFF
            tb = (((other & bm) * m_diag) >> 56) & 0xFF
            col = off + tbl[ob | (tb << 8)]
            a0 += sw[b0 + col]
            a1 += sw[b1 + col]
        for off, (s0, m0, w0_, t0), (s1, m1, w1_, t1) in self._t_op2:
            col = (
                off
                + t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0_)]
                + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1_)]
            )
            a0 += sw[b0 + col]
            a1 += sw[b1 + col]
        for off, (s0, m0, w0_, t0), (s1, m1, w1_, t1), (s2, m2, w2_, t2) in self._t_op3:
            col = (
                off
                + t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0_)]
                + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1_)]
                + t2[((own >> s2) & m2) | (((other >> s2) & m2) << w2_)]
            )
            a0 += sw[b0 + col]
            a1 += sw[b1 + col]
        for off, gs in self._t_opn:
            idx = 0
            for s, m, w, t in gs:
                idx += t[((own >> s) & m) | (((other >> s) & m) << w)]
            col = off + idx
            a0 += sw[b0 + col]
            a1 += sw[b1 + col]
        return pw0 * a0 + pw1 * a1

    def own_value(self, board: BitPosition, turn: str) -> float:
        """手番側の視点で、パターン評価の石差推定を返す。"""
        if not isinstance(board, BitPosition):
            raise ValueError('invalid_bitboard_position')
        if type(turn) is not str or turn not in ('B', 'W'):
            raise ValueError('invalid_turn')
        own, other = (board.black, board.white) if turn == 'B' else (board.white, board.black)
        return self._evaluate_own(own, other, (own | other).bit_count())

    def black_value(self, board: BitPosition, turn: str) -> float:
        """黒視点の石差推定を返す。"""
        value = self.own_value(board, turn)
        return value if turn == 'B' else -value

    def __call__(self, board: BitPosition, turn: str) -> float:
        """探索の葉評価用に、黒視点の[-1, 1]正規化値を返す。"""
        value = self.black_value(board, turn) / 64.0
        return -1.0 if value < -1.0 else 1.0 if value > 1.0 else value

    def from_mask(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """共用マスク付きの葉評価口。パターン評価ではマスクを使わない。"""
        if type(move_mask) is not int:
            raise ValueError('invalid_move_mask')
        return self(board, turn)

    def unrolled(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """既存速度オプションの葉評価口として同じ評価を返す。"""
        return self.from_mask(board, turn, move_mask)

    def predict_row(self, row: Sequence[tuple[int, float]]) -> float:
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
