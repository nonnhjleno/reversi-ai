"""Integration-1 対局用の設定可能な候補AIラッパー。

`tools.eval_3_player` と同じプロトコル・証跡形式を使い、候補評価器・TT条件・
移動順序を設定JSONから受け取る。探索内部時間・完了深度・NPS・TT統計は
`EVAL3_STEP_LOG` の JSONL、終了時 peak working set は `EVAL3_PEAK_PATH` に保存する。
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
from tools.integration_1 import _tt_from_spec

_S5_OPTIONS = common.S5_EVAL_OPTIONS


def _load_config(path: str | Path) -> dict[str, Any]:
    """対局設定JSONを読み、必須項目の型を確認する。"""
    raw = json.loads(Path(path).read_bytes())
    if not isinstance(raw, dict):
        raise ValueError('integration1_player_config_invalid')
    for key in ('candidate_id', 'time_mode', 'ordering', 'tt'):
        if key not in raw:
            raise ValueError(f'integration1_player_config_missing_{key}')
    return raw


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


def run_player(config_path: str | Path) -> None:
    """設定JSONに従いリバーシ対局プロトコルを実行する。"""
    config = _load_config(config_path)
    candidate_id = str(config['candidate_id'])
    time_mode = str(config['time_mode'])
    ordering = str(config['ordering'])
    tt = _tt_from_spec(dict(config['tt']))
    bundle = common.ModelBundle(verify_assets=False)
    evaluator = bundle.evaluator(candidate_id)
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
        kwargs['move_ordering'] = ordering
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
                'ordering': ordering,
                'tt_name': tt.name,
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
