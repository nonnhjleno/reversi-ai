"""Eval-3 Stage D 開発対局用の候補AIラッパー。

候補評価器・時間条件・TT 条件を固定して `reversi.main()` の対局プロトコルを
実行する。探索内部時間・完了深度・NPS・TT 統計は `EVAL3_STEP_LOG` の JSONL、
終了時 peak working set は `EVAL3_PEAK_PATH` の JSON に保存する。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reversi_player import ai_engine, reversi, timed_search
from tools import eval_3_common as common

_S5_OPTIONS = common.S5_EVAL_OPTIONS


def _build_policy(time_mode: str) -> tuple[timed_search.ResponsePolicy, int | None]:
    """時間条件から ResponsePolicy と limit_ns を返す。"""
    if time_mode == '6.5s':
        return common.time65_policy(), 6_500_000_000
    if time_mode == '9.0s':
        return common.time90_policy(), None
    raise ValueError(f'unknown_time_mode: {time_mode}')


def _write_peak(path: str | None) -> None:
    """現在プロセスの peak working set を JSON に保存する。"""
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                'peak_working_set_bytes': common.peak_working_set_bytes(),
                'pid': os.getpid(),
            }
        ),
        encoding='utf-8',
    )


def run_player(candidate_id: str, time_mode: str, tt_mode: str) -> None:
    """指定候補・時間・TT 条件でリバーシ対局プロトコルを実行する。

    固定資産は起動元の Stage ランナーが照合済みなので、子プロセスでは
    重複照合を省略して `name` 応答の起動期限に対する安全余裕を確保する。
    """
    bundle = common.ModelBundle(verify_assets=False)
    evaluator = bundle.evaluator(candidate_id)
    tt = common.tt_parameters(tt_mode)
    policy, limit_ns = _build_policy(time_mode)
    step_log = os.environ.get('EVAL3_STEP_LOG')
    peak_path = os.environ.get('EVAL3_PEAK_PATH')
    orig_search = timed_search.search_iterative

    def wrapped_search(
        rows: ai_engine.BoardRows,
        color: str,
        moves: ai_engine.LegalMoves,
        legal_moves_for: ai_engine.LegalMovesFor,
        apply_move: ai_engine.ApplyMove,
        **kwargs: Any,
    ) -> timed_search.TimedResult:
        kwargs['policy'] = policy
        kwargs['limit_ns'] = limit_ns
        kwargs['move_ordering'] = 'adap-d3-ekh-m1'
        kwargs['board_backend'] = 'bitboard'
        kwargs['bitboard_evaluator'] = evaluator.leaf
        kwargs['speed_options'] = _S5_OPTIONS
        kwargs['masked_bitboard_evaluator'] = evaluator.masked
        kwargs.update(tt.kwargs())
        stats = ai_engine.TTDiagnostics(capacity=tt.capacity) if tt.capacity else None
        if stats is not None:
            kwargs['tt_stats'] = stats
        started = time.perf_counter_ns()
        result = orig_search(
            rows,
            color,
            moves,
            legal_moves_for,
            apply_move,
            **kwargs,
        )
        elapsed_ns = time.perf_counter_ns() - started
        if step_log:
            entry: dict[str, Any] = {
                'candidate_id': candidate_id,
                'time_mode': time_mode,
                'tt_mode': tt_mode,
                'completed_depth': result.completed_depth,
                'nodes': result.nodes,
                'leaves': result.leaves,
                'elapsed_ns': elapsed_ns,
                'stop_reason': result.stop_reason,
                'tt_stats': asdict(stats) if stats is not None else None,
            }
            with Path(step_log).open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry, allow_nan=False) + '\n')
        return result

    try:
        with patch.object(timed_search, 'search_iterative', wrapped_search):
            reversi.main()
    finally:
        _write_peak(peak_path)
