"""Ordering-1の保存済み開発局面の結果を再集計する。"""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import statistics
from typing import Any

from tools import search_quality
from tools.ordering_1 import read_json

ROOT = Path(__file__).resolve().parents[1]
CAMPAIGN = ROOT / 'evaluation_results/ordering-1/20261215-01-retry1'
REFERENCE = ROOT / 'evaluation_results/search-quality/20261215-01/development'


def receipt(path: Path) -> dict[str, Any]:
    """行のハッシュを確認して原証拠を読み込む。"""
    data = read_json(path)
    row = data['row']
    if not isinstance(row, dict):
        raise ValueError('invalid_evidence_row')
    if data.get('sha256') != search_quality._row_digest(row):
        raise ValueError('evidence_digest_mismatch:' + str(path))
    return row


def p90(values: list[float]) -> float | None:
    """最近傍順位による90パーセンタイルを返す。"""
    if not values:
        return None
    values = sorted(values)
    return values[(9 * len(values) + 9) // 10 - 1]


def analyze() -> dict[str, Any]:
    """原証拠と既存参照だけを使い、尺度別・分類別に結果を集約する。"""
    selection = read_json(CAMPAIGN / 'selection.json')
    modes = ['static', *selection['selected']]
    screen = {
        (r['id'], r['mode']): r for p in (CAMPAIGN / 'screen').glob('*.json') for r in [receipt(p)]
    }
    timed = {
        (r['id'], r['mode']): r for p in (CAMPAIGN / 'time').glob('*.json') for r in [receipt(p)]
    }
    population = read_json(ROOT / 'benchmark_sets/search_quality/20261215-01/development.json')
    empties = {x['id']: x['empties'] for x in population['positions']}
    positions = sorted({key[0] for key in screen})
    if len(positions) != 72 or len(screen) != 504 or len(timed) != 72 * len(modes):
        raise ValueError('incomplete_evidence_coverage')
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    details: list[dict[str, Any]] = []
    for ident in positions:
        refrow = receipt(REFERENCE / f'{ident}.json')
        refs = refrow['fixed_root_values']
        depths = {
            depth: search_quality._depth_values(refs, depth) for depth in search_quality.DEPTHS
        }
        exact = refrow['exact_status'] == 'oracle_agrees' and isinstance(refrow['exact'], dict)
        if exact:
            reference = refrow['exact']['move_values']
            scale = 'disc_margin'
        elif refrow['stratum'] == 'early_mid' and len(depths[8]) == len(refs):
            reference = depths[8]
            scale = 'w0_d8'
        else:
            reference = {}
            scale = 'unavailable'
        classification = search_quality._classification(reference, depths, exact=exact)
        for mode in modes:
            row = timed[(ident, mode)]
            result = row['result']
            move = result['move']
            parsed_move = tuple(move) if move is not None else None
            score = search_quality.metrics(parsed_move, {}, reference)
            trace = {**result, 'iterations': row['iterations'], 'root_actions': row['root_actions']}
            discovery = search_quality._discovery(trace, set(classification['best_moves']))
            elapsed = row['elapsed_ns']
            root_at_depth = [
                a for a in row['root_actions'] if a['depth'] == result['completed_depth']
            ]
            best = set(classification['best_moves'])
            first_best_rank = next(
                (
                    index + 1
                    for index, action in enumerate(root_at_depth)
                    if search_quality._coord(action['move']) in best
                ),
                None,
            )
            oracle_agrees = None
            if exact and result['stop_reason'] == 'terminal_depth_completed':
                margin = refrow['exact']['margin']
                terminal_value = float(
                    1000 + margin if margin > 0 else -1000 + margin if margin < 0 else 0
                )
                oracle_agrees = (
                    result['value'] == terminal_value and score['best_move_accuracy'] is True
                )
            item = {
                'id': ident,
                'mode': mode,
                'scale': scale,
                'empties': empties[ident],
                'terminal_oracle_agrees': oracle_agrees,
                'labels': classification['labels'],
                'completed_depth': result['completed_depth'],
                'nodes': result['nodes'],
                'leaves': result['leaves'],
                'elapsed_ns': elapsed,
                'nps': result['nodes'] * 1e9 / elapsed if elapsed else None,
                'cutoffs': result['cutoffs'],
                'ordering': row['ordering'],
                'stop_reason': result['stop_reason'],
                'score': score,
                'discovery': discovery,
                'cpu_ratio': row['environment']['cpu_ratio'],
                'first_reference_best_rank': first_best_rank,
            }
            details.append(item)
            for label in ['all', *classification['labels']]:
                groups[(mode, scale, label)].append(item)
    summaries: dict[str, Any] = {}
    for (mode, scale, label), rows in sorted(groups.items()):
        regrets = [float(x['score']['regret']) for x in rows if x['score']['regret'] is not None]
        accuracy = [
            x['score']['best_move_accuracy']
            for x in rows
            if x['score']['best_move_accuracy'] is not None
        ]
        discovery_times = [
            x['discovery']['first_completed_best_ns'] / 1e9
            for x in rows
            if x['discovery']['first_completed_best_ns'] is not None
        ]
        summaries[f'{mode}:{scale}:{label}'] = {
            'n': len(rows),
            'scored': len(regrets),
            'accuracy': statistics.mean(accuracy) if accuracy else None,
            'regret_mean': statistics.mean(regrets) if regrets else None,
            'regret_p90': p90(regrets),
            'regret_max': max(regrets) if regrets else None,
            'depth_mean': statistics.mean(x['completed_depth'] for x in rows),
            'nps_median': statistics.median(x['nps'] for x in rows if x['nps'] is not None),
            'discovery_seconds_median': statistics.median(discovery_times)
            if discovery_times
            else None,
            'discovery_count': len(discovery_times),
            'first_reference_best_rank_median': statistics.median(
                x['first_reference_best_rank']
                for x in rows
                if x['first_reference_best_rank'] is not None
            )
            if any(x['first_reference_best_rank'] is not None for x in rows)
            else None,
            'cpu_ratio_over_1_20': sum(x['cpu_ratio'] > 1.20 for x in rows),
            'over_7_seconds': sum(x['elapsed_ns'] > 7_000_000_000 for x in rows),
            'terminal_proved': sum(x['stop_reason'] == 'terminal_depth_completed' for x in rows),
            'terminal_oracle_agrees': sum(x['terminal_oracle_agrees'] is True for x in rows),
            'terminal_oracle_mismatches': sum(x['terminal_oracle_agrees'] is False for x in rows),
        }
    paired = {}
    for mode in modes[1:]:
        deltas = [
            timed[(i, mode)]['result']['completed_depth']
            - timed[(i, 'static')]['result']['completed_depth']
            for i in positions
        ]
        paired[mode] = {
            'mean_depth_delta': statistics.mean(deltas),
            'deeper': sum(x > 0 for x in deltas),
            'same': sum(x == 0 for x in deltas),
            'shallower': sum(x < 0 for x in deltas),
        }
    return {
        'selection': selection,
        'positions': len(positions),
        'screen_rows': len(screen),
        'timed_rows': len(timed),
        'paired_depth': paired,
        'summaries': summaries,
        'details': details,
    }


def main() -> None:
    """完了済みcampaignの分析JSONを保存する。"""
    output = CAMPAIGN / 'analysis.json'
    output.write_text(json.dumps(analyze(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
