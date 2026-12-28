"""Eval-3 の評価器高速化・軽量化・量子化・差分更新・ハイブリッド用モデル。

Eval-2 の原証拠と実装を変更せず、以下を研究用に分離して提供する。

- `FastEval2Model`: 既存 `Eval2Model` と完全一致する展開・共有抽出実装。
- `ArrayEval2Model`: 参照表だけを `array('d')` へ置いた同値実装。
- `QuantizedEval2Model`: 段階参照表を int16/int8 固定小数点へ丸めた近似実装。
- `project_model`: 既存モデルから一部パターンだけを残した射影モデル。
- `HybridEvaluator`: 複数評価器を石数境界または固定重みで混合する評価器。
- `IncrementalPatternModel`: 3進indexを盤面差分で更新する研究用実装。
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from math import isfinite
import sys
from typing import cast

from reversi_player import eval_2_model as _base
from reversi_player.bitboard import BitPosition
from reversi_player.eval_2_features import FeatureSpec
from reversi_player.eval_2_model import Eval2Model
from reversi_player.eval_2_patterns import compile_patterns

_M_DIAG = _base._M_DIAG
_M_VCOL = _base._M_VCOL
_VMASK = {2: 0x0101, 3: 0x010101, 4: 0x01010101}

_FloatSingle = Callable[[int, int, Sequence[float]], float]
_FloatBlend = Callable[[int, int, float, float, Sequence[float], Sequence[float]], float]
_IntSingle = Callable[[int, int, Sequence[int]], int]
_IntBlend = Callable[[int, int, float, float, Sequence[int], Sequence[int]], float]


@dataclass(frozen=True)
class _GroupOp:
    """1つのD4像の連続セルを固定長の参照表へまとめた局所演算。"""

    vertical: bool
    shift: int
    mask: int
    width: int
    table: tuple[int, ...]
    mult: int = 0
    pack_shift: int = 0


def _group_table(width: int, powers: tuple[int, ...]) -> tuple[int, ...]:
    """幅widthの自分のビット列と相手のビット列から3進寄与を返す表を作る。

    powers[i] はビット列の下位i番目に対応する3進の重みである。
    """
    table = [0] * (1 << (2 * width))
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
    return tuple(table)


def _variant_ops_v2(bits: tuple[int, ...], cell_count: int) -> tuple[_GroupOp, ...]:
    """1つのD4像の座標列を、水平・垂直の連続セル参照表へ変換する。

    1バイト内の水平連続セルと、同じ列の垂直連続セルを最大4マスまで
    まとめ、角パターンで発生する1セル単位の参照を減らす。垂直列の
    抽出には開始行を含むシフトとマジック乗算を使う。
    """
    ordered: list[tuple[int, int, int, int]] = []
    for position, bit in enumerate(bits):
        power = 3 ** (cell_count - 1 - position)
        ordered.append((bit >> 3, bit & 7, bit >> 3, power))
    groups: list[_GroupOp] = []
    index = 0
    while index < len(ordered):
        byte, x, _y, power = ordered[index]
        run = [ordered[index]]
        cursor = index + 1
        direction = 0
        # 同じバイト内で同一方向に連続する水平ビット列を最大4マスまでまとめる。
        while cursor < len(ordered) and len(run) < 4:
            other_byte, other_x, _other_y, _other_power = ordered[cursor]
            if other_byte != byte:
                break
            delta = other_x - run[-1][1]
            if abs(delta) != 1 or (direction and delta != direction):
                break
            direction = delta
            run.append(ordered[cursor])
            cursor += 1
        if len(run) >= 2:
            offsets = [item[1] for item in run]
            first = min(offsets)
            width = len(run)
            by_offset = {item[1]: item[3] for item in run}
            powers = tuple(by_offset[first + bit_index] for bit_index in range(width))
            groups.append(
                _GroupOp(
                    False,
                    8 * byte + first,
                    (1 << width) - 1,
                    width,
                    _group_table(width, powers),
                )
            )
            index = cursor
            continue
        # 同じ列で行方向に連続するセルを、開始行を含むシフトと乗算でまとめる。
        run = [ordered[index]]
        cursor = index + 1
        direction = 0
        while cursor < len(ordered) and len(run) < 4:
            _other_byte, other_x, other_y, _other_power = ordered[cursor]
            if other_x != x:
                break
            delta = other_y - run[-1][2]
            if abs(delta) != 1 or (direction and delta != direction):
                break
            direction = delta
            run.append(ordered[cursor])
            cursor += 1
        if len(run) >= 2:
            ys = [item[2] for item in run]
            first_y = min(ys)
            width = len(run)
            by_y = {item[2]: item[3] for item in run}
            powers = tuple(by_y[first_y + bit_index] for bit_index in range(width))
            mult = sum(1 << (8 * (width - 1) - 7 * i) for i in range(width))
            groups.append(
                _GroupOp(
                    True,
                    x + 8 * first_y,
                    _VMASK[width],
                    width,
                    _group_table(width, powers),
                    mult,
                    8 * (width - 1),
                )
            )
            index = cursor
            continue
        groups.append(_GroupOp(False, 8 * byte + x, 1, 1, (0, power, 2 * power, 0)))
        index += 1
    return tuple(groups)


def _compile_ops(
    spec: FeatureSpec, *, integer: bool
) -> tuple[Callable[..., object], Callable[..., object]]:
    """モデル固有の参照列を展開した単一・補間用の評価関数を生成する。

    参照列の抽出を単一・補間で共有し、パターン別ループを直線コードへ
    展開する。加算順序は Eval2Model と一致させ、速度変更候補が元モデルと
    同じ値を返せるようにする。integer=True では整数参照表を整数加算し、
    補間時だけ重みを掛ける。
    """
    rows: list[tuple[int, int, str]] = []
    vcols: list[tuple[int, int, str]] = []
    diags: list[tuple[int, int, str]] = []
    others: list[tuple[int, int, tuple[_GroupOp, ...]]] = []
    tables: list[tuple[int, ...]] = []
    table_names: dict[int, str] = {}

    def register(table: tuple[int, ...]) -> str:
        key = id(table)
        existing = table_names.get(key)
        if existing is not None:
            return existing
        name = f'_t{len(tables)}'
        tables.append(table)
        table_names[key] = name
        return name

    for offset, pattern in zip(spec.offsets, spec.patterns, strict=True):
        cell_count = len(pattern.coordinates)
        for masks in pattern.masks:
            bits = tuple(mask.bit_length() - 1 for mask in masks)
            xs = tuple(bit & 7 for bit in bits)
            ys = tuple(bit >> 3 for bit in bits)
            if len(set(ys)) == 1 and cell_count <= 8:
                rows.append((offset, 8 * ys[0], register(_base._line_table(cell_count, xs))))
            elif len(set(xs)) == 1 and cell_count <= 8:
                vcols.append((offset, xs[0], register(_base._line_table(cell_count, ys))))
            elif len(set(xs)) == cell_count and cell_count <= 8:
                bit_mask = 0
                for mask in masks:
                    bit_mask |= mask
                diags.append((offset, bit_mask, register(_base._line_table(cell_count, xs))))
            else:
                base_count = len(_base._variant_ops(bits, cell_count))
                others.append((offset, base_count, _variant_ops_v2(bits, cell_count)))

    row_shifts = sorted({shift for _offset, shift, _table in rows})
    vcol_xs = sorted({cx for _offset, cx, _table in vcols})
    diag_masks = sorted({mask for _offset, mask, _table in diags})
    row_index = {shift: k for k, shift in enumerate(row_shifts)}
    vcol_index = {cx: k for k, cx in enumerate(vcol_xs)}
    diag_index = {mask: k for k, mask in enumerate(diag_masks)}

    for _offset, _base_count, groups in others:
        for group in groups:
            register(group.table)

    def table_expr(own_bits: str, other_bits: str, width: int, name: str) -> str:
        return f'{name}[({own_bits}) | (({other_bits}) << {width})]'

    def emit_ops(body: list[str], *, single: bool) -> None:
        for offset, shift, table_name in rows:
            k = row_index[shift]
            column = f'{offset} + {table_name}[rs{k}]'
            if single:
                body.append(f'acc += sw[{column}]')
            else:
                body.append(f'a0 += sw0[{column}]')
                body.append(f'a1 += sw1[{column}]')
        for offset, cx, table_name in vcols:
            k = vcol_index[cx]
            column = f'{offset} + {table_name}[vob{k} | (vtb{k} << 8)]'
            if single:
                body.append(f'acc += sw[{column}]')
            else:
                body.append(f'a0 += sw0[{column}]')
                body.append(f'a1 += sw1[{column}]')
        for offset, bit_mask, table_name in diags:
            k = diag_index[bit_mask]
            column = f'{offset} + {table_name}[dob{k} | (dtb{k} << 8)]'
            if single:
                body.append(f'acc += sw[{column}]')
            else:
                body.append(f'a0 += sw0[{column}]')
                body.append(f'a1 += sw1[{column}]')
        # Eval2Model は op2・op3・それ以外の順に加算する。浮動小数の加算順序まで
        # 一致させるため、使う演算表が少ない場合も元の分類順で展開する。
        ordered = [item for want in (2, 3) for item in others if item[1] == want]
        ordered += [item for item in others if item[1] not in (2, 3)]
        for offset, _base_count, groups in ordered:
            parts: list[str] = []
            for group in groups:
                table_name = register(group.table)
                low_mask = (1 << group.width) - 1
                if group.vertical:
                    own_bits = (
                        f'((((own >> {group.shift}) & {group.mask}) * {group.mult})'
                        f' >> {group.pack_shift}) & {low_mask}'
                    )
                    other_bits = (
                        f'((((other >> {group.shift}) & {group.mask}) * {group.mult})'
                        f' >> {group.pack_shift}) & {low_mask}'
                    )
                else:
                    own_bits = f'((own >> {group.shift}) & {group.mask})'
                    other_bits = f'((other >> {group.shift}) & {group.mask})'
                parts.append(table_expr(own_bits, other_bits, group.width, table_name))
            expression = ' + '.join(parts)
            if single:
                body.append(f'acc += sw[{offset} + ({expression})]')
            else:
                body.append(f'a0 += sw0[{offset} + ({expression})]')
                body.append(f'a1 += sw1[{offset} + ({expression})]')

    def make_function(name: str, *, single: bool) -> Callable[..., object]:
        default_args = [f'_t{k}=_t{k}' for k in range(len(tables))]
        body: list[str] = []
        if single:
            args = 'own, other, sw'
            body.append('acc = 0' if integer else 'acc = 0.0')
        else:
            args = 'own, other, w0, w1, sw0, sw1'
            body.append('a0 = 0' if integer else 'a0 = 0.0')
            body.append('a1 = 0' if integer else 'a1 = 0.0')
        for k, shift in enumerate(row_shifts):
            body.append(f'rs{k} = ((own >> {shift}) & 255) | (((other >> {shift}) & 255) << 8)')
        for k, cx in enumerate(vcol_xs):
            body.append(f'vob{k} = ((((own >> {cx}) & {_M_DIAG}) * {_M_VCOL}) >> 56) & 255')
            body.append(f'vtb{k} = ((((other >> {cx}) & {_M_DIAG}) * {_M_VCOL}) >> 56) & 255')
        for k, bit_mask in enumerate(diag_masks):
            body.append(f'dob{k} = (((own & {bit_mask}) * {_M_DIAG}) >> 56) & 255')
            body.append(f'dtb{k} = (((other & {bit_mask}) * {_M_DIAG}) >> 56) & 255')
        emit_ops(body, single=single)
        body.append('return acc' if single else 'return w0 * a0 + w1 * a1')
        source = (
            f'def {name}({", ".join([args, *default_args])}):\n    ' + '\n    '.join(body) + '\n'
        )
        namespace: dict[str, object] = {f'_t{k}': table for k, table in enumerate(tables)}
        exec(compile(source, '<eval_3_fast>', 'exec'), namespace)
        return cast(Callable[..., object], namespace[name])

    return make_function('_fast_single', single=True), make_function('_fast_blend', single=False)


def _tuple_bytes(flat: Sequence[float]) -> int:
    """タプル参照表が保持するポインタと個別float値の概算バイト数。"""
    return sys.getsizeof(tuple(flat)) + len(flat) * sys.getsizeof(0.0)


class FastEval2Model(Eval2Model):
    """Eval2Model と同値の評価を、共有抽出と展開ループで高速に返す。

    `use_array=True` では段階参照表の実体を `array('d')` にする。
    評価値・加算順序は元モデルと完全一致する。
    """

    def __init__(
        self,
        spec: FeatureSpec,
        weights: Sequence[int],
        scale: int,
        *,
        use_array: bool = False,
    ) -> None:
        """元モデルを検証したうえで、高速評価関数と参照表を構築する。"""
        super().__init__(spec, weights, scale)
        single, blend = _compile_ops(spec, integer=False)
        self._float_single = cast(_FloatSingle, single)
        self._float_blend = cast(_FloatBlend, blend)
        flat = self._scaled_weights
        phase_width = spec.phase_width
        phase_count = len(spec.anchors)
        phase_tables: tuple[Sequence[float], ...]
        if use_array:
            packed = array('d', flat)
            phase_tables = tuple(
                packed[phase * phase_width : (phase + 1) * phase_width]
                for phase in range(phase_count)
            )
            self._storage_bytes = sum(sys.getsizeof(table) for table in phase_tables)
            self._uses_array = True
        else:
            phase_tables = tuple(
                flat[phase * phase_width : (phase + 1) * phase_width]
                for phase in range(phase_count)
            )
            self._storage_bytes = sum(sys.getsizeof(table) for table in phase_tables) + len(
                flat
            ) * sys.getsizeof(0.0)
            self._uses_array = False
        self._float_phase_tables = phase_tables
        # 元の平板タプルは評価に使わないため、参照を切ってメモリを解放する。
        self._scaled_weights = ()

    @property
    def uses_array(self) -> bool:
        """参照表を固定長配列に置いているかを返す。"""
        return self._uses_array

    @property
    def storage_bytes(self) -> int:
        """参照表の概算保持バイト数を返す。"""
        return self._storage_bytes

    def _evaluate_own(self, own: int, other: int, stones: int) -> float:
        """元実装と同じ加算順序の高速評価を返す。"""
        terms = self._phase_terms[stones]
        tables = self._float_phase_tables
        if len(terms) == 1:
            phase, weight = terms[0]
            return float(weight) * self._float_single(own, other, tables[phase])
        (phase0, weight0), (phase1, weight1) = terms
        return float(
            self._float_blend(
                own,
                other,
                float(weight0),
                float(weight1),
                tables[phase0],
                tables[phase1],
            )
        )

    @classmethod
    def from_model(cls, model: Eval2Model, *, use_array: bool = False) -> FastEval2Model:
        """既存モデルを検証済み係数ごと高速実装へ変換する。"""
        return cls(model.spec, model.weights, model.scale, use_array=use_array)


class ArrayEval2Model(Eval2Model):
    """段階参照表だけを `array('d')` に置いた、Eval2Model の同値実装。

    抽出ループは元実装のまま保ち、固定長配列化の効果を分離して測る。
    """

    def __init__(self, spec: FeatureSpec, weights: Sequence[int], scale: int) -> None:
        """元モデルを構築し、参照表を固定長配列へ差し替える。"""
        super().__init__(spec, weights, scale)
        flat = self._scaled_weights
        packed = array('d', flat)
        phase_width = spec.phase_width
        self._array_tables: tuple[array[float], ...] = tuple(
            packed[phase * phase_width : (phase + 1) * phase_width]
            for phase in range(len(spec.anchors))
        )
        self._storage_bytes = sum(sys.getsizeof(table) for table in self._array_tables)
        self._scaled_weights = ()

    @property
    def storage_bytes(self) -> int:
        """固定長配列の実バイト数を返す。"""
        return self._storage_bytes

    def _evaluate_own(self, own: int, other: int, stones: int) -> float:
        """元実装と同じ抽出・加算順序で、配列参照表から評価値を返す。"""
        terms = self._phase_terms[stones]
        tables = self._array_tables
        m_diag = _M_DIAG
        m_vcol = _M_VCOL
        if len(terms) == 1:
            phase, weight = terms[0]
            sw = tables[phase]
            acc = 0.0
            for offset, shift, table in self._t_row:
                acc += sw[
                    offset + table[((own >> shift) & 0xFF) | (((other >> shift) & 0xFF) << 8)]
                ]
            for offset, cx, table in self._t_vcol:
                own_byte = ((((own >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
                other_byte = ((((other >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
                acc += sw[offset + table[own_byte | (other_byte << 8)]]
            for offset, bit_mask, table in self._t_diag:
                own_byte = (((own & bit_mask) * m_diag) >> 56) & 0xFF
                other_byte = (((other & bit_mask) * m_diag) >> 56) & 0xFF
                acc += sw[offset + table[own_byte | (other_byte << 8)]]
            for offset, (s0, m0, w0, t0), (s1, m1, w1, t1) in self._t_op2:
                idx = (
                    t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0)]
                    + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1)]
                )
                acc += sw[offset + idx]
            for offset, (s0, m0, w0, t0), (s1, m1, w1, t1), (s2, m2, w2, t2) in self._t_op3:
                idx = (
                    t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0)]
                    + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1)]
                    + t2[((own >> s2) & m2) | (((other >> s2) & m2) << w2)]
                )
                acc += sw[offset + idx]
            for offset, groups in self._t_opn:
                idx = 0
                for s, m, w, t in groups:
                    idx += t[((own >> s) & m) | (((other >> s) & m) << w)]
                acc += sw[offset + idx]
            return float(weight) * acc
        (phase0, weight0), (phase1, weight1) = terms
        sw0 = tables[phase0]
        sw1 = tables[phase1]
        a0 = 0.0
        a1 = 0.0
        for offset, shift, table in self._t_row:
            column = offset + table[((own >> shift) & 0xFF) | (((other >> shift) & 0xFF) << 8)]
            a0 += sw0[column]
            a1 += sw1[column]
        for offset, cx, table in self._t_vcol:
            own_byte = ((((own >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
            other_byte = ((((other >> cx) & m_diag) * m_vcol) >> 56) & 0xFF
            column = offset + table[own_byte | (other_byte << 8)]
            a0 += sw0[column]
            a1 += sw1[column]
        for offset, bit_mask, table in self._t_diag:
            own_byte = (((own & bit_mask) * m_diag) >> 56) & 0xFF
            other_byte = (((other & bit_mask) * m_diag) >> 56) & 0xFF
            column = offset + table[own_byte | (other_byte << 8)]
            a0 += sw0[column]
            a1 += sw1[column]
        for offset, (s0, m0, w0, t0), (s1, m1, w1, t1) in self._t_op2:
            column = (
                offset
                + t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0)]
                + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1)]
            )
            a0 += sw0[column]
            a1 += sw1[column]
        for offset, (s0, m0, w0, t0), (s1, m1, w1, t1), (s2, m2, w2, t2) in self._t_op3:
            column = (
                offset
                + t0[((own >> s0) & m0) | (((other >> s0) & m0) << w0)]
                + t1[((own >> s1) & m1) | (((other >> s1) & m1) << w1)]
                + t2[((own >> s2) & m2) | (((other >> s2) & m2) << w2)]
            )
            a0 += sw0[column]
            a1 += sw1[column]
        for offset, groups in self._t_opn:
            idx = 0
            for s, m, w, t in groups:
                idx += t[((own >> s) & m) | (((other >> s) & m) << w)]
            column = offset + idx
            a0 += sw0[column]
            a1 += sw1[column]
        return float(weight0) * a0 + float(weight1) * a1

    @classmethod
    def from_model(cls, model: Eval2Model) -> ArrayEval2Model:
        """既存モデルの係数を固定長配列版へ変換する。"""
        return cls(model.spec, model.weights, model.scale)


class QuantizedEval2Model(Eval2Model):
    """段階参照表を int8/int16 固定小数点へ丸めた近似評価器。

    位相ごとに元の浮動小数参照表の最大絶対値から倍率を決め、固定長配列に
    格納する。評価値の完全一致を保証しない意図的な近似であり、精度・容量・
    速度のトレードオフを測るために使う。
    """

    def __init__(
        self,
        spec: FeatureSpec,
        weights: Sequence[int],
        scale: int,
        *,
        bits: int = 16,
    ) -> None:
        """元モデルを検証し、位相別の参照表を固定小数点配列へ量子化する。"""
        if bits not in (8, 16):
            raise ValueError('invalid_quantization_bits')
        super().__init__(spec, weights, scale)
        self._quant_bits = bits
        flat = self._scaled_weights
        phase_width = spec.phase_width
        phase_count = len(spec.anchors)
        levels = (1 << (bits - 1)) - 1
        typecode = 'h' if bits == 16 else 'b'
        quantized_tables: list[array[int]] = []
        dequant_scales: list[float] = []
        for phase in range(phase_count):
            start = phase * phase_width
            block = flat[start : start + phase_width]
            max_abs = max((abs(value) for value in block), default=0.0)
            multiplier = (levels / max_abs) if max_abs > 0.0 else 1.0
            packed = array(
                typecode,
                (
                    max(
                        -levels,
                        min(
                            levels,
                            int(value * multiplier + 0.5)
                            if value >= 0.0
                            else int(value * multiplier - 0.5),
                        ),
                    )
                    for value in block
                ),
            )
            quantized_tables.append(packed)
            dequant_scales.append(1.0 / multiplier)
        self._quant_tables: tuple[array[int], ...] = tuple(quantized_tables)
        self._dequant_scales: tuple[float, ...] = tuple(dequant_scales)
        self._storage_bytes = sum(sys.getsizeof(table) for table in self._quant_tables)
        single, blend = _compile_ops(spec, integer=True)
        self._quant_single = cast(_IntSingle, single)
        self._quant_blend = cast(_IntBlend, blend)
        self._scaled_weights = ()

    @property
    def quantization_bits(self) -> int:
        """量子化ビット幅を返す。"""
        return self._quant_bits

    @property
    def dequant_scales(self) -> tuple[float, ...]:
        """位相ごとの量子化値から元の尺度へ戻す係数を返す。"""
        return self._dequant_scales

    @property
    def storage_bytes(self) -> int:
        """量子化参照表の実バイト数を返す。"""
        return self._storage_bytes

    def _evaluate_own(self, own: int, other: int, stones: int) -> float:
        """量子化参照表の整数和を位相倍率で戻して石差推定を返す。"""
        terms = self._phase_terms[stones]
        tables = self._quant_tables
        dequant = self._dequant_scales
        if len(terms) == 1:
            phase, weight = terms[0]
            total = self._quant_single(own, other, tables[phase])
            return float(weight) * float(total) * dequant[phase]
        (phase0, weight0), (phase1, weight1) = terms
        blended = self._quant_blend(
            own,
            other,
            float(weight0) * dequant[phase0],
            float(weight1) * dequant[phase1],
            tables[phase0],
            tables[phase1],
        )
        return float(blended)

    @classmethod
    def from_model(cls, model: Eval2Model, *, bits: int = 16) -> QuantizedEval2Model:
        """既存モデルを指定ビット幅の量子化モデルへ変換する。"""
        return cls(model.spec, model.weights, model.scale, bits=bits)


def project_model(model: Eval2Model, pattern_names: Iterable[str]) -> Eval2Model:
    """既存モデルから指定パターンだけを残した射影モデルを返す。

    残すパターンの学習済み係数は元の段階配置からそのまま取り出し、除いた
    パターンの寄与を0にした場合と同じ評価になるようにする。空集合や未知の
    パターン名、重複した指定は拒否する。
    """
    requested = tuple(pattern_names)
    if not requested or len(set(requested)) != len(requested):
        raise ValueError('invalid_pattern_projection')
    by_name = {
        pattern.name: (offset, pattern)
        for offset, pattern in zip(model.spec.offsets, model.spec.patterns, strict=True)
    }
    if any(name not in by_name for name in requested):
        raise ValueError('unknown_pattern_name')
    selected_names = tuple(
        pattern.name for pattern in model.spec.patterns if pattern.name in requested
    )
    selected = tuple(by_name[name][1] for name in selected_names)
    compiled = compile_patterns(tuple((pattern.name, pattern.coordinates) for pattern in selected))
    for old, new in zip(selected, compiled, strict=True):
        if (
            old.masks != new.masks
            or old.multiplicity != new.multiplicity
            or old.table_size != new.table_size
        ):
            raise ValueError('pattern_projection_mismatch')
    spec = FeatureSpec(compiled, model.spec.anchors, model.spec.mode)
    source = model.weights
    phase_width = model.spec.phase_width
    weights: list[int] = []
    for phase in range(len(model.spec.anchors)):
        base = phase * phase_width
        for name in selected_names:
            offset, pattern = by_name[name]
            start = base + offset
            weights.extend(source[start : start + pattern.table_size])
    if len(weights) != spec.width:
        raise ValueError('pattern_projection_width_mismatch')
    return Eval2Model(spec, weights, model.scale)


@dataclass(frozen=True)
class EvaluatorComponent:
    """ハイブリッド評価器を構成する葉評価・マスク付き評価・石差評価。"""

    leaf: Callable[[BitPosition, str], float]
    masked: Callable[[BitPosition, str, int], float]
    stone: Callable[[BitPosition, str], float]


def component_from_eval2(model: Eval2Model) -> EvaluatorComponent:
    """Eval2Model 系の評価器を成分へ変換する。"""
    return EvaluatorComponent(model, model.from_mask, model.black_value)


def component_from_leaf(
    leaf: Callable[[BitPosition, str], float],
    masked: Callable[[BitPosition, str, int], float],
) -> EvaluatorComponent:
    """正規化黒視点の葉評価器を、石差尺度の成分へ変換する。

    L4 のように葉評価がすでに[-1, 1]黒視点へ丸められている評価器で使う。
    """

    def stone(board: BitPosition, turn: str) -> float:
        return leaf(board, turn) * 64.0

    return EvaluatorComponent(leaf, masked, stone)


class HybridEvaluator:
    """複数の黒視点評価器を石数境界または固定重みで組み合わせる。

    石数境界は `bounds[i]` 以下で `components[i]` を選び、最後の境界を
    超えると最後の成分を使う。固定重みは正規化した非負重みで線形結合する。
    """

    def __init__(
        self,
        components: Sequence[EvaluatorComponent],
        *,
        bounds: Sequence[int] | None = None,
        weights: Sequence[float] | None = None,
    ) -> None:
        """段階境界または固定重みの検証済みハイブリッド評価器を構築する。"""
        if not components or any(
            not isinstance(component, EvaluatorComponent) for component in components
        ):
            raise ValueError('invalid_hybrid_components')
        if bounds is not None and weights is not None:
            raise ValueError('hybrid_bounds_and_weights_mutually_exclusive')
        if bounds is not None:
            if (
                len(bounds) != len(components) - 1
                or any(type(value) is not int or not 0 <= value <= 64 for value in bounds)
                or any(left >= right for left, right in zip(bounds, bounds[1:]))
            ):
                raise ValueError('invalid_hybrid_bounds')
            self._bounds: tuple[int, ...] | None = tuple(bounds)
            self._weights: tuple[float, ...] | None = None
        elif weights is not None:
            if (
                len(weights) != len(components)
                or any(
                    type(value) not in (int, float) or not isfinite(value) or value < 0
                    for value in weights
                )
                or sum(weights) <= 0
            ):
                raise ValueError('invalid_hybrid_weights')
            total = float(sum(weights))
            self._weights = tuple(float(value) / total for value in weights)
            self._bounds = None
        else:
            raise ValueError('hybrid_requires_bounds_or_weights')
        self._components = tuple(components)

    @property
    def bounds(self) -> tuple[int, ...] | None:
        """段階境界のコピーを返す。"""
        return self._bounds

    @property
    def weights(self) -> tuple[float, ...] | None:
        """正規化済み固定重みのコピーを返す。"""
        return self._weights

    def _chosen(self, stones: int) -> int:
        bounds = self._bounds
        if bounds is None:
            return 0
        chosen = 0
        while chosen < len(bounds) and stones > bounds[chosen]:
            chosen += 1
        return chosen

    def __call__(self, board: BitPosition, turn: str) -> float:
        """黒視点の葉評価値（[-1, 1]）を返す。"""
        if not isinstance(board, BitPosition):
            raise ValueError('invalid_bitboard_position')
        if type(turn) is not str or turn not in ('B', 'W'):
            raise ValueError('invalid_turn')
        stones = (board.black | board.white).bit_count()
        bounds = self._bounds
        if bounds is not None:
            value = self._components[self._chosen(stones)].leaf(board, turn)
        else:
            weights = self._weights
            assert weights is not None
            value = 0.0
            for weight, component in zip(weights, self._components, strict=True):
                if weight:
                    value += weight * component.leaf(board, turn)
        return -1.0 if value < -1.0 else 1.0 if value > 1.0 else value

    def from_mask(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """共用マスク付きの葉評価口。各成分のマスク対応口を再利用する。"""
        if type(move_mask) is not int:
            raise ValueError('invalid_move_mask')
        if not isinstance(board, BitPosition):
            raise ValueError('invalid_bitboard_position')
        if type(turn) is not str or turn not in ('B', 'W'):
            raise ValueError('invalid_turn')
        stones = (board.black | board.white).bit_count()
        bounds = self._bounds
        if bounds is not None:
            value = self._components[self._chosen(stones)].masked(board, turn, move_mask)
        else:
            weights = self._weights
            assert weights is not None
            value = 0.0
            for weight, component in zip(weights, self._components, strict=True):
                if weight:
                    value += weight * component.masked(board, turn, move_mask)
        return -1.0 if value < -1.0 else 1.0 if value > 1.0 else value

    def unrolled(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """既存速度オプション用の葉評価口。"""
        return self.from_mask(board, turn, move_mask)

    def black_value(self, board: BitPosition, turn: str) -> float:
        """教師候補手比較用に、混合した黒視点の石差推定を返す。"""
        if not isinstance(board, BitPosition):
            raise ValueError('invalid_bitboard_position')
        if type(turn) is not str or turn not in ('B', 'W'):
            raise ValueError('invalid_turn')
        stones = (board.black | board.white).bit_count()
        bounds = self._bounds
        if bounds is not None:
            return self._components[self._chosen(stones)].stone(board, turn)
        weights = self._weights
        assert weights is not None
        value = 0.0
        for weight, component in zip(weights, self._components, strict=True):
            if weight:
                value += weight * component.stone(board, turn)
        return value


def _swap_index_table(max_cells: int) -> tuple[int, ...]:
    """3進indexの1と2の桁を交換する表を返す。"""
    size = 3**max_cells
    table = [0] * size
    for value in range(size):
        remaining = value
        swapped = 0
        power = 1
        for _ in range(max_cells):
            trit = remaining % 3
            remaining //= 3
            mapped = 2 if trit == 1 else 1 if trit == 2 else 0
            swapped += mapped * power
            power *= 3
        table[value] = swapped
    return tuple(table)


_SWAP_TABLE_CACHE: dict[int, tuple[int, ...]] = {}


def _swap_table(max_cells: int) -> tuple[int, ...]:
    """セル数別の交換表をキャッシュから返す。"""
    table = _SWAP_TABLE_CACHE.get(max_cells)
    if table is None:
        table = _swap_index_table(max_cells)
        _SWAP_TABLE_CACHE[max_cells] = table
    return table


@dataclass(frozen=True)
class _IncrementalVariant:
    """差分更新で保持する1つのD4像の情報。"""

    phase_bases: tuple[int, ...]
    cell_powers: tuple[tuple[int, int], ...]
    swap_table: tuple[int, ...]


class IncrementalPatternModel:
    """パターン評価の3進indexを盤面差分で更新する研究用実装。

    インスタンスは直前の盤面と全D4像の3進index、およびD4像ごとの段階別寄与を
    保持する。`reset` で再構築し、`update` で変化セルを含むD4像だけを更新する。
    評価値は `Eval2Model` と同じ加算順序で寄与を足し、完全一致する値を返す。
    このクラスは盤面や探索状態を変更しない。

    `lazy=True` では更新時に寄与表を読まず、評価時に必要な段階だけ寄与を
    更新する。`keep_history=True` では更新前の索引と盤面を履歴に積み、
    `undo` で直前の状態へ戻せる。どちらも研究用の比較オプションで、
    既定値は従来の即時更新・履歴なしと同じ挙動を保つ。
    """

    def __init__(
        self,
        model: Eval2Model,
        *,
        lazy: bool = False,
        keep_history: bool = False,
    ) -> None:
        """モデルのパターン定義から差分更新用の索引構造を準備する。"""
        if not isinstance(model, Eval2Model):
            raise ValueError('invalid_incremental_model')
        max_cells = max(
            (len(pattern.coordinates) for pattern in model.spec.patterns),
            default=0,
        )
        if max_cells > 9:
            raise ValueError('incremental_pattern_too_large')
        self._spec = model.spec
        self._phase_count = len(model.spec.anchors)
        self._phase_width = model.spec.phase_width
        self._scaled = model._scaled_weights
        # Eval2Model の加算順序（行・列・斜め・op2・op3・その他）に合わせて
        # D4像を並べ、寄与の総和を浮動小数の丸めまで一致させる。
        entries: list[tuple[int, int, _IncrementalVariant]] = []
        sequence = 0
        for pattern, offset in zip(model.spec.patterns, model.spec.offsets, strict=True):
            cell_count = len(pattern.coordinates)
            swap = _swap_table(cell_count)
            phase_bases = tuple(
                phase * self._phase_width + offset for phase in range(self._phase_count)
            )
            for masks in pattern.masks:
                bits = tuple(mask.bit_length() - 1 for mask in masks)
                xs = tuple(bit & 7 for bit in bits)
                ys = tuple(bit >> 3 for bit in bits)
                if len(set(ys)) == 1 and cell_count <= 8:
                    category = 0
                elif len(set(xs)) == 1 and cell_count <= 8:
                    category = 1
                elif len(set(xs)) == cell_count and cell_count <= 8:
                    category = 2
                else:
                    base_count = len(_base._variant_ops(bits, cell_count))
                    category = 3 if base_count == 2 else 4 if base_count == 3 else 5
                cell_powers = tuple(
                    (bit, 3 ** (cell_count - 1 - position)) for position, bit in enumerate(bits)
                )
                entries.append(
                    (
                        category,
                        sequence,
                        _IncrementalVariant(phase_bases, cell_powers, swap),
                    )
                )
                sequence += 1
        entries.sort(key=lambda item: (item[0], item[1]))
        self._variants = tuple(item[2] for item in entries)
        cell_variants: list[list[int]] = [[] for _ in range(64)]
        for variant_id, variant in enumerate(self._variants):
            for cell, _power in variant.cell_powers:
                cell_variants[cell].append(variant_id)
        self._cell_variants = tuple(tuple(ids) for ids in cell_variants)
        self._indexes = [0] * len(self._variants)
        self._black_contribs: list[list[float]] = [
            [0.0] * len(self._variants) for _ in range(self._phase_count)
        ]
        self._white_contribs: list[list[float]] = [
            [0.0] * len(self._variants) for _ in range(self._phase_count)
        ]
        self._black = 0
        self._white = 0
        self._stones = 0
        self._lazy = bool(lazy)
        self._keep_history = bool(keep_history)
        # 段階ごとに寄与が古い可能性のあるD4像ID。遅延更新でのみ使う。
        self._dirty: list[set[int]] = [set() for _ in range(self._phase_count)]
        # (old_black, old_white, old_stones, [(variant_id, old_index), ...])
        self._history: list[tuple[int, int, int, list[tuple[int, int]]]] = []

    @property
    def variant_count(self) -> int:
        """保持するD4像の数を返す。"""
        return len(self._variants)

    @property
    def stones(self) -> int:
        """現在の盤面の占有石数を返す。"""
        return self._stones

    @property
    def history_depth(self) -> int:
        """巻き戻し可能な更新履歴の長さを返す。"""
        return len(self._history)

    @staticmethod
    def _compute_variant_index(variant: _IncrementalVariant, black: int, white: int) -> int:
        index = 0
        for cell, power in variant.cell_powers:
            if (black >> cell) & 1:
                index += power
            elif (white >> cell) & 1:
                index += 2 * power
        return index

    def _set_contributions(self, variant_id: int, index: int) -> None:
        """指定D4像の3進indexから両手番視点の段階別寄与を更新する。"""
        variant = self._variants[variant_id]
        swapped = variant.swap_table[index]
        scaled = self._scaled
        for phase, base in enumerate(variant.phase_bases):
            self._black_contribs[phase][variant_id] = scaled[base + index]
            self._white_contribs[phase][variant_id] = scaled[base + swapped]

    def reset(self, board: BitPosition) -> None:
        """盤面から全D4像の3進indexと段階別寄与を再構築する。"""
        if not isinstance(board, BitPosition):
            raise ValueError('invalid_bitboard_position')
        self._black = board.black
        self._white = board.white
        self._stones = (board.black | board.white).bit_count()
        self._history.clear()
        for dirty in self._dirty:
            dirty.clear()
        for variant_id, variant in enumerate(self._variants):
            index = self._compute_variant_index(variant, board.black, board.white)
            self._indexes[variant_id] = index
            if self._lazy:
                for dirty in self._dirty:
                    dirty.add(variant_id)
            else:
                self._set_contributions(variant_id, index)

    def update(self, board: BitPosition) -> int:
        """直前の盤面から変化したセルを含むD4像だけを更新し、変更像数を返す。"""
        if not isinstance(board, BitPosition):
            raise ValueError('invalid_bitboard_position')
        old_black, old_white = self._black, self._white
        old_stones = self._stones
        new_black, new_white = board.black, board.white
        changed_mask = (old_black ^ new_black) | (old_white ^ new_white)
        if not changed_mask:
            if self._keep_history:
                self._history.append((old_black, old_white, old_stones, []))
            return 0
        changed_cells: list[int] = []
        mask = changed_mask
        while mask:
            bit = mask & -mask
            changed_cells.append(bit.bit_length() - 1)
            mask ^= bit
        affected: set[int] = set()
        for cell in changed_cells:
            affected.update(self._cell_variants[cell])
        updated = 0
        changes: list[tuple[int, int]] = []
        for variant_id in sorted(affected):
            variant = self._variants[variant_id]
            old_index = self._indexes[variant_id]
            new_index = old_index
            for cell, power in variant.cell_powers:
                if not (changed_mask >> cell) & 1:
                    continue
                old_state = 1 if (old_black >> cell) & 1 else 2 if (old_white >> cell) & 1 else 0
                new_state = 1 if (new_black >> cell) & 1 else 2 if (new_white >> cell) & 1 else 0
                if new_state != old_state:
                    new_index += (new_state - old_state) * power
            if new_index != old_index:
                self._indexes[variant_id] = new_index
                changes.append((variant_id, old_index))
                if self._lazy:
                    for dirty in self._dirty:
                        dirty.add(variant_id)
                else:
                    self._set_contributions(variant_id, new_index)
                updated += 1
        if self._keep_history:
            self._history.append((old_black, old_white, old_stones, changes))
        self._black = new_black
        self._white = new_white
        self._stones = (new_black | new_white).bit_count()
        return updated

    def undo(self) -> None:
        """直前の `update` 前の盤面・索引・寄与へ巻き戻す。

        履歴が空の場合は `incremental_undo_empty` を送出する。
        遅延更新では巻き戻したD4像を未反映扱いにして次回評価時に再読込する。
        """
        if not self._history:
            raise ValueError('incremental_undo_empty')
        old_black, old_white, old_stones, changes = self._history.pop()
        for variant_id, old_index in changes:
            self._indexes[variant_id] = old_index
            if self._lazy:
                for dirty in self._dirty:
                    dirty.add(variant_id)
            else:
                self._set_contributions(variant_id, old_index)
        self._black = old_black
        self._white = old_white
        self._stones = old_stones

    def _refresh_phase(self, phase: int) -> None:
        """遅延更新で未反映のD4像の寄与を指定段階だけ再読込する。"""
        dirty = self._dirty[phase]
        if not dirty:
            return
        scaled = self._scaled
        black_contribs = self._black_contribs[phase]
        white_contribs = self._white_contribs[phase]
        for variant_id in dirty:
            variant = self._variants[variant_id]
            index = self._indexes[variant_id]
            base = variant.phase_bases[phase]
            black_contribs[variant_id] = scaled[base + index]
            white_contribs[variant_id] = scaled[base + variant.swap_table[index]]
        dirty.clear()

    def _sum_contribs(self, contribs: list[float]) -> float:
        """Eval2Model と同じ順序で浮動小数の寄与を加算する。"""
        total = 0.0
        for value in contribs:
            total += value
        return total

    def own_value(self, turn: str) -> float:
        """現在の盤面の手番視点の石差推定を返す。"""
        if type(turn) is not str or turn not in ('B', 'W'):
            raise ValueError('invalid_turn')
        terms = self._spec.phase_weights(self._stones)
        if self._lazy:
            for phase, _weight in terms:
                self._refresh_phase(phase)
        contribs = self._black_contribs if turn == 'B' else self._white_contribs
        if len(terms) == 1:
            phase, weight = terms[0]
            return float(weight) * self._sum_contribs(contribs[phase])
        (phase0, weight0), (phase1, weight1) = terms
        return float(weight0) * self._sum_contribs(contribs[phase0]) + float(
            weight1
        ) * self._sum_contribs(contribs[phase1])

    def black_value(self, turn: str) -> float:
        """現在の盤面の黒視点の石差推定を返す。"""
        value = self.own_value(turn)
        return value if turn == 'B' else -value

    def leaf_value(self, turn: str) -> float:
        """探索葉形式の[-1, 1]正規化黒視点値を返す。"""
        value = self.black_value(turn) / 64.0
        return -1.0 if value < -1.0 else 1.0 if value > 1.0 else value


def table_memory_bytes(model: Eval2Model) -> int:
    """評価器の参照表が保持するおおよそのバイト数を返す。"""
    if isinstance(model, (FastEval2Model, ArrayEval2Model, QuantizedEval2Model)):
        return model.storage_bytes
    return _tuple_bytes(model._scaled_weights)


__all__ = [
    'ArrayEval2Model',
    'EvaluatorComponent',
    'FastEval2Model',
    'HybridEvaluator',
    'IncrementalPatternModel',
    'QuantizedEval2Model',
    'component_from_eval2',
    'component_from_leaf',
    'project_model',
    'table_memory_bytes',
]
