"""登録済みの開発局面だけでRangerの探索と実通信を計測する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict, cast

from harness import protocol, referee
from tools import experiment_environment as environment

_POPULATION = Path('benchmark_sets/search_quality/20261215-01/development.json')
_WORKER = Path('tools/speed_1_worker.py')
_REGISTRATION = Path('configs/speed_1/20261219-01.json')
_REGISTRATION_AGENTS = Path('configs/speed_agents/20261219-01.md')


class _Position(TypedDict):
    """開発母集団から読み取る局面情報。"""

    id: str
    split: str
    board: list[str]
    to_move: str


def _hash(path: Path) -> str:
    """実バイト列のSHA-256を返す。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, data: object) -> None:
    """既存証拠の上書きを防ぎ、UTF-8 JSONとして保存する。"""
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(data, stream, allow_nan=False, indent=2)
        stream.write('\n')


def _load() -> tuple[dict[str, object], dict[str, _Position]]:
    """母集団の来歴・split・登録IDを検証する。

    登録時のAGENTS.mdは保全したスナップショットと照合する。AGENTS.mdは運用方針の
    追記で変わり得るため、live bytesの一致は実験を実行する入口でだけ要求する。
    """
    plan = json.loads(_REGISTRATION.read_text(encoding='utf-8'))
    if plan['population'] != _POPULATION.as_posix() or plan['population_sha256'] != _hash(
        _POPULATION
    ):
        raise ValueError('development_population_mismatch')
    if plan['agents_sha256'] != _hash(_REGISTRATION_AGENTS):
        raise ValueError('registration_agents_mismatch')
    data = json.loads(_POPULATION.read_text(encoding='utf-8'))
    positions = {row['id']: row for row in data['positions']}
    selected = {key: positions[key] for key in plan['positions']}
    if any(row['split'] != 'development' for row in selected.values()):
        raise ValueError('development_positions_required')
    return plan, selected


def _assert_registered_agents(plan: dict[str, object], path: Path = Path('AGENTS.md')) -> None:
    """登録時と同じAGENTS.mdで実験を実行していることを確認する。

    スナップショット照合は登録記録の来歴を確かめるものであり、実行中の運用方針が
    登録時から変わっていないことまでは保証しない。そのため実行の入口ではlive
    bytesを登録hashと照合し、変更があれば再登録なしに結果を取得しない。
    """
    if plan['agents_sha256'] != _hash(path):
        raise ValueError('agents_mismatch')


def _schedule(ids: list[str], repeats: int) -> Iterator[tuple[int, str, str]]:
    """反復ごとに局面順の先頭とA/Bの先後をずらす。"""
    for repeat in range(repeats):
        offset = repeat % len(ids)
        for index, key in enumerate(ids[offset:] + ids[:offset]):
            for label in 'AB' if (repeat + index) % 2 == 0 else 'BA':
                yield repeat, key, label


def _protocol_trial(rows: tuple[str, ...], turn: str) -> dict[str, object]:
    """常駐子へ本来のコマンドを送り、独立refereeで着手と盤面を照合する。"""
    player = protocol.Player(_WORKER, startup_timeout=10.0)
    other = 'W' if turn == 'B' else 'B'
    try:
        if player.name != 'ranger':
            raise ValueError('name_mismatch')
        if referee.legal_moves(rows, turn):
            response = player._exchange('genmove ' + turn, 10.0)
            x, y = map(int, response[0].split())
            if (x, y) not in referee.legal_moves(rows, turn):
                raise ValueError('illegal_genmove')
            rows = referee.apply_move(rows, turn, (x, y))
        for color in (other, turn):
            choices = referee.legal_moves(rows, color)
            if choices:
                x, y = choices[0]
                player._exchange(f'play {color} {x} {y}', 1.0)
                rows = referee.apply_move(rows, color, (x, y))
                break
        if tuple(player._exchange('showboard', 1.0)) != rows:
            raise ValueError('board_mismatch')
        player._exchange('name', 1.0)
        player.finish()
        if player.process.returncode != 0 or player.stderr_tail:
            raise ValueError('worker_output_error')
    finally:
        if player.process.poll() is None:
            player.abort()
    return {
        'commands': player.commands,
        'lifecycle': player.lifecycle,
        'exit_code': player.process.returncode,
        'stderr_tail': list(player.stderr_tail),
    }


def _environment() -> dict[str, object]:
    """電源、物理メモリ、CPU負荷の元カウンタ、競合候補を保存する。"""
    processes = environment._process_cpu_snapshot()
    rows = cast(list[dict[str, object]], processes['processes'])
    python = [
        row
        for row in rows
        if str(row.get('name', '')).lower() in ('python.exe', 'pythonw.exe', 'pytest.exe')
    ]
    return {
        'power': environment.read_power(),
        'memory': environment._memory(),
        'cpu_ticks': environment._idle_ticks(),
        'python_processes': python,
        'process_query_status': processes['status'],
    }


def _assert_environment(state: dict[str, object]) -> None:
    """AC起動と他のPython実行の不在を確認する。"""
    if cast(environment.Power, state['power'])['source'] != 'ac':
        raise ValueError('ac_required')
    others = [
        row
        for row in cast(list[dict[str, object]], state['python_processes'])
        if row['pid'] != os.getpid()
    ]
    if others:
        raise ValueError(f'other_python_processes: {others}')


def _trial(
    output: Path,
    plan: dict[str, object],
    position: _Position,
    label: str,
    budget: str,
    mode: str,
    repeat: int,
) -> None:
    """1試行の入力、外部観測、終了状態と環境を保存する。"""
    key = position['id']
    request = output / f'{budget}-{mode}-{repeat}-{key}-{label}.json'
    conditions = cast(dict[str, dict[str, object]], plan['conditions'])
    tt = dict(cast(dict[str, object], plan['tt_common']), **conditions[label])
    _write(
        request,
        dict(
            position=key,
            rows=position['board'],
            turn=position['to_move'],
            condition=label,
            budget=budget,
            mode=mode,
            repeat=repeat,
            tt=tt,
        ),
    )
    previous = os.environ.get('RANGER_SPEED_REQUEST')
    os.environ['RANGER_SPEED_REQUEST'] = str(request)
    before = _environment()
    receipt: dict[str, object] = {'before': before}
    started = time.perf_counter_ns()
    try:
        _assert_environment(before)
        if mode == 'protocol':
            receipt.update(_protocol_trial(tuple(position['board']), position['to_move']))
        else:
            argv = [sys.executable, '-B', str(_WORKER)]
            child_start = time.perf_counter_ns()
            result = subprocess.run(argv, capture_output=True, timeout=20.0, check=False)
            child_end = time.perf_counter_ns()
            request.with_suffix('.stdout').write_bytes(result.stdout)
            request.with_suffix('.stderr').write_bytes(result.stderr)
            receipt.update(
                argv=argv, exit_code=result.returncode, process_wall_ns=child_end - child_start
            )
            if result.returncode or result.stdout or result.stderr:
                raise ValueError(f'worker_output_error: {request}')
        if not request.with_suffix('.result.json').is_file():
            raise ValueError('missing_worker_result')
    except BaseException as error:
        receipt['error'] = repr(error)
        if isinstance(error, protocol.HarnessError):
            receipt['diagnostics'] = error.diagnostics
        raise
    finally:
        if previous is None:
            os.environ.pop('RANGER_SPEED_REQUEST', None)
        else:
            os.environ['RANGER_SPEED_REQUEST'] = previous
        receipt['parent_wall_ns'] = time.perf_counter_ns() - started
        receipt['after'] = _environment()
        _write(request.with_suffix('.receipt.json'), receipt)
    _assert_environment(cast(dict[str, object], receipt['after']))


def _sources() -> dict[str, str]:
    """計測に使うエンジン、ハーネス、ツールと資産を列挙する。"""
    paths = [
        Path('AGENTS.md'),
        _REGISTRATION,
        _POPULATION,
        _WORKER,
        Path(__file__),
        Path('harness/referee.py'),
        Path('harness/protocol.py'),
        Path('tools/experiment_environment.py'),
        Path('tools/speed_1_micro.py'),
    ]
    paths += sorted(Path('reversi_player').glob('*.py'))
    paths += sorted(Path('submissions/candidate-c').glob('*'))
    return {path.resolve().relative_to(Path.cwd()).as_posix(): _hash(path) for path in paths}


def _run(output: Path) -> None:
    """事前登録順に測定し、途中失敗でも収集済みの証拠を保つ。"""
    from tools import speed_1_micro

    plan, positions = _load()
    _assert_registered_agents(plan)
    sources = _sources()
    output.mkdir(parents=True, exist_ok=False)
    _write(
        output / 'launch.json',
        dict(
            argv=sys.argv,
            executable=sys.executable,
            python=sys.version,
            os=platform.platform(),
            processor=platform.processor(),
            logical_cpus=os.cpu_count(),
            int_info=list(sys.int_info),
            source_hashes=sources,
            environment=_environment(),
            registered=plan,
        ),
    )
    count = 0
    for mode, repeats in cast(dict[str, int], plan['fixed']).items():
        for repeat, key, label in _schedule(list(positions), repeats):
            _trial(output, plan, positions[key], label, 'fixed6.5', mode, repeat)
            count += 1
        print(f'{mode}: {count}', flush=True)
    for budget, repeats in cast(dict[str, int], plan['timed']).items():
        for repeat, key, label in _schedule(list(positions), repeats):
            _trial(output, plan, positions[key], label, budget, 'protocol', repeat)
            count += 1
        print(f'{budget}: {count}', flush=True)
    _assert_environment(_environment())
    _write(output / 'micro.json', speed_1_micro.run(cast(dict[str, object], plan['micro'])))
    final = _sources()
    if final != sources:
        raise ValueError('source_changed')
    _write(
        output / 'completed.json',
        {'trials': count, 'source_hashes': final, 'environment': _environment()},
    )
    print(f'completed: {count}', flush=True)


def main() -> None:
    """リポジトリルートから新規の証拠ディレクトリを指定する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    _run(args.output.resolve())


if __name__ == '__main__':
    main()
