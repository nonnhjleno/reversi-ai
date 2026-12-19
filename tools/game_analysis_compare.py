"""解析済み局面・回帰ベンチマークで候補探索を実測し、敗因仮説と回帰を比較する。

候補探索は時間優先型反復深化で実行し、期限・探索条件・source hashを結果へ
記録する。有限時間の探索結果は条件付きの観測であり、敗着や改善の因果を
単独で確定しない。
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
import time
from typing import cast

from reversi_player import ai_engine, manual_evaluation, timed_search
from tools import game_analysis_analysis as analysis
from tools import game_analysis_store as store
from tools import search_quality as sq

DEFAULT_ORDERING = 'adap-d3-ekh-m1'
MAX_BUDGET_SECONDS = 6.5


def candidate_spec(
    label: str,
    *,
    move_ordering: str = DEFAULT_ORDERING,
    tt_capacity: int = 0,
    tt_move_ordering: bool = False,
    tt_value_reuse: bool = True,
    tt_iteration_reuse: bool = True,
) -> dict[str, object]:
    """比較する候補探索の固定条件を返す。"""
    return {
        'label': label,
        'move_ordering': move_ordering,
        'tt_capacity': tt_capacity,
        'tt_move_ordering': tt_move_ordering,
        'tt_value_reuse': tt_value_reuse,
        'tt_iteration_reuse': tt_iteration_reuse,
        'evaluation': 'manual-mobility',
        'board_backend': 'bitboard',
        'algorithm': 'time-priority iterative deepening',
    }


def _validate_budget(seconds: float) -> None:
    """時間予算が実測可能な正の値で上限以内かを検査する。"""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError('invalid_budget_seconds')
    if not 0.001 <= float(seconds) <= MAX_BUDGET_SECONDS:
        raise ValueError('unsupported_budget_seconds')


def run_candidate_position(
    position: Mapping[str, object],
    spec: Mapping[str, object],
    *,
    budget_seconds: float,
) -> dict[str, object]:
    """1局面で候補探索を1回実行し、着手・完了深度・経過時間を返す。"""
    _validate_budget(budget_seconds)
    position_id = position.get('position_id')
    board_value = position.get('board')
    turn_value = position.get('turn')
    if (
        not isinstance(board_value, list)
        or turn_value not in ('B', 'W')
        or not all(isinstance(row, str) for row in cast(list[object], board_value))
    ):
        return {
            'position_id': position_id,
            'status': 'invalid_position',
            'reason': 'invalid_position',
            'move': None,
            'elapsed_ns': 0,
        }
    board = tuple(cast(list[str], board_value))
    turn = turn_value
    try:
        ai_engine.validate_position(board, turn)
    except ValueError as error:
        return {
            'position_id': position_id,
            'status': 'invalid_position',
            'reason': str(error),
            'move': None,
            'elapsed_ns': 0,
        }
    move_ordering = cast(str, spec.get('move_ordering', DEFAULT_ORDERING))
    tt_capacity = cast(int, spec.get('tt_capacity', 0))
    tt_move_ordering = bool(spec.get('tt_move_ordering', False))
    tt_value_reuse = bool(spec.get('tt_value_reuse', True))
    tt_iteration_reuse = bool(spec.get('tt_iteration_reuse', True))
    root_moves = sq._legal(board, turn)
    if not root_moves:
        return {
            'position_id': position_id,
            'status': 'ok',
            'move': None,
            'value': None,
            'completed_depth': 0,
            'nodes': 0,
            'leaves': 0,
            'stop_reason': 'no_legal_move',
            'elapsed_ns': 0,
        }
    iterations: list[timed_search.Iteration] = []
    limit_ns = None if budget_seconds >= MAX_BUDGET_SECONDS else int(budget_seconds * 1e9)
    start = time.perf_counter_ns()
    try:
        answer = timed_search.search_iterative(
            board,
            turn,
            root_moves,
            sq._legal,
            sq._apply,
            command_received_ns=start,
            policy=timed_search.load_policy(research_depth='time'),
            limit_ns=limit_ns,
            ordered=True,
            tt_capacity=tt_capacity,
            iterations=iterations,
            move_ordering=move_ordering,
            board_backend='bitboard',
            bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
            tt_move_ordering=tt_move_ordering,
            tt_value_reuse=tt_value_reuse,
            tt_iteration_reuse=tt_iteration_reuse,
        )
    except (ValueError, RuntimeError) as error:
        return {
            'position_id': position_id,
            'status': 'protocol_error',
            'reason': str(error),
            'move': None,
            'elapsed_ns': time.perf_counter_ns() - start,
        }
    elapsed_ns = time.perf_counter_ns() - start
    move = answer.move
    move_value: list[int] | None = (
        [move[0], move[1]] if isinstance(move, tuple) and len(move) == 2 else None
    )
    return {
        'position_id': position_id,
        'status': 'ok',
        'move': move_value,
        'value': answer.value,
        'completed_depth': answer.completed_depth,
        'nodes': answer.nodes,
        'leaves': answer.leaves,
        'stop_reason': answer.stop_reason,
        'elapsed_ns': elapsed_ns,
    }


def _comparison_row(result: Mapping[str, object]) -> dict[str, object]:
    """classify_positionが読む比較結果の項目だけを抜き出す。"""
    return {
        'move': result.get('move'),
        'completed_depth': result.get('completed_depth'),
        'stop_reason': result.get('stop_reason'),
        'elapsed_ns': result.get('elapsed_ns'),
        'nodes': result.get('nodes'),
        'status': result.get('status'),
        'value': result.get('value'),
    }


def compare_rows(
    rows: Sequence[Mapping[str, object]],
    specs: Sequence[Mapping[str, object]],
    *,
    budget_seconds: float = 6.5,
) -> dict[str, object]:
    """各局面で候補探索を実行し、比較結果つきの敗因仮説を付ける。"""
    _validate_budget(budget_seconds)
    if not specs:
        raise ValueError('no_candidate_specs')
    for spec in specs:
        if not isinstance(spec.get('label'), str) or not str(spec.get('label')):
            raise ValueError('missing_candidate_label')
    enriched: list[dict[str, object]] = []
    for raw_row in rows:
        row = dict(raw_row)
        comparisons: dict[str, dict[str, object]] = {}
        for spec in specs:
            label = cast(str, spec['label'])
            result = run_candidate_position(row, spec, budget_seconds=budget_seconds)
            comparisons[label] = _comparison_row(result)
        features_value = row.get('features')
        features = (
            cast(dict[str, object], features_value) if isinstance(features_value, dict) else {}
        )
        turn = row.get('turn')
        played = row.get('played_move')
        hypotheses = analysis.classify_position(
            {
                'position_id': row.get('position_id'),
                'reference': row.get('reference'),
                'exact': row.get('exact'),
                'played_move': played,
                'special_move_events': analysis._special_move_events(
                    features, turn if turn in ('B', 'W') else 'B'
                ),
            },
            comparisons,
        )
        row['comparisons'] = comparisons
        row['hypotheses'] = hypotheses
        enriched.append(row)
    return {
        'format_version': 1,
        'kind': 'game-analysis-candidate-comparisons',
        'dataset_role': 'development',
        'formal_independent_evaluation': False,
        'created_at': analysis.now_utc(),
        'budget': {
            'kind': 'time',
            'budget_seconds': budget_seconds,
            'limit_ns': int(budget_seconds * 1e9),
        },
        'candidate_specs': [dict(spec) for spec in specs],
        'source_sha256': analysis.source_sha256(),
        'count': len(enriched),
        'rows': enriched,
        'notes': [
            '候補探索は時間予算付きの観測であり、単独で敗着を確定しない。',
            '比較結果は有限時間探索の完了深度と着手に依存する。',
        ],
    }


def verify_regression(
    benchmark: Mapping[str, object],
    spec: Mapping[str, object],
    *,
    budget_seconds: float = 6.5,
) -> dict[str, object]:
    """回帰ベンチマーク全局面で候補を実行し、改善・退行・時間安全を集計する。"""
    _validate_budget(budget_seconds)
    label = spec.get('label')
    if not isinstance(label, str) or not label:
        raise ValueError('missing_candidate_label')
    entries_value = benchmark.get('entries')
    entries = cast(list[object], entries_value) if isinstance(entries_value, list) else []
    results: list[dict[str, object]] = []
    for raw_entry in entries:
        if not isinstance(raw_entry, dict):
            continue
        entry = cast(dict[str, object], raw_entry)
        results.append(run_candidate_position(entry, spec, budget_seconds=budget_seconds))
    limit_ns = int(budget_seconds * 1e9)
    verified = analysis.verify_benchmark(
        benchmark,
        results,
        candidate_name=label,
        budget={
            'kind': 'time',
            'budget_seconds': budget_seconds,
            'limit_ns': limit_ns,
            'response_target_ns': limit_ns,
        },
        source_hashes=analysis.source_sha256(),
    )
    verified['candidate_spec'] = dict(spec)
    return verified


def render_verification_markdown(result: Mapping[str, object]) -> str:
    """回帰検証結果を人間向けMarkdownへ描画する。"""
    time_safety = result.get('time_safety')
    safety = cast(dict[str, object], time_safety) if isinstance(time_safety, dict) else {}
    lines = [
        '# Game Analysis 1 回帰ベンチマーク検証',
        '',
        f'- 作成日時(UTC): {result.get("created_at")}',
        f'- 候補: {result.get("candidate")}',
        f'- 予算: {json.dumps(result.get("budget"), ensure_ascii=False)}',
        f'- ベンチマーク局面数: {result.get("benchmark_count")}',
        f'- 評価可能局面数: {result.get("evaluated_count")}',
        f'- 改善: {result.get("regret_improved")}',
        f'- 退行: {result.get("regressed")}',
        f'- 未確定: {len(cast(list[object], result.get("undetermined", [])))}',
        f'- 時間違反: {len(cast(list[object], safety.get("violations", [])))}',
        f'- プロトコル失敗: {len(cast(list[object], safety.get("protocol_failures", [])))}',
        f'- 参照一致率: {json.dumps(result.get("reference_match_rate"), ensure_ascii=False)}',
        '',
        '開発用回帰ベンチマークの結果であり、正式独立評価ではない。',
        '',
    ]
    return '\n'.join(lines)


def _load_rows(path: Path) -> list[dict[str, object]]:
    """解析結果または抽出結果のJSONから局面行を読む。"""
    raw: object = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(raw, dict):
        document = cast(dict[str, object], raw)
        for key in ('rows', 'candidates', 'positions'):
            value = document.get(key)
            if isinstance(value, list):
                return [
                    cast(dict[str, object], item)
                    for item in cast(list[object], value)
                    if isinstance(item, dict)
                ]
    if isinstance(raw, list):
        return [
            cast(dict[str, object], item)
            for item in cast(list[object], raw)
            if isinstance(item, dict)
        ]
    raise ValueError('position_rows_missing')


def _parser() -> argparse.ArgumentParser:
    """サブコマンド付きの引数解析器を返す。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    compare = commands.add_parser('compare', help='解析局面で候補探索を比較する')
    compare.add_argument('input_path', type=Path)
    compare.add_argument('--ordering', action='append', default=[])
    compare.add_argument('--budget-seconds', type=float, default=MAX_BUDGET_SECONDS)
    compare.add_argument('--output-dir', type=Path, required=True)

    verify = commands.add_parser('verify', help='回帰ベンチマークで候補を検証する')
    verify.add_argument('benchmark_path', type=Path)
    verify.add_argument('--ordering', default=DEFAULT_ORDERING)
    verify.add_argument('--label', default=None)
    verify.add_argument('--budget-seconds', type=float, default=MAX_BUDGET_SECONDS)
    verify.add_argument('--output-dir', type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI引数を実行し、要約をJSONで標準出力へ出す。"""
    args = _parser().parse_args(argv)
    if args.command == 'compare':
        orderings = args.ordering or [DEFAULT_ORDERING]
        specs = [candidate_spec(name, move_ordering=name) for name in orderings]
        rows = _load_rows(args.input_path)
        result = compare_rows(rows, specs, budget_seconds=args.budget_seconds)
        store.write_json(args.output_dir / 'candidate_comparisons.json', result)
        print(
            json.dumps(
                {
                    'count': result.get('count'),
                    'candidate_specs': [spec['label'] for spec in specs],
                    'output': (args.output_dir / 'candidate_comparisons.json').as_posix(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    spec = candidate_spec(args.label or args.ordering, move_ordering=args.ordering)
    benchmark = store.read_json_object(args.benchmark_path)
    result = verify_regression(benchmark, spec, budget_seconds=args.budget_seconds)
    store.write_json(args.output_dir / 'regression_verify.json', result)
    (args.output_dir / 'regression_verify.md').write_text(
        render_verification_markdown(result), encoding='utf-8'
    )
    print(
        json.dumps(
            {
                'candidate': result.get('candidate'),
                'benchmark_count': result.get('benchmark_count'),
                'evaluated_count': result.get('evaluated_count'),
                'regret_improved': result.get('regret_improved'),
                'regressed': result.get('regressed'),
                'output': (args.output_dir / 'regression_verify.json').as_posix(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
