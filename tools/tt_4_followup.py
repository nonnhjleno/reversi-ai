"""TT-4の固定深度を集計し、時間探索と実通信を記録する。"""

from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
from functools import partial
from pathlib import Path
from typing import cast
from unittest.mock import patch

from tools import speed_1, speed_3, tt_4
from tools.development_pairs import _inventory, _lease
from tools.phase7_longrun_os import child, identity

Raw = dict[str, object]


def _completed(output: Path, stage: str, label: str, key: str, repeat: int) -> Path:
    """保存済み試行の中身を照合して返す。"""
    folder = output / stage / label / f'{key}-{repeat}'
    attempts = [p for p in sorted(folder.glob('try-*')) if (p / 'complete.json').is_file()]
    if len(attempts) != 1:
        raise ValueError(f'unique_complete_trial_required: {folder}')
    path = attempts[0]
    if tt_4._read(path / 'complete.json')['files'] != _inventory(path):
        raise ValueError(f'completed_trial_changed: {path}')
    return path


def _fixed_summary(output: Path, plan: Raw, ids: list[str], stage: str) -> Raw:
    """登録された対比の局面別時間比・探索ノード数を集計する。"""
    repeats = int(str(plan['fixed_repeats']))
    values: dict[str, dict[str, list[Raw]]] = {}
    for key, repeat, _ in tt_4._schedule(ids, repeats):
        for label in 'ABCD':
            path = _completed(output, stage, label, key, repeat)
            result = tt_4._result(path, label)
            search = cast(Raw, result['search'])
            outcome = cast(Raw, search['result'])
            values.setdefault(key, {}).setdefault(label, []).append(
                {
                    'elapsed_ns': search['elapsed_ns'],
                    'nodes': outcome['nodes'],
                    'leaves': outcome['leaves'],
                    'cutoffs': outcome['cutoffs'],
                    'depth': outcome['completed_depth'],
                    'tt': search['tt'],
                    'hash_move': search['hash_move'],
                    'peak': result['peak_working_set_bytes'],
                }
            )
    comparisons: Raw = {}
    boot = cast(Raw, plan['bootstrap'])
    for left, right in ('AB', 'AC', 'AD', 'BD', 'CD'):
        pairs = {
            key: [
                (int(str(a['elapsed_ns'])), int(str(b['elapsed_ns'])))
                for a, b in zip(values[key][left], values[key][right], strict=True)
            ]
            for key in ids
        }
        comparisons[left + '-' + right] = speed_3._paired_median(
            pairs, ids, int(str(boot['seed'])), int(str(boot['repeats']))
        )
    return {'by_position': values, 'comparisons': comparisons}


def _timed_summary(
    output: Path,
    plan: Raw,
    ids: list[str],
    stage: str,
    references: dict[str, Raw],
) -> Raw:
    """時間探索の深度、作業量、参照一致、メモリを局面別に保持する。"""
    repeats = int(str(plan['timed_repeats']))
    rows: dict[str, list[Raw]] = {label: [] for label in 'ABCD'}
    for key, repeat, _ in tt_4._schedule(ids, repeats):
        for label in 'ABCD':
            path = _completed(output, stage, label, key, repeat)
            result = tt_4._result(path, label)
            search = cast(Raw, result['search'])
            outcome = cast(Raw, search['result'])
            elapsed = int(str(search['elapsed_ns']))
            nodes = int(str(outcome['nodes']))
            row: Raw = {
                'id': key,
                'repeat': repeat,
                'search_ns': elapsed,
                'nodes': nodes,
                'nps': nodes * 1e9 / elapsed if elapsed else None,
                'depth': outcome['completed_depth'],
                'move': outcome['move'],
                'value': outcome['value'],
                'stop_reason': outcome['stop_reason'],
                'stop_deadline_ns': outcome['stop_deadline_ns'],
                'stop_requested_ns': outcome['stop_requested_ns'],
                'tt': search['tt'],
                'hash_move': search['hash_move'],
                'peak': result['peak_working_set_bytes'],
            }
            ref = references.get(key)
            if ref and ref.get('stratum') == 'early_mid' and isinstance(outcome['move'], list):
                from tools import search_quality

                fixed = cast(list[object], ref['fixed_root_values'])
                vals = search_quality._depth_values(fixed, 8)
                move = ' '.join(map(str, cast(list[int], outcome['move'])))
                if len(vals) == len(fixed) and move in vals:
                    row['d8_regret'] = max(vals.values()) - vals[move]
                    row['d8_agree'] = row['d8_regret'] == 0
            rows[label].append(row)
    summary: Raw = {}
    for label, group in rows.items():
        regrets = [float(str(row['d8_regret'])) for row in group if 'd8_regret' in row]
        agrees = [bool(row['d8_agree']) for row in group if 'd8_agree' in row]
        summary[label] = {
            'runs': len(group),
            'depth_mean': statistics.mean(int(str(row['depth'])) for row in group),
            'depth_median': statistics.median(int(str(row['depth'])) for row in group),
            'nps_mean': statistics.mean(
                float(str(row['nps'])) for row in group if row['nps'] is not None
            ),
            'exact_count': sum(row['stop_reason'] == 'terminal_depth_completed' for row in group),
            'd8_regret_mean': statistics.mean(regrets) if regrets else None,
            'd8_agree_rate': statistics.mean(agrees) if agrees else None,
            'd8_count': len(regrets),
            'max_search_ns': max(int(str(row['search_ns'])) for row in group),
            'max_peak': max(int(str(row['peak'])) for row in group),
        }
    return {'rows': rows, 'summary': summary}


def _protocol_summary(
    output: Path,
    plan: Raw,
    ids: list[str],
    stage: str,
    references: dict[str, Raw],
    budget: str,
) -> Raw:
    """親子の通信時刻と探索結果を分けて検証する。"""
    repeats = int(str(plan['timed_repeats']))
    target = 7_000_000_000 if budget == 'time6.5' else 9_500_000_000
    internal = 6_500_000_000 if budget == 'time6.5' else 9_000_000_000
    rows: dict[str, list[Raw]] = {label: [] for label in 'ABCD'}
    for key, repeat, _ in tt_4._schedule(ids, repeats):
        for label in 'ABCD':
            path = _completed(output, stage, label, key, repeat)
            row = speed_3._response(path, label, references.get(key), target, internal)
            rows[label].append({'id': key, 'repeat': repeat, **row})
    return {
        'rows': rows,
        'summary': {label: speed_3._timed_summary(group) for label, group in rows.items()},
    }


def _execute(output: Path) -> None:
    """事前登録を照合し、既存の試行を再利用して時間条件を実行する。"""
    plan = tt_4._read(tt_4.PLAN)
    sources = tt_4._sources(plan)
    completed = tt_4._read(output / 'stage-ab-completed.json')
    if completed['sources'] != sources or completed['plan_sha256'] != speed_1._hash(tt_4.PLAN):
        raise ValueError('fixed_stage_sources_changed')
    own = speed_1._hash(Path(__file__))
    path = output / 'followup-registration.json'
    record = {'sources': sources, 'runner_sha256': own}
    if path.is_file():
        if tt_4._read(path) != record:
            raise ValueError('followup_source_changed')
    else:
        speed_1._write(path, record)
    count = len(list(output.glob('followup-session-*.json')))
    speed_1._write(
        output / f'followup-session-{count:03d}.json',
        {
            'pid': os.getpid(),
            'identity': identity(os.getpid()),
            'argv': sys.argv,
            'python': sys.version,
            'environment': speed_1._environment(),
        },
    )
    population = tt_4._read(Path(str(plan['population'])))
    positions = {
        row['id']: row
        for row in cast(list[speed_1._Position], population['positions'])
        if row['split'] == 'development'
    }
    references, _ = speed_3._load_assets(
        output, tt_4._read(Path('configs/speed_3/20261219-01.json')), positions
    )
    main = cast(list[str], plan['main_ids'])
    validation = cast(list[str], plan['validation_ids'])
    timed = cast(list[str], plan['timed_ids'])
    repeats = int(str(plan['timed_repeats']))
    fixed_path = output / 'stage-b-summary.json'
    if not fixed_path.exists():
        speed_1._write(
            fixed_path,
            {
                'main': _fixed_summary(output, plan, main, 'fixed-main'),
                'validation': _fixed_summary(output, plan, validation, 'fixed-validation'),
            },
        )
    tt_4._canary(output, 'c-before', positions, plan)
    for budget in ('time6.5', 'time9.0'):
        for split, ids in (('main', main), ('validation', validation)):
            stage = 'timed-' + budget + '-' + split
            tt_4._measure(output, stage, ids, repeats, positions, plan, budget, 'plain')
            target = output / (stage + '-summary.json')
            if not target.exists():
                speed_1._write(target, _timed_summary(output, plan, ids, stage, references))
            print(stage + ' complete', flush=True)
    tt_4._canary(output, 'c-after', positions, plan)
    tt_4._canary(output, 'd-before', positions, plan)
    for budget in ('time6.5', 'time9.0'):
        stage = 'protocol-' + budget
        tt_4._measure(output, stage, timed, repeats, positions, plan, budget, 'protocol')
        target = output / (stage + '-summary.json')
        if not target.exists():
            speed_1._write(
                target, _protocol_summary(output, plan, timed, stage, references, budget)
            )
        print(stage + ' complete', flush=True)
    tt_4._canary(output, 'd-after', positions, plan)
    if tt_4._sources(plan) != sources or speed_1._hash(Path(__file__)) != own:
        raise ValueError('sources_changed_during_execution')
    marker = output / 'stage-cd-completed.json'
    if not marker.exists():
        speed_1._write(marker, record)
    print('Stage C and D complete', flush=True)


def main() -> None:
    """同じOSロックで排他し、必要なら非表示の独立プロセスで開始する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--detach', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    if args.detach:
        count = len(list(output.glob('followup-process-*.log')))
        process = child(
            [sys.executable, '-B', '-m', 'tools.tt_4_followup', str(output)],
            Path.cwd(),
            output / f'followup-process-{count:03d}.log',
            detached=True,
        )
        print(process.pid)
        return
    with (
        _lease(output / 'run.lock'),
        patch.object(speed_1, '_WORKER', tt_4.WORKER),
        patch.object(
            subprocess, 'run', partial(subprocess.run, creationflags=subprocess.CREATE_NO_WINDOW)
        ),
        patch.dict(os.environ, {'PYTHONHASHSEED': '0'}),
    ):
        _execute(output)


if __name__ == '__main__':
    main()
