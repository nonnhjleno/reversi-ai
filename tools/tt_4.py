"""TT-4の事前登録に従い、正確性と探索性能を比較する。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import cast
from unittest.mock import patch

from harness import referee
from tools import speed_1, speed_3
from tools.development_pairs import _inventory, _lease
from tools.phase7_longrun_os import child, identity

Raw = dict[str, object]
PLAN = Path('configs/tt_4/20261220-01.json')
WORKER = Path('tools/speed_3_worker.py')


def _read(path: Path) -> Raw:
    """JSONオブジェクトを読み、不正な形式を拒否する。"""
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f'object_required: {path}')
    return cast(Raw, data)


def _sources(plan: Raw) -> dict[str, str]:
    """登録済み入力と実行コードの実バイトを照合する。"""
    expected = cast(dict[str, str], plan['source_sha256'])
    for name, digest in expected.items():
        if speed_1._hash(Path(name)) != digest:
            raise ValueError(f'preregistered_source_changed: {name}')
    paths = [PLAN, WORKER, Path(__file__)]
    return {**expected, **{path.as_posix(): speed_1._hash(path) for path in paths}}


def _schedule(ids: list[str], repeats: int) -> Iterator[tuple[str, int, list[str]]]:
    """登録どおりに局面と反復ごとに4条件の実行順を変える。"""
    for repeat in range(repeats):
        for index, key in enumerate(ids):
            labels = list('ABCD')
            offset = (index + repeat) % len(labels)
            labels = labels[offset:] + labels[:offset]
            if repeat % 2:
                labels.reverse()
            yield key, repeat, labels


def _condition(plan: Raw, label: str) -> Raw:
    """実験条件をSpeed-3ワーカーが読む形に変換する。"""
    entry = cast(Raw, cast(Raw, plan['conditions'])[label])
    return {**cast(Raw, entry['tt']), 'speed_options': entry['speed_options']}


def _trial(
    output: Path,
    stage: str,
    label: str,
    position: speed_1._Position,
    repeat: int,
    budget: str,
    mode: str,
    plan: Raw,
) -> Path:
    """完了試行をハッシュ照合して再利用し、未完了試行は残したまま再試行する。"""
    folder = output / stage / label / f'{position["id"]}-{repeat}'
    folder.mkdir(parents=True, exist_ok=True)
    attempts = sorted(folder.glob('try-*'))
    for attempt in attempts:
        marker = attempt / 'complete.json'
        if marker.is_file():
            if _read(marker)['files'] != _inventory(attempt):
                raise ValueError(f'completed_trial_changed: {attempt}')
            return attempt
    attempt = folder / f'try-{len(attempts):02d}'
    attempt.mkdir()
    worker_plan: Raw = {
        'tt_common': plan['tt_common'],
        'conditions': {label: _condition(plan, label)},
    }
    speed_1._trial(attempt, worker_plan, position, label, budget, mode, repeat)
    speed_1._write(attempt / 'complete.json', {'files': _inventory(attempt)})
    return attempt


def _result(path: Path, label: str) -> Raw:
    """完了済みのワーカー出力を読む。"""
    (result,) = path.glob(f'*-{label}.result.json')
    return _read(result)


def _measure(
    output: Path,
    stage: str,
    ids: list[str],
    repeats: int,
    positions: dict[str, speed_1._Position],
    plan: Raw,
    budget: str,
    mode: str,
) -> None:
    """指定した全局面を登録済み順序で測定する。"""
    for key, repeat, labels in _schedule(ids, repeats):
        for label in labels:
            _trial(output, stage, label, positions[key], repeat, budget, mode, plan)


def _fixed_check(
    output: Path,
    stage: str,
    ids: list[str],
    repeats: int,
    positions: dict[str, speed_1._Position],
) -> None:
    """同値性を検査し、Speedだけが違う条件では探索木も照合する。"""
    for key, repeat, _ in _schedule(ids, repeats):
        records: dict[str, Raw] = {}
        legal = referee.legal_moves(tuple(positions[key]['board']), positions[key]['to_move'])
        for label in 'ABCD':
            folder = output / stage / label / f'{key}-{repeat}'
            completed = [
                path for path in sorted(folder.glob('try-*')) if (path / 'complete.json').is_file()
            ]
            if not completed:
                raise ValueError(f'fixed_trial_missing: {folder}')
            result = _result(completed[0], label)
            records[label] = speed_3._signature(result)
            search = cast(Raw, result['search'])
            outcome = cast(Raw, search['result'])
            move = outcome['move']
            if (legal and (not isinstance(move, list) or tuple(move) not in legal)) or (
                not legal and move is not None
            ):
                raise ValueError(f'illegal_move: {key} {label}')
            if cast(Raw, search['hash_move'])['illegal']:
                raise ValueError(f'illegal_hash_move: {key} {label}')
        if records['A'] != records['B'] or records['C'] != records['D']:
            raise ValueError(f'speed_tree_mismatch: {key} {repeat}')
        values = [speed_3._value_signature(records[label]) for label in 'AC']
        if values[0] != values[1]:
            raise ValueError(f'tt_value_or_move_mismatch: {key} {repeat}')


def _canary(
    output: Path,
    stage: str,
    positions: dict[str, speed_1._Position],
    plan: Raw,
) -> None:
    """固定局面で環境悪化を検知し、基準の2倍を超えれば停止する。"""
    path = _trial(output, 'canary-' + stage, 'A', positions['SQ-001'], 0, 'fixed6.5', 'plain', plan)
    result = _result(path, 'A')
    elapsed = int(str(cast(Raw, result['search'])['elapsed_ns']))
    baseline_path = output / 'canary-baseline.json'
    if not baseline_path.exists():
        speed_1._write(baseline_path, {'elapsed_ns': elapsed})
    baseline = int(str(_read(baseline_path)['elapsed_ns']))
    if elapsed > baseline * 2:
        raise ValueError(f'canary_environment_degraded: {stage} {elapsed} {baseline}')


def _execute(output: Path) -> None:
    """登録された条件で正確性、固定深度と時間探索を順に実行する。"""
    plan = _read(PLAN)
    sources = _sources(plan)
    registration = output / 'registration.json'
    record = {'plan_sha256': speed_1._hash(PLAN), 'sources': sources}
    if registration.is_file():
        if _read(registration) != record:
            raise ValueError('resume_requires_identical_sources')
    else:
        speed_1._write(registration, record)
    population = _read(Path(str(plan['population'])))
    positions = {
        row['id']: row
        for row in cast(list[speed_1._Position], population['positions'])
        if row['split'] == 'development'
    }
    count = len(list(output.glob('session-*.json')))
    speed_1._write(
        output / f'session-{count:03d}.json',
        {
            'pid': os.getpid(),
            'identity': identity(os.getpid()),
            'argv': sys.argv,
            'python': sys.version,
            'environment': speed_1._environment(),
        },
    )
    speed_plan = _read(Path('configs/speed_3/20261219-01.json'))
    _, oracles = speed_3._load_assets(output, speed_plan, positions)
    common = cast(Raw, plan['tt_common'])
    configs = {
        'A': cast(Raw, cast(Raw, plan['conditions'])['A'])['tt'],
        'C': cast(Raw, cast(Raw, plan['conditions'])['C'])['tt'],
    }
    options = cast(list[str], cast(Raw, cast(Raw, plan['conditions'])['B'])['speed_options'])
    _canary(output, 'a-before', positions, plan)
    for chosen in ([], options):
        speed_3._ensure_oracle(
            output, chosen, cast(dict[str, Raw], configs), common, positions, oracles
        )
    main = cast(list[str], plan['main_ids'])
    stage_a_ids = main[:4]
    _measure(output, 'fixed-main', stage_a_ids, 2, positions, plan, 'fixed6.5', 'plain')
    _fixed_check(output, 'fixed-main', stage_a_ids, 2, positions)
    _canary(output, 'a-after', positions, plan)
    print('Stage A independent oracle and initial correctness complete', flush=True)
    validation = cast(list[str], plan['validation_ids'])
    fixed_repeats = int(str(plan['fixed_repeats']))
    _measure(output, 'fixed-main', main, fixed_repeats, positions, plan, 'fixed6.5', 'plain')
    _fixed_check(output, 'fixed-main', main, fixed_repeats, positions)
    _measure(
        output, 'fixed-validation', validation, fixed_repeats, positions, plan, 'fixed6.5', 'plain'
    )
    _fixed_check(output, 'fixed-validation', validation, fixed_repeats, positions)
    _canary(output, 'b-after', positions, plan)
    if _sources(plan) != sources:
        raise ValueError('sources_changed_during_execution')
    marker = output / 'stage-ab-completed.json'
    if not marker.exists():
        speed_1._write(marker, {'plan_sha256': speed_1._hash(PLAN), 'sources': sources})
    print('Stage B fixed-depth measurements complete', flush=True)


def main() -> None:
    """排他制御の下で再開する。指定時は独立Windowsプロセスで起動する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--detach', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.detach:
        count = len(list(output.glob('process-*.log')))
        process = child(
            [sys.executable, '-B', '-m', 'tools.tt_4', str(output)],
            Path.cwd(),
            output / f'process-{count:03d}.log',
            detached=True,
        )
        print(process.pid)
        return
    with (
        _lease(output / 'run.lock'),
        patch.object(speed_1, '_WORKER', WORKER),
        patch.object(
            subprocess, 'run', partial(subprocess.run, creationflags=subprocess.CREATE_NO_WINDOW)
        ),
        patch.dict(os.environ, {'PYTHONHASHSEED': '0'}),
    ):
        _execute(output)


if __name__ == '__main__':
    main()
