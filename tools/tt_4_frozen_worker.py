"""凍結Candidate-Cのコードを使い、開発用の1局面を測定する。"""

from __future__ import annotations

import ctypes
import importlib
import json
import os
import sys
import time
from ctypes import Structure, byref, c_size_t
from ctypes.wintypes import DWORD, HANDLE
from dataclasses import asdict
from pathlib import Path


def _peak() -> int:
    """Windowsが保持するプロセス全体のピークworking setを返す。"""

    class Memory(Structure):
        """PROCESS_MEMORY_COUNTERSの必要なフィールド。"""

        _fields_ = [('cb', DWORD), ('faults', DWORD), ('peak', c_size_t), ('other', c_size_t * 7)]

    counters = Memory()
    size = ctypes.sizeof(counters)
    counters.cb = size
    kernel = ctypes.WinDLL('kernel32')
    kernel.GetCurrentProcess.restype = HANDLE
    query = ctypes.WinDLL('psapi').GetProcessMemoryInfo
    query.argtypes = [HANDLE, ctypes.POINTER(Memory), DWORD]
    if not query(kernel.GetCurrentProcess(), byref(counters), size):
        raise OSError('GetProcessMemoryInfo failed')
    return int(counters.peak)


def main() -> None:
    """登録された盤面で凍結版の通常起動と同じ探索設定を実行する。"""
    start_process = time.perf_counter_ns()
    frozen = Path(os.environ['TT4_FROZEN_ROOT']).resolve()
    sys.path.insert(0, str(frozen))
    bitboard = importlib.import_module('bitboard')
    reversi = importlib.import_module('reversi')
    search_trace = importlib.import_module('search_trace')
    timed_search = importlib.import_module('timed_search')

    imported = time.perf_counter_ns()
    request_path = Path(os.environ['RANGER_SPEED_REQUEST'])
    request = json.loads(request_path.read_bytes())
    rows = tuple(request['rows'])
    turn = request['turn']
    moves = bitboard.BitPosition.from_rows(rows).legal_moves(turn)
    selector = timed_search.TimedSelector(
        reversi.legal_moves_for,
        reversi.apply_move,
        timed_search.load_policy(research_depth='time'),
        limit_ns=timed_search.MAX_TIME_BUDGET_NS,
        tt_capacity=0,
        move_ordering='adap-d3-ekh-m1',
        board_backend='bitboard',
        bitboard_evaluator=search_trace.direct_evaluator(
            'rows', 'bitboard', None, manual='manual-mobility'
        ),
    )
    iterations: list[object] = []
    ready = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    selector.begin(ready)
    selector.select(rows, turn, moves, iterations=iterations)
    ended = time.perf_counter_ns()
    if selector.result is None:
        raise ValueError('frozen_result_missing')
    payload = {
        'entry_ns': start_process,
        'imported_ns': imported,
        'ready_ns': ready,
        'search': {
            'start_ns': ready,
            'end_ns': ended,
            'elapsed_ns': ended - ready,
            'cpu_ns': time.process_time_ns() - cpu_start,
            'result': asdict(selector.result),
            'iterations': [vars(item) for item in iterations],
        },
        'peak_working_set_bytes': _peak(),
        'pid': os.getpid(),
    }
    request_path.with_suffix('.result.json').write_text(
        json.dumps(payload, allow_nan=False, indent=2), encoding='utf-8'
    )


if __name__ == '__main__':
    main()
