"""Phase 11の研究モデルを標準ライブラリで読み、非終局値を黒視点で返す。"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
import hashlib
import math
from operator import mul
from pathlib import Path
from struct import Struct
import sys
from typing import TYPE_CHECKING, Callable, Sequence

if TYPE_CHECKING:
    from reversi_player.bitboard import BitPosition

LAYERS = (128, 128, 128, 128, 1)
NN = 1
RIDGE = 2
MODEL_ENV = 'REVERSI_PHASE11_MODEL'
MODEL_HASH_ENV = 'REVERSI_PHASE11_MODEL_SHA256'
_HEADER = Struct('<8sBBI32s')
_MAGIC = b'RANGER11'
_VERSION = 1
_COUNTS = {NN: sum((n + 1) * m for n, m in zip(LAYERS, LAYERS[1:])), RIDGE: 9}
_MAX_SIZE = _HEADER.size + 4 * _COUNTS[NN]


def _check_values(kind: int, values: Sequence[float]) -> None:
    """種別に対応する要素数と有限性を照合する。"""
    if _COUNTS.get(kind) != len(values) or not all(map(math.isfinite, values)):
        raise ValueError('invalid_phase11_parameters')


def encode_parameters(kind: int, values: Sequence[float]) -> bytes:
    """行優先・バイアス後置の値を検査可能なfloat32形式へ変換する。"""
    _check_values(kind, values)
    floats = array('f', values)
    if floats.itemsize != 4 or not all(map(math.isfinite, floats)):
        raise ValueError('invalid_phase11_float32')
    if sys.byteorder == 'big':
        floats.byteswap()
    payload = floats.tobytes()
    return (
        _HEADER.pack(_MAGIC, _VERSION, kind, len(floats), hashlib.sha256(payload).digest())
        + payload
    )


def load_parameters(
    path: Path, expected_sha256: str | None = None
) -> tuple[int, tuple[float, ...]]:
    """長さ・種別・版・SHA-256・float32有限性を確認し、種別と係数列を返す。"""
    with path.open('rb') as src:
        raw = src.read(_MAX_SIZE + 1)
    if len(raw) < _HEADER.size or len(raw) > _MAX_SIZE:
        raise ValueError('invalid_phase11_model_size')
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('phase11_model_sha256_mismatch')
    magic, version, kind, count, digest = _HEADER.unpack_from(raw)
    payload = raw[_HEADER.size :]
    if (
        magic != _MAGIC
        or version != _VERSION
        or type(kind) is not int
        or _COUNTS.get(kind) != count
        or len(payload) != 4 * count
        or hashlib.sha256(payload).digest() != digest
    ):
        raise ValueError('invalid_phase11_model_header')
    values = array('f')
    if values.itemsize != 4:
        raise ValueError('invalid_phase11_float32')
    values.frombytes(payload)
    if sys.byteorder == 'big':
        values.byteswap()
    parameters = tuple(values)
    _check_values(kind, parameters)
    return kind, parameters


def planes(player: int, opponent: int) -> list[int]:
    """手番側64、相手側64の順に、各bitをa1から行優先で展開する。"""
    return [(bits >> i) & 1 for bits in (player, opponent) for i in range(64)]


def _set_bits(bits: int, offset: int) -> list[int]:
    """盤上に石がある入力要素を昇順に返す。"""
    active = []
    while bits:
        least = bits & -bits
        active.append(least.bit_length() - 1 + offset)
        bits ^= least
    return active


def active_planes(player: int, opponent: int) -> list[int]:
    """密入力で値が1になる添字のみを返す。"""
    return _set_bits(player, 0) + _set_bits(opponent, 64)


@dataclass(frozen=True)
class _Layer:
    """出力行優先の重みと出力順のバイアス。"""

    rows: tuple[tuple[float, ...], ...]
    biases: tuple[float, ...]

    def affine(self, inputs: Sequence[float]) -> list[float]:
        """活性化の前の値を出力順に返す。"""
        return [sum(map(mul, row, inputs), bias) for row, bias in zip(self.rows, self.biases)]


@dataclass(frozen=True)
class NeuralEvaluator:
    """Phase 11の全結合を実行し、手番側の正規化石差を予測する。"""

    layers: tuple[_Layer, ...]

    @classmethod
    def from_values(cls, values: Sequence[float]) -> NeuralEvaluator:
        """各層の行優先重みとバイアスを凍結する。"""
        _check_values(NN, values)
        cursor = 0
        layers = []
        for n, m in zip(LAYERS, LAYERS[1:]):
            end = cursor + n * m
            rows = tuple(tuple(values[i : i + n]) for i in range(cursor, end, n))
            layers.append(_Layer(rows, tuple(values[end : end + m])))
            cursor = end + m
        return cls(tuple(layers))

    def _hidden_tail(self, inputs: list[float]) -> float:
        """第1層の活性化前の値を受け、最終の線形出力を返す。"""
        for layer in self.layers[1:]:
            inputs = layer.affine([max(0.0, value) for value in inputs])
        return inputs[0]

    def dense(self, inputs: Sequence[float]) -> float:
        """密な128入力で参照推論する。"""
        return self._hidden_tail(self.layers[0].affine(inputs))

    def sparse(self, active: Sequence[int]) -> float:
        """第1層では着石に対応する項だけを加算する。"""
        first = self.layers[0]
        inputs = [
            sum((row[i] for i in active), bias) for row, bias in zip(first.rows, first.biases)
        ]
        return self._hidden_tail(inputs)

    def black_value(self, position: BitPosition, turn: str) -> float:
        """手番側入力を生成して計算し、有限の非終局値を黒視点へ変換する。"""
        if turn == 'B':
            return black_value(self.sparse(active_planes(position.black, position.white)), turn)
        if turn == 'W':
            return black_value(self.sparse(active_planes(position.white, position.black)), turn)
        raise ValueError('invalid_phase11_turn')


def black_value(score: float, turn: str) -> float:
    """有限の予測を非終局範囲へ収め、明示された手番から黒視点へ変換する。"""
    if not math.isfinite(score):
        raise ValueError('nonfinite_phase11_prediction')
    if turn not in ('B', 'W'):
        raise ValueError('invalid_phase11_turn')
    clipped = min(1.0, max(-1.0, score))
    return clipped if turn == 'B' else -clipped


def load_evaluator(path: Path, expected_sha256: str) -> Callable[[BitPosition, str], float]:
    """形式で評価器を選ぶ。Ridgeの特徴量は手作業評価と共有する。"""
    kind, values = load_parameters(path, expected_sha256)
    if kind == NN:
        return NeuralEvaluator.from_values(values).black_value

    if TYPE_CHECKING:
        from reversi_player import manual_evaluation
    elif __package__:
        from . import manual_evaluation
    else:
        import manual_evaluation

    def evaluate(position: BitPosition, turn: str) -> float:
        """Ridgeの8特徴量を手番側の差として採点する。"""
        features = manual_evaluation.mobility_features(position)
        slope = sum(map(mul, values[:-1], features))
        return black_value(values[-1] + (slope if turn == 'B' else -slope), turn)

    return evaluate
