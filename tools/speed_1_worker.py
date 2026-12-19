"""Speed-1の子プロセス。通常の探索・盤面・応答を呼び出して時刻を記録する。"""

from __future__ import annotations

import cProfile
import gc
import json
import os
import sys
import time
import tracemalloc
from dataclasses import asdict
from pathlib import Path
from typing import cast

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# エンジン依存のimportを標準ライブラリの読込と分ける。
_ENTRY = time.perf_counter_ns()
if __package__ or __name__ == '__main__':
    from reversi_player import ai_engine, bitboard, manual_evaluation, reversi, timed_search
_IMPORTED = time.perf_counter_ns()


def _policy(budget: str) -> timed_search.ResponsePolicy:
    """TT-3で登録した3条件の探索方針を再現する。"""
    if budget == 'fixed6.5':
        return timed_search.ResponsePolicy(research_depth=6, max_depth=6)
    if budget == 'time6.5':
        return timed_search.ResponsePolicy(research_depth='time')
    if budget == 'time9.0':
        return timed_search.ResponsePolicy(
            target_ns=9_500_000_000,
            new_depth_margin_ns=1_000_000_000,
            stop_margin_ns=510_000_000,
            research_depth='time',
        )
    raise ValueError(budget)


class _Search:
    """1回ずつ初期化される探索の入力と診断を保持する。"""

    def __init__(self, request: dict[str, object]) -> None:
        """登録条件から評価・時間・TT設定を決める。"""
        self.policy = _policy(str(request['budget']))
        self.evaluator = manual_evaluation.evaluator('manual-mobility')
        self.tt = cast(dict[str, int | str | bool], request['tt'])
        self.mode = str(request['mode'])
        self.received = 0
        self.data: dict[str, object] = {}

    def __call__(
        self, rows: ai_engine.BoardRows, turn: str, legal: ai_engine.LegalMoves
    ) -> ai_engine.Move | None:
        """既存探索を呼び、計測器の前後を除いた探索時刻と結果を取る。"""
        capacity = int(self.tt['tt_capacity'])
        tt = ai_engine.TTDiagnostics()
        ordering = timed_search.OrderingDiagnostics()
        hmo = timed_search.HashMoveDiagnostics()
        iterations: list[timed_search.Iteration] = []
        detailed = self.mode == 'tt_profile'
        profile = cProfile.Profile() if self.mode == 'profile' else None
        memory = self.mode == 'memory'
        if memory:
            tracemalloc.start()
        if self.mode == 'gc_off':
            gc.disable()
        gc_before = gc.get_stats()
        try:
            if profile is not None:
                profile.enable()
            cpu_start = time.process_time_ns()
            start = time.perf_counter_ns()
            result = timed_search.search_iterative(
                rows,
                turn,
                legal,
                reversi.legal_moves_for,
                reversi.apply_move,
                command_received_ns=self.received or start,
                policy=self.policy,
                move_ordering='adap-d3-ekh-m1',
                board_backend='bitboard',
                bitboard_evaluator=self.evaluator,
                tt_capacity=capacity,
                tt_stats=tt,
                iterations=iterations,
                ordering_stats=ordering if detailed else None,
                hash_move_stats=hmo if capacity else None,
                tt_key_mode=str(self.tt['tt_key_mode']),
                tt_replacement=str(self.tt['tt_replacement']),
                tt_ways=int(self.tt['tt_ways']),
                tt_min_probe_depth=int(self.tt['tt_min_probe_depth']),
                tt_min_store_depth=int(self.tt['tt_min_store_depth']),
                tt_value_reuse=bool(self.tt['tt_value_reuse']),
                tt_move_ordering=bool(self.tt['tt_move_ordering']),
                tt_iteration_reuse=bool(self.tt['tt_iteration_reuse']),
                tt_profile=detailed,
            )
            end = time.perf_counter_ns()
            cpu_ns = time.process_time_ns() - cpu_start
        finally:
            if profile is not None:
                profile.disable()
            if self.mode == 'gc_off':
                gc.enable()
        self.data.update(
            start_ns=start,
            end_ns=end,
            elapsed_ns=end - start,
            cpu_ns=cpu_ns,
            result=asdict(result),
            iterations=[asdict(step) for step in iterations],
            tt=asdict(tt),
            ordering=asdict(ordering),
            hash_move=asdict(hmo),
            gc_collections=[
                after['collections'] - before['collections']
                for before, after in zip(gc_before, gc.get_stats(), strict=True)
            ],
        )
        if profile is not None:
            profile.dump_stats(str(self.tt_profile_path))
        if memory:
            current, peak = tracemalloc.get_traced_memory()
            self.data.update(
                traced_current_bytes=current,
                traced_peak_bytes=peak,
                traced_sites=[
                    (str(row.traceback), row.size, row.count)
                    for row in tracemalloc.take_snapshot().statistics('lineno')
                ],
            )
            tracemalloc.stop()
        return result.move

    tt_profile_path: Path


class _Board(reversi.Board):
    """既存Boardの更新開始・終了だけを記録する。"""

    update_times: tuple[int, int] | None = None

    def _update(self, color: str, pos: reversi.Pos) -> None:
        """実盤面を更新して前後の時刻を保存する。"""
        start = time.perf_counter_ns()
        super()._update(color, pos)
        self.update_times = start, time.perf_counter_ns()


def _serve(board: _Board, search: _Search) -> list[dict[str, object]]:
    """通常のstdinとstdoutを使い、応答後に時刻をメモリへ蓄積する。"""
    commands: list[dict[str, object]] = []
    for line in sys.stdin:
        received = time.perf_counter_ns()
        search.received = received
        words = line.split()
        board.update_times = None
        if not reversi._dispatch(board, words):
            break
        end = time.perf_counter_ns()
        commands.append(
            dict(
                command=words,
                received_ns=received,
                dispatch_end_ns=end,
                update_times=board.update_times,
            )
        )
    return commands


def main() -> None:
    """登録された1試行を実行し、結果は応答後に別ファイルに保存する。"""
    import ctypes
    from ctypes import Structure, byref, c_size_t
    from ctypes.wintypes import DWORD, HANDLE

    class _Memory(Structure):
        """Windows PROCESS_MEMORY_COUNTERSの配置。"""

        _fields_ = [('cb', DWORD), ('faults', DWORD), ('peak', c_size_t), ('other', c_size_t * 7)]

    def _peak() -> int | None:
        """終了前までのプロセス全体のピーク作業セットを取得する。"""
        if sys.platform != 'win32':
            return None
        counters = _Memory()
        counters.cb = c_size = ctypes.sizeof(counters)
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = HANDLE
        query = ctypes.WinDLL('psapi').GetProcessMemoryInfo
        query.argtypes = [HANDLE, ctypes.POINTER(_Memory), DWORD]
        return (
            int(counters.peak)
            if query(kernel.GetCurrentProcess(), byref(counters), c_size)
            else None
        )

    request_path = Path(os.environ['RANGER_SPEED_REQUEST'])
    request = json.loads(request_path.read_text(encoding='utf-8'))
    rows = tuple(request['rows'])
    turn = request['turn']
    search = _Search(request)
    search.tt_profile_path = request_path.with_suffix('.pstats')
    board = _Board(selector=search)
    board.cell = [list(row) for row in rows]
    ready = time.perf_counter_ns()
    commands = []
    if search.mode == 'protocol':
        commands = _serve(board, search)
    else:
        search(rows, turn, bitboard.BitPosition.from_rows(rows).legal_moves(turn))
    payload = dict(
        entry_ns=_ENTRY,
        imported_ns=_IMPORTED,
        ready_ns=ready,
        commands=commands,
        search=search.data,
        peak_working_set_bytes=_peak(),
        pid=os.getpid(),
    )
    request_path.with_suffix('.result.json').write_text(
        json.dumps(payload, allow_nan=False, indent=2), encoding='utf-8'
    )


if __name__ == '__main__':
    main()
