"""Ordering-2の固定深度・同一時間・終盤比較と分析を実行する。"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import statistics
import time
from typing import Any

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search
from tools import search_quality
from tools.development_pairs import _lease
from tools.experiment_environment import Environment, PowerPolicy, _event_id, _sample, stop_reason
from tools.phase7_longrun_os import replace_json

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / 'configs/ordering_2/20261216-01.json'


def fingerprint(path: Path) -> str:
    """改行差を除いたsource・設定のSHA-256を計算する。"""
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    """JSONオブジェクトを読み込む。"""
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError('expected_json_object')
    return value


def p90(values: list[float]) -> float | None:
    """最近傍順位による90パーセンタイルを返す。"""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[(9 * len(ordered) + 9) // 10 - 1]


def search_one(
    record: dict[str, Any],
    mode: str,
    *,
    timed: bool,
    reuse_children: bool = True,
    collect_diagnostics: bool = True,
) -> dict[str, Any]:
    """1局面を採用済みW0・Bitboard・TT無効で探索し、診断指標を返す。"""
    board, color = search_quality._position_from_record(record)
    legal = bitboard.BitPosition.from_rows(board).legal_moves(color)
    iterations: list[timed_search.Iteration] = []
    actions: list[timed_search.RootActionIteration] = []
    ordering = timed_search.OrderingDiagnostics() if collect_diagnostics else None
    started = time.perf_counter_ns()
    policy = (
        timed_search.load_policy(research_depth='time')
        if timed
        else timed_search.ResponsePolicy(
            target_ns=9_900_000_000,
            new_depth_margin_ns=1_000_000_000,
            stop_margin_ns=500_000_000,
            max_depth=6,
            research_depth=6,
        )
    )
    result = timed_search.search_iterative(
        board,
        color,
        legal,
        search_quality._legal,
        referee.apply_move,
        command_received_ns=started,
        policy=policy,
        board_backend='bitboard',
        bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
        move_ordering=mode,
        iterations=iterations,
        ordering_stats=ordering,
        root_action_trace=actions,
        reuse_ordering_children=reuse_children,
    )
    elapsed_ns = time.perf_counter_ns() - started
    return {
        'id': record['id'],
        'mode': mode,
        'timed': timed,
        'reuse_children': reuse_children,
        'elapsed_ns': elapsed_ns,
        'result': asdict(result),
        'iterations': [asdict(item) for item in iterations],
        'root_actions': [asdict(item) for item in actions],
        'ordering': asdict(ordering) if ordering is not None else None,
    }


def _stage_identity(config: Path, reg: Path, extra_paths: tuple[Path, ...] = ()) -> dict[str, Any]:
    """段階実行時の設定・母集団・ソースハッシュを記録する。"""
    source_files = [
        Path(__file__),
        ROOT / 'reversi_player/timed_search.py',
        ROOT / 'reversi_player/bitboard.py',
        ROOT / 'reversi_player/manual_evaluation.py',
        ROOT / 'reversi_player/response_config.json',
        ROOT / 'tools/search_quality.py',
        *extra_paths,
    ]
    return {
        'config': fingerprint(config),
        'population': fingerprint(reg),
        'sources': {str(x.relative_to(ROOT)): fingerprint(x) for x in source_files},
    }


def _run_positions(
    config: Path,
    output: Path,
    stage: str,
    positions: list[dict[str, Any]],
    modes: tuple[str, ...],
    *,
    timed: bool,
    reg_path: Path,
    reuse_children: bool = True,
) -> dict[tuple[str, str], dict[str, Any]]:
    """環境監視付きで各局面×方式を直列・ローテーション順で取得し、保存済み証拠を再利用する。"""
    output.mkdir(parents=True, exist_ok=True)
    with _lease(output / 'run.lock'):
        registered = output / 'registration.json'
        identity = {
            **_stage_identity(config, reg_path),
            'stage': stage,
            'modes': list(modes),
            'timed': timed,
            'reuse_children': reuse_children,
        }
        if registered.exists() and read_json(registered) != identity:
            raise ValueError('registration_changed')
        if not registered.exists():
            replace_json(registered, identity)
        environment = Environment(output, PowerPolicy(battery_stop_percent=20), stage=stage)
        with environment.hold():
            for idx, record in enumerate(positions):
                rotated = modes[idx % len(modes) :] + modes[: idx % len(modes)]
                for mode in rotated:
                    target = output / f'{record["id"]}-{mode}.json'
                    if target.exists():
                        receipt = read_json(target)
                        if receipt.get('sha256') != search_quality._row_digest(receipt['row']):
                            raise ValueError('saved_result_damaged:' + str(target))
                        continue
                    if (output / 'pause.request').exists():
                        print('paused', flush=True)
                        raise SystemExit(0)
                    before = _sample()
                    if stop_reason(before['power'], environment.policy) or before['event_error']:
                        print('environment unavailable', flush=True)
                        raise SystemExit(2)
                    row = search_one(
                        record,
                        mode,
                        timed=timed,
                        reuse_children=reuse_children,
                    )
                    after = _sample()
                    if (
                        stop_reason(after['power'], environment.policy)
                        or after['event_error']
                        or _event_id(before) != _event_id(after)
                        or before['power']['source'] != after['power']['source']
                    ):
                        interrupted = output / 'interrupted'
                        interrupted.mkdir(exist_ok=True)
                        replace_json(
                            interrupted / f'{target.stem}-{time.time_ns()}.json',
                            {'row': row, 'before': before, 'after': after},
                        )
                        print('environment changed; paused', flush=True)
                        raise SystemExit(2)
                    ratio = max(before['cpu_median_ns'], after['cpu_median_ns']) / min(
                        before['cpu_median_ns'], after['cpu_median_ns']
                    )
                    row['environment'] = {'before': before, 'after': after, 'cpu_ratio': ratio}
                    replace_json(target, {'row': row, 'sha256': search_quality._row_digest(row)})
                    print(stage, record['id'], mode, flush=True)
    loaded: dict[tuple[str, str], dict[str, Any]] = {}
    for record in positions:
        for mode in modes:
            path = output / f'{record["id"]}-{mode}.json'
            receipt = read_json(path)
            if receipt.get('sha256') != search_quality._row_digest(receipt['row']):
                raise ValueError('saved_result_damaged:' + str(path))
            loaded[(str(record['id']), mode)] = receipt['row']
    return loaded


def _load_reference_map(reference_dir: Path) -> dict[str, dict[str, Any]]:
    """開発72局面の保存済みD8・完全読み参照を読み込む。"""
    refs: dict[str, dict[str, Any]] = {}
    for path in sorted(reference_dir.glob('*.json')):
        data = read_json(path)
        row = data['row']
        if data.get('sha256') != search_quality._row_digest(row):
            raise ValueError('reference_digest_mismatch:' + str(path))
        refs[str(row['position_id'])] = row
    return refs


def _position_reference(
    refrow: dict[str, Any],
) -> tuple[dict[str, float], str, dict[int, dict[str, float]], bool]:
    """1局面の評価尺度（w0_d8 / disc_margin / unavailable）と参照値を取り出す。"""
    refs = refrow['fixed_root_values']
    depths = {depth: search_quality._depth_values(refs, depth) for depth in search_quality.DEPTHS}
    exact = refrow['exact_status'] == 'oracle_agrees' and isinstance(refrow['exact'], dict)
    if exact:
        reference = {k: float(v) for k, v in refrow['exact']['move_values'].items()}
        return reference, 'disc_margin', depths, True
    if refrow['stratum'] == 'early_mid' and len(depths[8]) == len(refs):
        return depths[8], 'w0_d8', depths, False
    return {}, 'unavailable', depths, False


def analyze_fixed(
    rows_by_key: dict[tuple[str, str], dict[str, Any]],
    modes: tuple[str, ...],
    positions: list[dict[str, Any]],
    reference_dir: Path,
    *,
    board_info_candidates: tuple[str, ...] = (),
    max_select: int = 2,
) -> dict[str, Any]:
    """固定深度D1〜D6結果を集計し、正確性・時間比・ノード比・費用・Regret・選定候補を返す。"""
    refs = _load_reference_map(reference_dir)
    ids = [str(p['id']) for p in positions]
    diagnostics: dict[str, Any] = {}
    for mode in modes:
        elapsed_ratios: list[float] = []
        node_ratios: list[float] = []
        leaf_ratios: list[float] = []
        beta_rates: list[float] = []
        first_cutoff_rates: list[float] = []
        ordering_ms_list: list[float] = []
        ordering_share_list: list[float] = []
        root_ord_ms_list: list[float] = []
        internal_ord_ms_list: list[float] = []
        reused_children_list: list[int] = []
        reused_masks_list: list[int] = []
        board_evals_list: list[int] = []
        eager_attempts_list: list[int] = []
        eager_cutoffs_list: list[int] = []
        d8_regrets: list[float] = []
        d8_matches: list[bool] = []
        worse_over_1_0: int = 0
        worse_over_1_05: int = 0
        max_elapsed_ratio: float | None = None
        mismatches = 0
        incomplete_d6 = 0
        for ident in ids:
            base = rows_by_key[(ident, 'static')]
            other = rows_by_key[(ident, mode)]
            base_steps = {x['depth']: x for x in base['iterations'] if x['completed']}
            other_steps = {x['depth']: x for x in other['iterations'] if x['completed']}
            for depth in base_steps.keys() & other_steps.keys():
                if (base_steps[depth]['move'], base_steps[depth]['value']) != (
                    other_steps[depth]['move'],
                    other_steps[depth]['value'],
                ):
                    mismatches += 1
            if (
                other['result']['completed_depth'] < 6
                and other['result']['stop_reason'] != 'no_legal_move'
            ):
                incomplete_d6 += 1
            if base['result']['completed_depth'] == other['result']['completed_depth'] == 6:
                er = other['elapsed_ns'] / base['elapsed_ns']
                nr = other['result']['nodes'] / base['result']['nodes']
                elapsed_ratios.append(er)
                node_ratios.append(nr)
                if base['result']['leaves']:
                    leaf_ratios.append(other['result']['leaves'] / base['result']['leaves'])
                if er > 1.0:
                    worse_over_1_0 += 1
                if er > 1.05:
                    worse_over_1_05 += 1
                max_elapsed_ratio = er if max_elapsed_ratio is None else max(max_elapsed_ratio, er)
                res = other['result']
                ord_diag = other['ordering'] or {}
                internal_nodes = max(1, res['nodes'] - res['leaves'] - res['passes'])
                beta_rates.append(res['cutoffs'] / internal_nodes)
                if res['cutoffs'] > 0:
                    first_cutoff_rates.append(ord_diag.get('first_cutoffs', 0) / res['cutoffs'])
                ord_ns = ord_diag.get('ordering_ns', 0)
                ordering_ms_list.append(ord_ns / 1e6)
                ordering_share_list.append(ord_ns / other['elapsed_ns'])
                root_ord_ms_list.append(ord_diag.get('root_ordering_ns', 0) / 1e6)
                internal_ord_ms_list.append(ord_diag.get('internal_ordering_ns', 0) / 1e6)
                reused_children_list.append(ord_diag.get('children_reused', 0))
                reused_masks_list.append(ord_diag.get('legal_masks_reused', 0))
                board_evals_list.append(ord_diag.get('board_evals', 0))
                eager_attempts_list.append(ord_diag.get('eager_attempts', 0))
                eager_cutoffs_list.append(ord_diag.get('eager_cutoffs', 0))
            if ident in refs:
                reference, scale, _, _ = _position_reference(refs[ident])
                if scale == 'w0_d8' and other['result']['move'] is not None:
                    move = tuple(other['result']['move'])
                    sc = search_quality.metrics((move[0], move[1]), {}, reference)
                    regret_val = sc['regret']
                    if isinstance(regret_val, (int, float)):
                        d8_regrets.append(float(regret_val))
                        d8_matches.append(bool(sc['best_move_accuracy']))
        diagnostics[mode] = {
            'comparable_d6': len(elapsed_ratios),
            'incomplete_d6': incomplete_d6,
            'mismatches_vs_static': mismatches,
            'elapsed_ratio_median': statistics.median(elapsed_ratios) if elapsed_ratios else None,
            'elapsed_ratio_mean': statistics.mean(elapsed_ratios) if elapsed_ratios else None,
            'elapsed_ratio_p90': p90(elapsed_ratios),
            'elapsed_ratio_max': max_elapsed_ratio,
            'worse_than_static_count': worse_over_1_0,
            'worse_over_1_05_count': worse_over_1_05,
            'node_ratio_median': statistics.median(node_ratios) if node_ratios else None,
            'node_ratio_mean': statistics.mean(node_ratios) if node_ratios else None,
            'leaf_ratio_median': statistics.median(leaf_ratios) if leaf_ratios else None,
            'beta_cutoff_rate_median': statistics.median(beta_rates) if beta_rates else None,
            'first_cutoff_rate_median': (
                statistics.median(first_cutoff_rates) if first_cutoff_rates else None
            ),
            'ordering_ms_median': statistics.median(ordering_ms_list) if ordering_ms_list else None,
            'ordering_share_median': (
                statistics.median(ordering_share_list) if ordering_share_list else None
            ),
            'root_ordering_ms_median': (
                statistics.median(root_ord_ms_list) if root_ord_ms_list else None
            ),
            'internal_ordering_ms_median': (
                statistics.median(internal_ord_ms_list) if internal_ord_ms_list else None
            ),
            'children_reused_total': sum(reused_children_list),
            'legal_masks_reused_total': sum(reused_masks_list),
            'board_evals_total': sum(board_evals_list),
            'eager_attempts_total': sum(eager_attempts_list),
            'eager_cutoffs_total': sum(eager_cutoffs_list),
            'd8_scored': len(d8_regrets),
            'd8_accuracy': statistics.mean(d8_matches) if d8_matches else None,
            'd8_regret_mean': statistics.mean(d8_regrets) if d8_regrets else None,
        }
    eligible: list[tuple[float, int, str]] = []
    for idx, mode in enumerate(board_info_candidates):
        d = diagnostics.get(mode)
        if not d:
            continue
        med_t = d['elapsed_ratio_median']
        if d['mismatches_vs_static'] == 0 and med_t is not None and med_t <= 0.95:
            eligible.append((float(med_t), idx, mode))
    eligible.sort()
    return {
        'positions': len(ids),
        'diagnostics': diagnostics,
        'eligible': [x[2] for x in eligible],
        'selected': [x[2] for x in eligible[:max_select]],
    }


def analyze_timed(
    rows_by_key: dict[tuple[str, str], dict[str, Any]],
    modes: tuple[str, ...],
    positions: list[dict[str, Any]],
    reference_dir: Path,
) -> dict[str, Any]:
    """6.5秒の同一時間比較を集計する（Ordering-1互換＋追加診断）。"""
    refs = _load_reference_map(reference_dir)
    empties = {str(p['id']): int(p['empties']) for p in positions}
    ids = [str(p['id']) for p in positions]
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    details: list[dict[str, Any]] = []
    for ident in ids:
        refrow = refs[ident]
        reference, scale, depths, exact = _position_reference(refrow)
        classification = search_quality._classification(reference, depths, exact=exact)
        best = set(classification['best_moves'])
        for mode in modes:
            row = rows_by_key[(ident, mode)]
            res = row['result']
            move = res['move']
            parsed_move = (int(move[0]), int(move[1])) if move is not None else None
            score = search_quality.metrics(parsed_move, {}, reference)
            trace = {**res, 'iterations': row['iterations'], 'root_actions': row['root_actions']}
            discovery = search_quality._discovery(trace, best)
            elapsed = row['elapsed_ns']
            root_at_depth = [a for a in row['root_actions'] if a['depth'] == res['completed_depth']]
            first_best_rank = next(
                (
                    i + 1
                    for i, a in enumerate(root_at_depth)
                    if search_quality._coord(a['move']) in best
                ),
                None,
            )
            oracle_agrees: bool | None = None
            if exact and res['stop_reason'] == 'terminal_depth_completed':
                margin = int(refrow['exact']['margin'])
                terminal_value = float(
                    1000 + margin if margin > 0 else -1000 + margin if margin < 0 else 0
                )
                oracle_agrees = (
                    res['value'] == terminal_value and score['best_move_accuracy'] is True
                )
            item = {
                'id': ident,
                'mode': mode,
                'scale': scale,
                'empties': empties[ident],
                'terminal_oracle_agrees': oracle_agrees,
                'labels': classification['labels'],
                'completed_depth': res['completed_depth'],
                'nodes': res['nodes'],
                'leaves': res['leaves'],
                'elapsed_ns': elapsed,
                'nps': res['nodes'] * 1e9 / elapsed if elapsed else None,
                'cutoffs': res['cutoffs'],
                'ordering': row['ordering'],
                'stop_reason': res['stop_reason'],
                'score': score,
                'discovery': discovery,
                'cpu_ratio': row['environment']['cpu_ratio'],
                'first_reference_best_rank': first_best_rank,
            }
            details.append(item)
            for label in ['all', *classification['labels']]:
                groups[(mode, scale, label)].append(item)
    summaries: dict[str, Any] = {}
    for (mode, scale, label), group_rows in sorted(groups.items()):
        regrets = [
            float(x['score']['regret']) for x in group_rows if x['score']['regret'] is not None
        ]
        accuracy = [
            x['score']['best_move_accuracy']
            for x in group_rows
            if x['score']['best_move_accuracy'] is not None
        ]
        discovery_times = [
            x['discovery']['first_completed_best_ns'] / 1e9
            for x in group_rows
            if x['discovery']['first_completed_best_ns'] is not None
        ]
        ord_shares = [
            (x['ordering']['ordering_ns'] / x['elapsed_ns'])
            for x in group_rows
            if x['ordering'] and x['elapsed_ns']
        ]
        ranks = [
            x['first_reference_best_rank']
            for x in group_rows
            if x['first_reference_best_rank'] is not None
        ]
        summaries[f'{mode}:{scale}:{label}'] = {
            'n': len(group_rows),
            'scored': len(regrets),
            'accuracy': statistics.mean(accuracy) if accuracy else None,
            'regret_mean': statistics.mean(regrets) if regrets else None,
            'regret_p90': p90(regrets),
            'regret_max': max(regrets) if regrets else None,
            'depth_mean': statistics.mean(x['completed_depth'] for x in group_rows),
            'nps_median': statistics.median(x['nps'] for x in group_rows if x['nps'] is not None),
            'ordering_share_median': statistics.median(ord_shares) if ord_shares else None,
            'discovery_seconds_median': (
                statistics.median(discovery_times) if discovery_times else None
            ),
            'discovery_count': len(discovery_times),
            'first_reference_best_rank_median': statistics.median(ranks) if ranks else None,
            'cpu_ratio_over_1_20': sum(x['cpu_ratio'] > 1.20 for x in group_rows),
            'over_6_5_seconds': sum(x['elapsed_ns'] > 6_500_000_000 for x in group_rows),
            'over_7_seconds': sum(x['elapsed_ns'] > 7_000_000_000 for x in group_rows),
            'terminal_proved': sum(
                x['stop_reason'] == 'terminal_depth_completed' for x in group_rows
            ),
            'terminal_oracle_agrees': sum(x['terminal_oracle_agrees'] is True for x in group_rows),
            'terminal_oracle_mismatches': sum(
                x['terminal_oracle_agrees'] is False for x in group_rows
            ),
        }
    paired: dict[str, Any] = {}
    for mode in modes:
        if mode == 'static':
            continue
        deltas = [
            rows_by_key[(i, mode)]['result']['completed_depth']
            - rows_by_key[(i, 'static')]['result']['completed_depth']
            for i in ids
        ]
        paired[mode] = {
            'mean_depth_delta': statistics.mean(deltas),
            'deeper': sum(x > 0 for x in deltas),
            'same': sum(x == 0 for x in deltas),
            'shallower': sum(x < 0 for x in deltas),
        }
    return {
        'positions': len(ids),
        'modes': list(modes),
        'paired_depth': paired,
        'summaries': summaries,
        'details': details,
    }


def analyze_endgame(
    rows_by_key: dict[tuple[str, str], dict[str, Any]],
    modes: tuple[str, ...],
    positions: list[dict[str, Any]],
) -> dict[str, Any]:
    """追加終盤6局面の完全読み成功率・時間・ノード・確定石差・Ordering費用を集計する。"""
    solved_consistency = True
    by_empties: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    per_position: list[dict[str, Any]] = []
    for pos in positions:
        ident = str(pos['id'])
        empties = int(pos['empties'])
        solved_vals: set[tuple[float | None, tuple[int, int] | None]] = set()
        for mode in modes:
            row = rows_by_key[(ident, mode)]
            res = row['result']
            solved = res['stop_reason'] == 'terminal_depth_completed'
            ord_diag = row['ordering'] or {}
            entry = {
                'id': ident,
                'empties': empties,
                'mode': mode,
                'solved': solved,
                'stop_reason': res['stop_reason'],
                'value': res['value'],
                'move': res['move'],
                'elapsed_s': row['elapsed_ns'] / 1e9,
                'nodes': res['nodes'],
                'ordering_ms': ord_diag.get('ordering_ns', 0) / 1e6,
            }
            by_empties[(empties, mode)].append(entry)
            per_position.append(entry)
            if solved:
                move = tuple(res['move']) if res['move'] is not None else None
                solved_vals.add((res['value'], (int(move[0]), int(move[1])) if move else None))
        if len(solved_vals) > 1:
            solved_consistency = False
    summary: dict[str, Any] = {}
    for (empties, mode), items in sorted(by_empties.items()):
        solved_items = [x for x in items if x['solved']]
        summary[f'{empties}:{mode}'] = {
            'n': len(items),
            'solved': len(solved_items),
            'solved_seconds_mean': (
                statistics.mean(x['elapsed_s'] for x in solved_items) if solved_items else None
            ),
            'solved_nodes_mean': (
                statistics.mean(x['nodes'] for x in solved_items) if solved_items else None
            ),
            'ordering_ms_mean': statistics.mean(x['ordering_ms'] for x in items),
            'total_seconds_mean': statistics.mean(x['elapsed_s'] for x in items),
            'solved_values': [x['value'] for x in solved_items],
        }
    return {
        'independent_oracle': False,
        'solved_values_consistent_across_modes': solved_consistency,
        'summary': summary,
        'details': per_position,
    }


def main() -> None:
    """Ordering-2の各実験ステージを実行・集計する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'stage', choices=('screen1', 'screen2', 'time', 'endgame', 'reuse-probe', 'diag-overhead')
    )
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--modes', nargs='+', default=None)
    args = parser.parse_args()
    settings = read_json(args.config)
    reg_path = ROOT / settings['population']
    ref_dir = ROOT / settings['reference_development_dir']

    if args.stage == 'screen1':
        positions = search_quality._load_population(reg_path, 'development')
        modes = tuple(args.modes or settings['standalone_modes'])
        rows = _run_positions(
            args.config,
            args.output / 'screen1',
            'screen1',
            positions,
            modes,
            timed=False,
            reg_path=reg_path,
        )
        analysis = analyze_fixed(
            rows,
            modes,
            positions,
            ref_dir,
            board_info_candidates=tuple(settings['board_info_modes']),
            max_select=2,
        )
        replace_json(args.output / 'screen1_analysis.json', analysis)
        print(
            json.dumps(
                {'selected': analysis['selected'], 'eligible': analysis['eligible']},
                ensure_ascii=False,
            )
        )
        return

    if args.stage == 'screen2':
        if not args.modes:
            raise ValueError('screen2_requires_modes')
        positions = search_quality._load_population(reg_path, 'development')
        modes = tuple(args.modes)
        rows = _run_positions(
            args.config,
            args.output / 'screen2',
            'screen2',
            positions,
            modes,
            timed=False,
            reg_path=reg_path,
        )
        analysis = analyze_fixed(
            rows,
            modes,
            positions,
            ref_dir,
            board_info_candidates=tuple(
                m for m in modes if m not in ('static', 'killer', 'history', 'killer-history')
            ),
            max_select=2,
        )
        replace_json(args.output / 'screen2_analysis.json', analysis)
        print(
            json.dumps(
                {'selected': analysis['selected'], 'eligible': analysis['eligible']},
                ensure_ascii=False,
            )
        )
        return

    if args.stage == 'time':
        if not args.modes:
            raise ValueError('time_requires_modes')
        positions = search_quality._load_population(reg_path, 'development')
        modes = tuple(args.modes)
        if len(modes) * len(positions) > int(settings['max_timed_searches']):
            raise ValueError('exceeds_max_timed_searches')
        rows = _run_positions(
            args.config,
            args.output / 'time',
            'time',
            positions,
            modes,
            timed=True,
            reg_path=reg_path,
        )
        analysis = analyze_timed(rows, modes, positions, ref_dir)
        replace_json(args.output / 'time_analysis.json', analysis)
        print(json.dumps(analysis['paired_depth'], ensure_ascii=False))
        return

    if args.stage == 'endgame':
        if not args.modes:
            raise ValueError('endgame_requires_modes')
        audit_path = ROOT / settings['endgame_audit']
        audit_data = read_json(audit_path)
        positions = list(audit_data['positions'])
        modes = tuple(args.modes)
        rows = _run_positions(
            args.config,
            args.output / 'endgame',
            'endgame',
            positions,
            modes,
            timed=True,
            reg_path=audit_path,
        )
        analysis = analyze_endgame(rows, modes, positions)
        replace_json(args.output / 'endgame_analysis.json', analysis)
        print(json.dumps(analysis['summary'], ensure_ascii=False))
        return

    if args.stage == 'reuse-probe':
        if not args.modes:
            raise ValueError('reuse_probe_requires_modes')
        positions = search_quality._load_population(reg_path, 'development')
        early_mid = [p for p in positions if p['stratum'] == 'early_mid'][:12]
        modes = tuple(args.modes)
        with_reuse = _run_positions(
            args.config,
            args.output / 'reuse_on',
            'reuse_on',
            early_mid,
            modes,
            timed=False,
            reg_path=reg_path,
            reuse_children=True,
        )
        without_reuse = _run_positions(
            args.config,
            args.output / 'reuse_off',
            'reuse_off',
            early_mid,
            modes,
            timed=False,
            reg_path=reg_path,
            reuse_children=False,
        )
        comparison: dict[str, Any] = {}
        for mode in modes:
            ratios = []
            node_diffs = 0
            for p in early_mid:
                on = with_reuse[(str(p['id']), mode)]
                off = without_reuse[(str(p['id']), mode)]
                if on['result']['nodes'] != off['result']['nodes']:
                    node_diffs += 1
                ratios.append(on['elapsed_ns'] / off['elapsed_ns'])
            comparison[mode] = {
                'n': len(ratios),
                'node_diffs': node_diffs,
                'elapsed_ratio_on_over_off_median': statistics.median(ratios),
                'elapsed_ratio_on_over_off_mean': statistics.mean(ratios),
            }
        replace_json(args.output / 'reuse_probe.json', comparison)
        print(json.dumps(comparison, ensure_ascii=False))
        return

    if args.stage == 'diag-overhead':
        positions = search_quality._load_population(reg_path, 'development')
        sample = [p for p in positions if p['stratum'] == 'early_mid'][:12]
        modes = tuple(args.modes or ('static',))
        results: dict[str, Any] = {}
        for mode in modes:
            ratios = []
            for p in sample:
                on = search_one(p, mode, timed=False, collect_diagnostics=True)
                off = search_one(p, mode, timed=False, collect_diagnostics=False)
                ratios.append(on['elapsed_ns'] / off['elapsed_ns'])
            results[mode] = {
                'n': len(ratios),
                'diag_on_over_off_median': statistics.median(ratios),
                'diag_on_over_off_mean': statistics.mean(ratios),
            }
        replace_json(args.output / 'diag_overhead.json', results)
        print(json.dumps(results, ensure_ascii=False))


if __name__ == '__main__':
    main()
