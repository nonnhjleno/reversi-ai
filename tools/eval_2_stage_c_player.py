"""Eval-2 Stage C 開発用対局の候補AI起動ラッパー。"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reversi_player import ai_engine, manual_evaluation, reversi, timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.eval_1b_sparse import SparseModel as Eval1BModel
from reversi_player.eval_2_model import load_model

_S5_EVAL_OPTIONS = ('share_leaf_mask', 'skip_leaf_coordinates', 'known_coordinate')
_S5_W0_OPTIONS = (*_S5_EVAL_OPTIONS, 'unroll_w0_sum')

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EVAL2_LINES_PATH = (
    _REPO_ROOT
    / 'research_data/eval-2-stage-a2/checkpoints/stage-101066-lines_lin_reg_r20.model.json'
)
_L4_PATH = _REPO_ROOT.parent / 'eval-1b/research_data/eval-1b/fit-100000.json'


def _build_evaluator(
    candidate: str,
) -> tuple[
    tuple[str, ...],
    Callable[[BitPosition, str], float],
    Callable[[BitPosition, str, int], float] | None,
]:
    """指定候補の評価器と Speed-3 s5 オプションを返す。"""
    if candidate == 'w0_s5':
        return _S5_W0_OPTIONS, manual_evaluation._mobility_value, None
    if candidate == 'eval2_lines':
        model = load_model(_EVAL2_LINES_PATH)
        return _S5_EVAL_OPTIONS, model, model.unrolled
    if candidate == 'eval1b_l4':
        raw = json.loads(_L4_PATH.read_bytes())
        weights = tuple(tuple(row) for row in raw['models']['l4'])
        l4_model = Eval1BModel(weights)
        return _S5_EVAL_OPTIONS, l4_model, l4_model.unrolled
    raise ValueError(f'unknown_stage_c_candidate: {candidate}')


def _build_policy(time_mode: str) -> tuple[timed_search.ResponsePolicy, int | None]:
    """時間条件に応じた ResponsePolicy と limit_ns を返す。"""
    if time_mode == '6.5s':
        return (
            timed_search.ResponsePolicy(
                target_ns=7_000_000_000,
                new_depth_margin_ns=1_000_000_000,
                stop_margin_ns=500_000_000,
                max_depth=6,
                research_depth='time',
            ),
            6_500_000_000,
        )
    if time_mode == '9.0s':
        return (
            timed_search.ResponsePolicy(
                target_ns=9_500_000_000,
                new_depth_margin_ns=1_000_000_000,
                stop_margin_ns=500_000_000,
                max_depth=6,
                research_depth='time',
            ),
            None,
        )
    raise ValueError(f'unknown_stage_c_time_mode: {time_mode}')


def run_player(candidate: str, time_mode: str) -> None:
    """指定された評価器と時間条件で reversi.main() の対戦通信を実行する。"""
    speed_options, bitboard_eval, masked_eval = _build_evaluator(candidate)
    policy, limit_ns = _build_policy(time_mode)
    step_log = os.environ.get('EVAL2_STEP_LOG')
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
        kwargs['tt_capacity'] = 0
        kwargs['move_ordering'] = 'adap-d3-ekh-m1'
        kwargs['board_backend'] = 'bitboard'
        kwargs['bitboard_evaluator'] = bitboard_eval
        kwargs['speed_options'] = speed_options
        kwargs['masked_bitboard_evaluator'] = masked_eval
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
            entry = {
                'completed_depth': result.completed_depth,
                'nodes': result.nodes,
                'leaves': result.leaves,
                'elapsed_ns': elapsed_ns,
                'stop_reason': result.stop_reason,
            }
            with Path(step_log).open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry, allow_nan=False) + '\n')
        return result

    with patch.object(timed_search, 'search_iterative', wrapped_search):
        reversi.main()
