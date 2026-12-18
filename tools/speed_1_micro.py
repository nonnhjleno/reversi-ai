"""TTキー、固定長スロット、popcountの境界費用を測る。"""

from __future__ import annotations

import importlib
import sys
from array import array
from collections.abc import Callable
from time import perf_counter_ns
from typing import cast

from reversi_player import manual_evaluation as evaluation


def _measure(cases: dict[str, Callable[[], int]], repeats: int) -> dict[str, list[int]]:
    """全候補の戻り値を照合し、順序を回転して経過nsを保存する。"""
    names = list(cases)
    expected = cases[names[0]]()
    results: dict[str, list[int]] = {name: [] for name in names}
    for repeat in range(repeats):
        offset = repeat % len(names)
        for name in names[offset:] + names[:offset]:
            start = perf_counter_ns()
            result = cases[name]()
            results[name].append(perf_counter_ns() - start)
            if result != expected:
                raise ValueError(f'micro_result_mismatch: {name}')
    return results


def run(plan: dict[str, object]) -> dict[str, object]:
    """同一データの表現間で、キー往復・配列アクセス・popcountを測る。"""
    from tools.speed_1 import _load
    from reversi_player.bitboard import BitPosition

    count, repeats = int(str(plan['calls'])), int(str(plan['repeats']))
    position = _load()[1][str(plan['position'])]
    board = BitPosition.from_rows(tuple(position['board']))
    mask = (1 << 64) - 1
    values = [(board.black ^ (i << 43), board.white ^ (i << 42), i & 1) for i in range(count)]

    def tuple_key() -> int:
        """タプルを構成し、フィールドを取得して検算する。"""
        result = 0
        for black, white, color in values:
            key = (black, white, color)
            a, b, c = key
            result += a ^ b ^ c
        return result

    def integer_key() -> int:
        """129bitをパックし、全フィールドを取り出して検算する。"""
        result = 0
        for black, white, color in values:
            key = black | (white << 64) | (color << 128)
            result += (key & mask) ^ ((key >> 64) & mask) ^ (key >> 128)
        return result

    def list_slots() -> int:
        """Python listから整数枠を順に読む。"""
        return sum(list_data[i] for i in range(count))

    def array_slots() -> int:
        """arrayから整数枠を順に読む。"""
        return sum(array_data[i] for i in range(count))

    bits = [v[0] for v in values]
    list_data = bits.copy()
    array_data = array('Q', bits)
    data: dict[str, object] = {
        'calls': count,
        'key_ns': _measure({'tuple': tuple_key, 'python_int': integer_key}, repeats),
        'slot_ns': _measure({'list': list_slots, 'array_Q': array_slots}, repeats),
        'storage_bytes': {
            'list_shallow': sys.getsizeof(list_data),
            'array_Q': sys.getsizeof(array_data),
            'tuple_shallow': sys.getsizeof(values[-1]),
            'int129': sys.getsizeof(values[-1][0] | (1 << 128)),
        },
    }
    eval_count = max(1, count // 32)

    def mobility() -> int:
        """両色の合法手maskとpopcountから特徴量を計算する。"""
        return sum(evaluation._mobility(board) for _ in range(eval_count))

    def features() -> int:
        """W0の非終局特徴を一式生成する。"""
        return sum(sum(evaluation._features(board)) for _ in range(eval_count))

    def score() -> int:
        """W0の特徴抽出と重み付けを実行する。"""
        return sum(int(evaluation._mobility_value(board, 'B') * 5000) for _ in range(eval_count))

    data['eval_calls'] = eval_count
    data['eval_ns'] = {
        name: _measure({name: operation}, repeats * 2)[name]
        for name, operation in (('mobility', mobility), ('features', features), ('score', score))
    }
    try:
        start = perf_counter_ns()
        numpy = importlib.import_module('numpy')
        data['numpy_import_ns'] = perf_counter_ns() - start
    except ModuleNotFoundError:
        data['numpy_status'] = 'unavailable'
        return data
    data['numpy_version'] = str(numpy.__version__)
    batches = {}
    for size in cast(list[int], plan['numpy_batch_sizes']):
        blocks = [bits[i : i + size] for i in range(0, count, size)]
        arrays = [numpy.asarray(block, dtype=numpy.uint64) for block in blocks]

        def py_count() -> int:
            """小バッチのPython int.bit_countを合計する。"""
            return sum(sum(map(int.bit_count, block)) for block in blocks)

        def np_count() -> int:
            """既に準備されたuint64配列で同じ合計を計算する。"""
            return sum(int(numpy.bitwise_count(block).sum()) for block in arrays)

        def np_copied() -> int:
            """Python配列からの変換を含むpopcountを測る。"""
            return sum(
                int(numpy.bitwise_count(numpy.asarray(block, dtype=numpy.uint64)).sum())
                for block in blocks
            )

        batches[str(size)] = _measure(
            {'python': py_count, 'numpy_ready': np_count, 'numpy_from_list': np_copied}, repeats
        )
    data['popcount_batch_ns'] = batches
    return data
