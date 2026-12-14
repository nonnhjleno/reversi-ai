"""Phase 11の固定局面で単独推論・コールド起動・バッチ処理を測る。"""

from __future__ import annotations

import argparse
from contextlib import AbstractContextManager, nullcontext
from importlib import import_module
from typing import TYPE_CHECKING, Callable, Sequence, cast
import hashlib
import json
import math
from pathlib import Path
import random
from statistics import median
import sys
import time

from reversi_player import bitboard, manual_evaluation, nn_evaluation

if TYPE_CHECKING:
    Case = tuple[bitboard.BitPosition, str]
    Preparation = tuple[
        Callable[[Case], object],
        Callable[[object], float],
        Callable[[list[object]], object] | None,
        AbstractContextManager[object],
    ]


def _make_model(path: Path, seed: int) -> None:
    """固定シードのLinear相当初期値を学習済みと同じ形式で保存する。"""
    generator = random.Random(seed)
    values = []
    for inputs, outputs in zip(nn_evaluation.LAYERS, nn_evaluation.LAYERS[1:]):
        bound = 1 / math.sqrt(inputs)
        values += [generator.uniform(-bound, bound) for _ in range(outputs * (inputs + 1))]
    with path.open('xb') as handle:
        handle.write(nn_evaluation.encode_parameters(nn_evaluation.NN, values))


def _peak() -> int:
    """実行中プロセスのピークRSSをバイトで返す。"""
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        class Memory(ctypes.Structure):
            """PROCESS_MEMORY_COUNTERSの値。"""

            _fields_ = [
                ('cb', wintypes.DWORD),
                ('faults', wintypes.DWORD),
                *[
                    (name, ctypes.c_size_t)
                    for name in (
                        'peak',
                        'working',
                        'peak_paged',
                        'paged',
                        'peak_nonpaged',
                        'nonpaged',
                        'pagefile',
                        'peak_pagefile',
                    )
                ],
            ]

        info = Memory()
        info.cb = ctypes.sizeof(info)
        current = ctypes.windll.kernel32.GetCurrentProcess
        current.restype = ctypes.c_void_p
        query = ctypes.windll.psapi.GetProcessMemoryInfo
        query.argtypes = [ctypes.c_void_p, ctypes.POINTER(Memory), wintypes.DWORD]
        if not query(current(), ctypes.byref(info), info.cb):
            raise OSError('process_memory_unavailable')
        return int(info.peak)
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == 'darwin' else peak * 1024)


def _prepare(method: str, model: Path) -> Preparation:
    """同じfloat32モデルから入力生成、1局面推論、一括推論を用意する。"""
    if method == 'manual':
        evaluator = manual_evaluation.evaluator('manual-mobility')
        return (
            (lambda case: case),
            (lambda case: evaluator(*cast('Case', case))),
            None,
            nullcontext(),
        )
    if method == 'ridge':
        evaluator = nn_evaluation.load_evaluator(
            model, hashlib.sha256(model.read_bytes()).hexdigest()
        )
        return (
            (lambda case: case),
            (lambda case: evaluator(*cast('Case', case))),
            None,
            nullcontext(),
        )
    kind, values = nn_evaluation.load_parameters(model)
    if kind != nn_evaluation.NN:
        raise ValueError('benchmark_requires_nn')
    reference = nn_evaluation.NeuralEvaluator.from_values(values)
    if method in ('dense', 'sparse'):
        generate = nn_evaluation.planes if method == 'dense' else nn_evaluation.active_planes

        def prepare(case: Case) -> list[int]:
            """手番相対の入力を生成する。"""
            return generate(*_relative(case))

        calculate = reference.dense if method == 'dense' else reference.sparse
        return (
            prepare,
            (lambda values: calculate(cast('Sequence[int]', values))),
            None,
            nullcontext(),
        )
    if method == 'numpy':
        np = import_module('numpy')

        layers = [
            (np.array(x.rows, dtype=np.float32), np.array(x.biases, dtype=np.float32))
            for x in reference.layers
        ]

        def batch(raw: object) -> object:
            """単一行または複数行を同じ行列演算で評価する。"""
            inputs = np.asarray(raw, dtype=np.float32)
            for i, (weight, bias) in enumerate(layers):
                inputs = inputs @ weight.T + bias
                if i < len(layers) - 1:
                    inputs = np.maximum(inputs, 0)
            return inputs

        def inputs(case: Case) -> object:
            """NumPy用の手番相対float32入力を生成する。"""
            return np.array(nn_evaluation.planes(*_relative(case)), dtype=np.float32)

        return (
            inputs,
            (lambda x: float(np.asarray(batch(x))[0])),
            (lambda x: batch(np.stack(x))),
            nullcontext(),
        )

    torch = import_module('torch')
    nn = torch.nn

    torch.set_num_threads(1)
    sequence = []
    with torch.no_grad():
        for i, (input_size, output_size, source) in enumerate(
            zip(nn_evaluation.LAYERS, nn_evaluation.LAYERS[1:], reference.layers)
        ):
            layer = nn.Linear(input_size, output_size)
            layer.weight.copy_(torch.tensor(source.rows, dtype=torch.float32))
            layer.bias.copy_(torch.tensor(source.biases, dtype=torch.float32))
            sequence.append(layer)
            if i < len(nn_evaluation.LAYERS) - 2:
                sequence.append(nn.ReLU())
    net = nn.Sequential(*sequence).eval()

    def tensor(case: Case) -> object:
        """PyTorch用の手番相対float32入力を生成する。"""
        return torch.tensor(nn_evaluation.planes(*_relative(case)), dtype=torch.float32)

    return (
        tensor,
        (lambda x: float(net(x)[0].item())),
        (lambda x: net(torch.stack(x))),
        torch.inference_mode(),
    )


def _relative(case: Case) -> tuple[int, int]:
    """盤面を手番側・相手側のビット列で返す。"""
    position, turn = case
    return (position.black, position.white) if turn == 'B' else (position.white, position.black)


def _quantiles(values: Sequence[int]) -> dict[str, int | float]:
    """ナノ秒の中央値・nearest-rank p95・最大値を求める。"""
    return {
        'median': median(values),
        'p95': sorted(values)[math.ceil(len(values) * 0.95) - 1],
        'max': max(values),
    }


def _measure(args: argparse.Namespace, cases: Sequence[tuple[str, Case]]) -> dict[str, object]:
    """起動済みの単局面コストと、一括処理を別々に計測する。"""
    t0 = time.perf_counter_ns()
    encode, forward, batch, context = _prepare(args.method, args.model)
    t1 = time.perf_counter_ns()
    output = {}
    with context:
        first = forward(encode(cases[0][1]))
        t2 = time.perf_counter_ns()
        initialization: dict[str, object] = {
            'initialize_and_load_ns': t1 - t0,
            'first_prediction_ns': t2 - t1,
            'first_value': first,
            'peak_rss_bytes': _peak(),
        }
        if args.cold:
            return initialization
        all_prep, all_eval, all_total = [], [], []
        for label, case in cases:
            for _ in range(10):
                forward(encode(case))
            prep, infer, total = [], [], []
            for _ in range(args.rounds * args.loops):
                start = time.perf_counter_ns()
                x = encode(case)
                middle = time.perf_counter_ns()
                val = forward(x)
                stop = time.perf_counter_ns()
                prep.append(middle - start)
                infer.append(stop - middle)
                total.append(stop - start)
            output[label] = {'prediction': val, 'input': prep, 'forward': infer, 'leaf': total}
            all_prep.extend(prep)
            all_eval.extend(infer)
            all_total.extend(total)
        batch_data = None
        if batch is not None:
            payload = [encode(case) for _, case in cases] * 16
            start = time.perf_counter_ns()
            for _ in range(10):
                batch(payload)
            elapsed = time.perf_counter_ns() - start
            batch_data = {'positions': len(payload) * 10, 'elapsed_ns': elapsed}
    return {
        **initialization,
        'peak_rss_bytes': _peak(),
        'input_ns': _quantiles(all_prep),
        'forward_ns': _quantiles(all_eval),
        'leaf_ns': _quantiles(all_total),
        'cases': output,
        'batch': batch_data,
    }


def main() -> None:
    """測定値を上書きせず、JSONで保存する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'method', choices=('make', 'manual', 'ridge', 'dense', 'sparse', 'numpy', 'torch')
    )
    parser.add_argument('--positions', type=Path)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--seed', type=int, default=2026120202)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--loops', type=int, default=100)
    parser.add_argument('--cold', action='store_true')
    args = parser.parse_args()
    if args.method == 'make':
        _make_model(args.model, args.seed)
        return
    if args.positions is None or args.rounds < 1 or args.loops < 1:
        parser.error('positions_and_positive_iterations_required')
    cases = []
    for row in json.loads(args.positions.read_text(encoding='utf-8')):
        position = bitboard.BitPosition.from_rows(tuple(row['rows']))
        if position.legal_mask('B') | position.legal_mask('W'):
            cases.append((row['label'], (position, row['color'])))
    result = _measure(args, cases)
    result.update(
        {
            'method': args.method,
            'executable': sys.executable,
            'version': sys.version,
            'argv': sys.argv,
            'positions_sha256': hashlib.sha256(args.positions.read_bytes()).hexdigest(),
            'model_sha256': hashlib.sha256(args.model.read_bytes()).hexdigest(),
        }
    )
    if args.out is None:
        print(json.dumps(result, ensure_ascii=True))
    else:
        with args.out.open('x', encoding='utf-8') as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write('\n')


if __name__ == '__main__':
    main()
