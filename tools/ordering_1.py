"""Ordering-1の登録条件を使い開発局面を局面単位で取得する。"""

from __future__ import annotations

import argparse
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
MODES = ('static', 'root-pv', 'root-pv-line', 'root-rank', 'killer', 'history')


def fingerprint(path: Path) -> str:
    """改行差を除いたsource・設定のSHA-256を計算する。"""
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def search(record: dict[str, Any], mode: str, timed: bool) -> dict[str, object]:
    """一局面を採用済みW0・Bitboard・TT無効で探索する。"""
    board, color = search_quality._position_from_record(record)
    legal = bitboard.BitPosition.from_rows(board).legal_moves(color)
    iterations: list[timed_search.Iteration] = []
    actions: list[timed_search.RootActionIteration] = []
    ordering = timed_search.OrderingDiagnostics()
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
    )
    return {
        'id': record['id'],
        'mode': mode,
        'timed': timed,
        'elapsed_ns': time.perf_counter_ns() - started,
        'result': asdict(result),
        'iterations': [asdict(item) for item in iterations],
        'root_actions': [asdict(item) for item in actions],
        'ordering': asdict(ordering),
    }


def read_json(path: Path) -> dict[str, Any]:
    """JSONオブジェクトを読み込む。"""
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError('expected_json_object')
    return value


def select(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """登録済みの対応比率を使い最大3候補を選ぶ。"""
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row['id'], {})[row['mode']] = row
    candidates = []
    diagnostics = {}
    for mode in MODES[1:]:
        elapsed, nodes = [], []
        mismatches = 0
        for pair in grouped.values():
            if 'static' not in pair or mode not in pair:
                raise ValueError('incomplete_mode_coverage')
            base, other = pair['static'], pair[mode]
            base_steps = {x['depth']: x for x in base['iterations'] if x['completed']}
            other_steps = {x['depth']: x for x in other['iterations'] if x['completed']}
            for depth in base_steps.keys() & other_steps.keys():
                if (base_steps[depth]['move'], base_steps[depth]['value']) != (
                    other_steps[depth]['move'],
                    other_steps[depth]['value'],
                ):
                    mismatches += 1
            if base['result']['completed_depth'] == other['result']['completed_depth'] == 6:
                elapsed.append(other['elapsed_ns'] / base['elapsed_ns'])
                nodes.append(other['result']['nodes'] / base['result']['nodes'])
        med_t = statistics.median(elapsed) if elapsed else None
        med_n = statistics.median(nodes) if nodes else None
        diagnostics[mode] = {
            'comparable': len(elapsed),
            'mismatches': mismatches,
            'median_elapsed_ratio': med_t,
            'median_node_ratio': med_n,
        }
        if not mismatches and med_t is not None and med_n is not None and med_t <= 1 and med_n <= 1:
            candidates.append((med_t, MODES.index(mode), mode))
    return {'diagnostics': diagnostics, 'selected': [x[2] for x in sorted(candidates)[:3]]}


def run(config: Path, output: Path, stage: str) -> None:
    """登録assetの指紋と完了証拠を照合し、未取得項目を直列で測る。"""
    settings = read_json(config)
    reg = ROOT / settings['population']
    population = search_quality._load_population(reg, 'development')
    source_files = [
        Path(__file__),
        ROOT / 'reversi_player/timed_search.py',
        ROOT / 'reversi_player/bitboard.py',
        ROOT / 'reversi_player/manual_evaluation.py',
        ROOT / 'reversi_player/response_config.json',
        ROOT / 'tools/search_quality.py',
    ]
    identity = {
        'config': fingerprint(config),
        'population': fingerprint(reg),
        'sources': {str(x.relative_to(ROOT)): fingerprint(x) for x in source_files},
    }
    output.mkdir(parents=True, exist_ok=True)
    with _lease(output / 'run.lock'):
        registered = output / 'registration.json'
        if registered.exists() and read_json(registered) != identity:
            raise ValueError('registration_changed')
        if not registered.exists():
            replace_json(registered, identity)
        modes = MODES
        if stage == 'time':
            selected = read_json(output / 'selection.json')['selected']
            modes = ('static', *selected)
        folder = output / stage
        folder.mkdir(exist_ok=True)
        environment = Environment(output, PowerPolicy(battery_stop_percent=20), stage=stage)
        with environment.hold():
            for idx, record in enumerate(population):
                rotated = modes[idx % len(modes) :] + modes[: idx % len(modes)]
                for mode in rotated:
                    target = folder / f'{record["id"]}-{mode}.json'
                    if target.exists():
                        receipt = read_json(target)
                        if receipt.get('sha256') != search_quality._row_digest(receipt['row']):
                            raise ValueError('saved_result_damaged')
                        continue
                    if (output / 'pause.request').exists():
                        print('paused', flush=True)
                        return
                    before = _sample()
                    if stop_reason(before['power'], environment.policy) or before['event_error']:
                        print('environment unavailable', flush=True)
                        return
                    row = search(record, mode, timed=stage == 'time')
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
                        return
                    ratio = max(before['cpu_median_ns'], after['cpu_median_ns']) / min(
                        before['cpu_median_ns'], after['cpu_median_ns']
                    )
                    row['environment'] = {'before': before, 'after': after, 'cpu_ratio': ratio}
                    replace_json(target, {'row': row, 'sha256': search_quality._row_digest(row)})
                    print(stage, record['id'], mode, flush=True)
        if stage == 'screen':
            rows = [read_json(p)['row'] for p in folder.glob('*.json')]
            result = select(rows)
            replace_json(output / 'selection.json', result)
            print(json.dumps(result, ensure_ascii=False), flush=True)


def main() -> None:
    """screenとtimeの取得・再開を実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('screen', 'time'))
    parser.add_argument('--config', type=Path, default=ROOT / 'configs/ordering_1/20261215-01.json')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(args.config, args.output, args.stage)


if __name__ == '__main__':
    main()
