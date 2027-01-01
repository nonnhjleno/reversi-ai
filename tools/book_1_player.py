"""Book-1対局用の候補AIラッパー。

`integration1_best` の評価器・TT・Ordering・時間条件を設定JSONから再現し、
Bookを「off」「order（探索順だけ優先）」「select（候補を即決）」のいずれかで
参照する。Bookの読込失敗・未登録・不正候補は通常探索へfallbackし、探索ログへ
理由を残す。標準出力はプロトコル応答だけを維持する。
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reversi_player import ai_engine, reversi, timed_search
from reversi_player.opening_book import BookHit, OpeningBook, load_book_safe
from tools import eval_3_common as common
from tools import integration_2_runtime as runtime
from tools.integration_1 import _tt_from_spec
from tools.integration_2_player import _build_policy, _write_peak


def _load_config(path: str | Path) -> dict[str, Any]:
    """Book-1対局設定JSONを読み、必須項目の型を確認する。"""
    raw = json.loads(Path(path).read_bytes())
    if not isinstance(raw, dict):
        raise ValueError('book1_player_config_invalid')
    for key in ('candidate', 'time_mode', 'ordering', 'tt'):
        if key not in raw:
            raise ValueError(f'book1_player_config_missing_{key}')
    return raw


def _read_book_config(
    config: dict[str, Any],
) -> tuple[str, Path | None, str | None]:
    """Book設定からモード・実ファイル経路・期待SHA-256を取り出す。"""
    raw = config.get('book')
    if not isinstance(raw, dict):
        return 'off', None, None
    mode = str(raw.get('mode', 'off'))
    if mode not in ('off', 'order', 'select'):
        raise ValueError(f'unknown_book_mode: {mode}')
    if mode == 'off':
        return mode, None, None
    raw_path = raw.get('path')
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError('book_path_required')
    expected = raw.get('sha256')
    if expected is not None and not isinstance(expected, str):
        raise ValueError('invalid_book_sha256')
    return mode, Path(raw_path), expected


def _select_result(
    move: ai_engine.Move,
    *,
    started_ns: int,
    policy: timed_search.ResponsePolicy,
) -> timed_search.TimedResult:
    """Book候補即決の結果を、既存TimedResult契約の合法手として返す。"""
    deadline = started_ns + policy.target_ns - policy.stop_margin_ns
    return timed_search.TimedResult(
        move,
        None,
        0,
        0,
        0,
        0,
        0,
        0,
        'book_select',
        deadline,
        None,
    )


def run_player(config_path: str | Path) -> None:
    """設定JSONに従い、Book参照付きでリバーシ対局プロトコルを実行する。"""
    config = _load_config(config_path)
    candidate = config['candidate']
    time_mode = str(config['time_mode'])
    ordering = str(config['ordering'])
    tt = _tt_from_spec(dict(config['tt']))
    endgame_raw = config.get('endgame')
    endgame = (
        runtime.EndgameConfig.from_dict(endgame_raw) if isinstance(endgame_raw, dict) else None
    )
    allocation = runtime.AllocationConfig.from_dict(
        config.get('allocation') if isinstance(config.get('allocation'), dict) else None
    )
    book_mode, book_path, expected_sha = _read_book_config(config)
    book: OpeningBook | None = None
    book_fallback: str | None = None
    if book_mode != 'off' and book_path is not None:
        loaded = load_book_safe(book_path, expected_sha256=expected_sha)
        book = loaded.book
        book_fallback = loaded.fallback_reason
    bundle = common.ModelBundle(verify_assets=False)
    evaluator, controller = runtime.build_candidate(bundle, candidate)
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
        del legal_moves_for, apply_move, kwargs
        stats = ai_engine.TTDiagnostics(capacity=tt.capacity) if tt.capacity else None
        started = time.perf_counter_ns()
        hit: BookHit | None = None
        if book_mode != 'off' and book is not None:
            hit = book.lookup(rows, color)
        preferred = tuple(item.move for item in hit.moves) if hit is not None else ()
        if book_mode == 'select' and hit is not None and hit.top is not None:
            elapsed_ns = time.perf_counter_ns() - started
            result = _select_result(
                hit.top.move,
                started_ns=started,
                policy=policy,
            )
            entry: dict[str, Any] = {
                'candidate_id': evaluator.candidate_id,
                'time_mode': time_mode,
                'ordering': ordering,
                'tt_name': tt.name,
                'completed_depth': 0,
                'nodes': 0,
                'leaves': 0,
                'elapsed_ns': elapsed_ns,
                'stop_reason': result.stop_reason,
                'tt_stats': None,
                'endgame_attempted': False,
                'endgame_completed': False,
                'endgame_nodes': 0,
                'endgame_reason': None,
                'endgame_margin': None,
                'endgame_elapsed_ns': 0,
                'book_mode': book_mode,
                'book_hit': True,
                'book_selected': True,
                'book_moves': [list(move) for move in preferred],
                'book_key': hit.key,
                'book_fallback_reason': None,
            }
            if step_log:
                with Path(step_log).open('a', encoding='utf-8') as stream:
                    stream.write(json.dumps(entry, allow_nan=False) + '\n')
            return result
        outcome = runtime.search_position(
            rows,
            color,
            moves,
            evaluator,
            controller=controller,
            policy=policy,
            limit_ns=limit_ns,
            tt=tt,
            tt_stats=stats,
            move_ordering=ordering,
            endgame=endgame,
            allocation=allocation,
            command_received_ns=started,
            clock=time.perf_counter_ns,
            search_fn=orig_search,
            root_preferred_moves=preferred if book_mode == 'order' else (),
        )
        result = outcome.result
        if step_log:
            reason = book_fallback
            if hit is None and book is not None and book_fallback is None:
                reason = 'not_in_book'
            entry = {
                'candidate_id': evaluator.candidate_id,
                'time_mode': time_mode,
                'ordering': ordering,
                'tt_name': tt.name,
                'completed_depth': result.completed_depth,
                'nodes': result.nodes,
                'leaves': result.leaves,
                'elapsed_ns': outcome.elapsed_ns,
                'stop_reason': result.stop_reason,
                'tt_stats': asdict(stats) if stats is not None else None,
                'endgame_attempted': outcome.endgame_attempted,
                'endgame_completed': outcome.endgame_completed,
                'endgame_nodes': outcome.endgame_nodes,
                'endgame_reason': outcome.endgame_reason,
                'endgame_margin': outcome.endgame_margin,
                'endgame_elapsed_ns': outcome.endgame_elapsed_ns,
                'book_mode': book_mode,
                'book_hit': hit is not None,
                'book_selected': False,
                'book_moves': [list(move) for move in preferred],
                'book_key': hit.key if hit is not None else None,
                'book_fallback_reason': reason,
            }
            with Path(step_log).open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(entry, allow_nan=False) + '\n')
        return result

    try:
        with patch.object(timed_search, 'search_iterative', wrapped_search):
            reversi.main()
    finally:
        _write_peak(peak_path)


def main(argv: list[str] | None = None) -> None:
    """コマンドラインから設定JSONを受け取り対局ラッパーを起動する。"""
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        raise SystemExit('usage: python -m tools.book_1_player CONFIG.json')
    run_player(arguments[0])


if __name__ == '__main__':
    main()
