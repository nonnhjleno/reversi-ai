"""TT-4の候補と凍結Candidate-Cを開発用回帰局面で比較する。"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import zipfile
from functools import partial
from pathlib import Path
from typing import cast
from unittest.mock import patch

from harness import referee
from tools import game_analysis_analysis, speed_1, tt_4, tt_4_followup
from tools.development_pairs import _inventory, _lease
from tools.phase7_longrun_os import child, identity

Raw = dict[str, object]
FROZEN_WORKER = Path('tools/tt_4_frozen_worker.py')
FROZEN_ROOT = Path('evaluation_results/tt4-preparation/candidate-c-frozen')


def _check_frozen(plan: Raw) -> None:
    """凍結ZIPの全ファイルと展開済みファイルの実バイトを照合する。"""
    stage = cast(Raw, plan['stage_e'])
    archive = Path(str(stage['candidate_c_path']))
    if speed_1._hash(archive) != stage['candidate_c_sha256']:
        raise ValueError('candidate_c_archive_changed')
    with zipfile.ZipFile(archive) as source:
        for member in source.infolist():
            if member.is_dir():
                continue
            path = FROZEN_ROOT / member.filename
            if not path.is_file() or path.read_bytes() != source.read(member):
                raise ValueError(f'candidate_c_extracted_changed: {member.filename}')


def _frozen_trial(
    output: Path,
    position: speed_1._Position,
    plan: Raw,
) -> Path:
    """凍結版の完了記録を照合し、不完全な試行は保全して再試行する。"""
    folder = output / 'game-regression' / 'F' / f'{position["id"]}-0'
    folder.mkdir(parents=True, exist_ok=True)
    attempts = sorted(folder.glob('try-*'))
    for attempt in attempts:
        marker = attempt / 'complete.json'
        if marker.is_file():
            if tt_4._read(marker)['files'] != _inventory(attempt):
                raise ValueError(f'frozen_trial_changed: {attempt}')
            return attempt
    attempt = folder / f'try-{len(attempts):02d}'
    attempt.mkdir()
    worker_plan: Raw = {'tt_common': plan['tt_common'], 'conditions': {'F': {}}}
    with (
        patch.object(speed_1, '_WORKER', FROZEN_WORKER),
        patch.dict(os.environ, {'TT4_FROZEN_ROOT': str(FROZEN_ROOT.resolve())}),
    ):
        speed_1._trial(attempt, worker_plan, position, 'F', 'time6.5', 'plain', 0)
    speed_1._write(attempt / 'complete.json', {'files': _inventory(attempt)})
    return attempt


def _execute(output: Path) -> None:
    """事前登録済みの56局面をB・D・凍結Cで測定する。"""
    plan = tt_4._read(tt_4.PLAN)
    sources = tt_4._sources(plan)
    followup = tt_4._read(output / 'stage-cd-completed.json')
    if followup['sources'] != sources:
        raise ValueError('earlier_stage_sources_changed')
    _check_frozen(plan)
    own = speed_1._hash(Path(__file__))
    frozen_worker_hash = speed_1._hash(FROZEN_WORKER)
    registration = {
        'sources': sources,
        'followup_sha256': speed_1._hash(Path('tools/tt_4_followup.py')),
        'runner_sha256': own,
        'frozen_worker_sha256': frozen_worker_hash,
        'schedule': 'rotate B,D,F by zero-based entry order; one 6.5s trial per candidate and entry',
    }
    reg = output / 'game-registration.json'
    if reg.is_file():
        if tt_4._read(reg) != registration:
            raise ValueError('game_source_changed')
    else:
        speed_1._write(reg, registration)
    count = len(list(output.glob('game-session-*.json')))
    speed_1._write(
        output / f'game-session-{count:03d}.json',
        {
            'pid': os.getpid(),
            'identity': identity(os.getpid()),
            'argv': sys.argv,
            'python': sys.version,
            'environment': speed_1._environment(),
        },
    )
    game_plan = cast(Raw, plan['stage_e'])
    benchmark = tt_4._read(Path(str(game_plan['benchmark_path'])))
    entries = cast(list[Raw], benchmark['entries'])
    if len(entries) != 56 or benchmark['dataset_role'] != 'development_regression':
        raise ValueError('invalid_game_benchmark')
    population = tt_4._read(Path(str(plan['population'])))
    positions = {
        row['id']: row
        for row in cast(list[speed_1._Position], population['positions'])
        if row['split'] == 'development'
    }
    tt_4._canary(output, 'e-before', positions, plan)
    for index, entry in enumerate(entries):
        key = str(entry['entry_id'])
        position: speed_1._Position = {
            'id': key,
            'split': 'development',
            'board': cast(list[str], entry['board']),
            'to_move': str(entry['turn']),
        }
        labels = list('BDF')
        offset = index % len(labels)
        for label in labels[offset:] + labels[:offset]:
            if label == 'F':
                _frozen_trial(output, position, plan)
            else:
                tt_4._trial(output, 'game-regression', label, position, 0, 'time6.5', 'plain', plan)
        print(f'game-regression {index + 1}/56', flush=True)
    tt_4._canary(output, 'e-after', positions, plan)
    for label in 'BDF':
        results: list[Raw] = []
        for entry in entries:
            key = str(entry['entry_id'])
            folder = tt_4_followup._completed(output, 'game-regression', label, key, 0)
            record = tt_4._result(folder, label)
            search = cast(Raw, record['search'])
            outcome = cast(Raw, search['result'])
            move = outcome['move']
            legal = referee.legal_moves(tuple(cast(list[str], entry['board'])), str(entry['turn']))
            if (legal and (not isinstance(move, list) or tuple(move) not in legal)) or (
                not legal and move is not None
            ):
                raise ValueError(f'game_illegal_move: {key} {label}')
            results.append(
                {
                    'position_id': entry['position_id'],
                    'status': 'ok',
                    'move': move,
                    'elapsed_ns': search['elapsed_ns'],
                    'completed_depth': outcome['completed_depth'],
                    'nodes': outcome['nodes'],
                    'stop_reason': outcome['stop_reason'],
                    'peak': record['peak_working_set_bytes'],
                }
            )
        report = game_analysis_analysis.verify_benchmark(
            benchmark,
            results,
            candidate_name=label,
            budget={
                'kind': 'time',
                'budget_seconds': 6.5,
                'limit_ns': 10_000_000_000,
                'response_target_ns': 7_000_000_000,
            },
            source_hashes=sources,
        )
        path = output / f'game-{label}-summary.json'
        if not path.exists():
            speed_1._write(path, {'verification': report, 'trials': results})
    _check_frozen(plan)
    if tt_4._sources(plan) != sources or speed_1._hash(Path(__file__)) != own:
        raise ValueError('game_source_changed')
    if speed_1._hash(FROZEN_WORKER) != frozen_worker_hash:
        raise ValueError('frozen_worker_changed')
    marker = output / 'stage-e-completed.json'
    if not marker.exists():
        speed_1._write(marker, registration)
    print('Stage E complete', flush=True)


def main() -> None:
    """排他ロックを取得し、指定時は非表示の独立プロセスで実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--detach', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    if args.detach:
        count = len(list(output.glob('game-process-*.log')))
        process = child(
            [sys.executable, '-B', '-m', 'tools.tt_4_game', str(output)],
            Path.cwd(),
            output / f'game-process-{count:03d}.log',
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
