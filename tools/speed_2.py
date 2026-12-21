"""Speed-2の登録済み候補を対で測定し、結果と再開位置を保存する。"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import tarfile
from pathlib import Path
from typing import Iterator, cast
from unittest.mock import patch

from harness import referee
from tools import search_quality, speed_1, speed_1_summary, tt_1
from tools.development_pairs import _inventory, _lease
from tools.phase7_longrun_os import child

_PLAN = Path('configs/speed_2/20261219-02.json')
_WORKER = Path('tools/speed_2_worker.py')
_S1_ARCHIVE = Path('docs/reports/speed_1/evidence.tar.gz')
_TT_ARCHIVE = Path('docs/reports/tt_3/evidence.tar.gz')
_DEV_REFERENCES = Path(
    '../main-integration/evaluation_results/search-quality/20261215-01/development'
)
Raw = dict[str, object]


def _read(path: Path) -> Raw:
    """異なる型のJSONを試行記録へ混ぜない。"""
    result = json.loads(path.read_bytes())
    if not isinstance(result, dict):
        raise ValueError(f'record_required: {path}')
    return cast(Raw, result)


def _ordered(ids: list[str], repeats: int) -> Iterator[tuple[str, int, tuple[str, str]]]:
    """位置の順番を回転し、各位置で基準と候補が同数先行するようにする。"""
    for repeat in range(repeats):
        offset = repeat % len(ids)
        for key in ids[offset:] + ids[:offset]:
            order = ('ref', 'new') if (ids.index(key) + repeat) % 2 == 0 else ('new', 'ref')
            yield key, repeat, order


def _result(path: Path, label: str) -> Raw:
    """完了済みペアの1条件の子側記録を返す。"""
    (file,) = path.glob(f'*-{label}.result.json')
    return _read(file)


def _search(r: Raw) -> Raw:
    """探索値・診断の区画を返す。"""
    return cast(Raw, r['search'])


def _signature(r: Raw) -> Raw:
    """時間の影響を受けない探索木の指標と各反復の出力を返す。"""
    s = _search(r)
    result = cast(Raw, s['result'])
    return {
        'result': {
            key: result[key]
            for key in ('move', 'value', 'completed_depth', 'nodes', 'leaves', 'passes', 'cutoffs')
        },
        'iterations': [
            {k: row[k] for k in ('depth', 'completed', 'nodes', 'leaves', 'value', 'move')}
            for row in cast(list[Raw], s['iterations'])
        ],
    }


def _value_signature(signature: Raw) -> list[tuple[object, ...]]:
    """異なるハッシュ設定の記録は着手・値・完了状態で照合する。"""
    return [
        (row['depth'], row['completed'], row['move'], row['value'])
        for row in cast(list[Raw], signature['iterations'])
    ]


def _pair(
    folder: Path,
    position: speed_1._Position,
    base: Raw,
    common: Raw,
    option: str,
    order: tuple[str, str],
    budget: str,
    mode: str,
    repeat: int,
) -> Path:
    """同一局面の連続2試行を保存する。中断したペアは次のattemptに分ける。"""
    folder.mkdir(parents=True, exist_ok=True)
    for prior in sorted(folder.glob('try-*')):
        done = prior / 'complete.json'
        if done.is_file():
            if _read(done).get('files') != _inventory(prior):
                raise ValueError(f'completed_pair_changed: {prior}')
            return prior
    attempt = folder / f'try-{len(list(folder.glob("try-*"))):02d}'
    attempt.mkdir()
    plan = {
        'tt_common': common,
        'conditions': {
            'ref': dict(base, speed_option='baseline'),
            'new': dict(base, speed_option=option),
        },
    }
    for label in order:
        speed_1._trial(attempt, plan, position, label, budget, mode, repeat)
    stdout = [r for r in attempt.glob('*.receipt.json')]
    if len(stdout) != 2:
        raise ValueError(f'incomplete_pair: {attempt}')
    speed_1._write(attempt / 'complete.json', {'order': order, 'files': _inventory(attempt)})
    return attempt


def _paired_median(
    values: dict[str, list[tuple[int, int]]],
    ids: list[str],
    seed: int,
    repeats: int,
) -> Raw:
    """同じ局面の反復中央値を単位に、比と区間を推定する。"""
    ratios = {key: statistics.median(other / ref for ref, other in values[key]) for key in ids}
    observations = list(ratios.values())
    rng = random.Random(seed)
    draws = sorted(
        statistics.median(rng.choices(observations, k=len(observations))) for _ in range(repeats)
    )
    return {
        'median_ratio': statistics.median(observations),
        'ratio_by_position': ratios,
        'ci95': [draws[repeats // 40], draws[repeats - repeats // 40 - 1]],
    }


def _fixed(
    output: Path,
    stage: str,
    option: str,
    label: str,
    ids: list[str],
    repeats: int,
    positions: dict[str, speed_1._Position],
    base: Raw,
    common: Raw,
    plan: Raw,
    historical: dict[tuple[str, str], Raw],
    *,
    diagnostics: bool = False,
) -> Raw:
    """固定D1〜D6の同値性と、別取得の時間・診断を集計する。"""
    times: dict[str, list[tuple[int, int]]] = {key: [] for key in ids}
    peak = {'ref': 0, 'new': 0}
    rows: list[Raw] = []
    for key, repeat, order in _ordered(ids, repeats):
        board = positions[key]
        legal = referee.legal_moves(tuple(board['board']), board['to_move'])
        mode = 'tt_profile' if diagnostics else 'plain'
        path = _pair(
            output / stage / option / label / f'{key}-{repeat}',
            board,
            base,
            common,
            option,
            order,
            'fixed6.5',
            mode,
            repeat,
        )
        original, candidate = (_result(path, x) for x in ('ref', 'new'))
        orig_sig = _signature(original)
        required = 6 if legal else 0
        if (
            orig_sig != _signature(candidate)
            or cast(Raw, orig_sig['result'])['completed_depth'] != required
            or (key, label) in historical
            and (
                orig_sig != historical[key, label]
                if label == 'A'
                else _value_signature(orig_sig) != _value_signature(historical[key, label])
            )
        ):
            raise CorrectnessError(f'fixed_mismatch: {path}')
        for name, result in [('ref', original), ('new', candidate)]:
            move = cast(Raw, _search(result)['result'])['move']
            if legal and (not isinstance(move, list) or tuple(move) not in legal):
                raise CorrectnessError(f'illegal_move:{path}')
            if cast(Raw, _search(result)['hash_move'])['illegal'] or (
                not legal and move is not None
            ):
                raise CorrectnessError(f'illegal_pass_or_hash_move:{path}')
            measurement = result['peak_working_set_bytes']
            if isinstance(measurement, int):
                peak[name] = max(peak[name], measurement)
        a, b = [int(str(_search(r)['elapsed_ns'])) for r in (original, candidate)]
        times[key].append((a, b))
        if diagnostics:
            routines: dict[str, Raw] = {}
            for name in ('ref', 'new'):
                profiles = list(path.glob(f'*-{name}.pstats'))
                stats = cast(list[Raw], speed_1_summary._profile(profiles)['routines'])
                chosen = [
                    item
                    for item in stats
                    if str(item['function']).split(':')[-1]
                    in (
                        'legal_mask',
                        'legal_moves_from_mask',
                        '_play_known_coordinate',
                        'play',
                        '_move_bit',
                        '_flips',
                        '_mobility_value',
                        '_mobility_value_from_mask',
                        '_mobility_value_unrolled',
                        '_features',
                        '_weighted',
                    )
                ]
                d = _search(_result(path, name))
                routines[name] = dict(calls=chosen, tt=d['tt'], ordering=d['ordering'])
            rows.append({'id': key, **routines})
    if diagnostics:
        return {'trials': len(ids) * repeats * 2, 'rows': rows, 'peak': peak}
    eligible = [key for key in ids if sum(r.count('E') for r in positions[key]['board']) >= 12]
    boot = cast(dict[str, int], plan['bootstrap'])
    summary = _paired_median(times, eligible, boot['seed'], boot['repeats'])
    non_overlap = [key for key in eligible if key not in cast(list[str], plan['screen_ids'])]
    if non_overlap:
        summary['non_overlap'] = _paired_median(times, non_overlap, boot['seed'], boot['repeats'])
    summary.update(peak=peak, trials=len(ids) * repeats * 2, times=times, counted_ids=eligible)
    return summary


class CorrectnessError(ValueError):
    """同値性または独立oracle照合に失敗した研究候補を表す。"""


def _load_assets(
    output: Path,
    plan: Raw,
    positions: dict[str, speed_1._Position],
) -> tuple[dict[tuple[str, str], Raw], dict[str, Raw], dict[str, Raw]]:
    """旧探索の署名・保存済み開発用参照・独立oracleを読み取り専用で取得する。"""
    historical: dict[tuple[str, str], Raw] = {}
    with tarfile.open(_S1_ARCHIVE) as archive:
        for key in cast(list[str], plan['screen_ids']):
            for label in 'AB':
                prefix = 'evaluation_results/speed-1/20261219-01/fixed6.5-plain-0'
                source = archive.extractfile(f'{prefix}-{key}-{label}.result.json')
                assert source is not None
                historical[key, label] = _signature(json.load(source))
    references: dict[str, Raw] = {}
    store = output / 'refs'
    store.mkdir(exist_ok=True)
    for key, digest in cast(dict[str, str], plan['reference_sha256']).items():
        target = store / f'{key}.json'
        if not target.exists():
            source_path = _DEV_REFERENCES / target.name
            if speed_1._hash(source_path) != digest:
                raise ValueError(f'reference_source_changed: {key}')
            with target.open('xb') as out:
                out.write(source_path.read_bytes())
        if speed_1._hash(target) != digest:
            raise ValueError(f'reference_changed: {key}')
        doc = _read(target)
        row = cast(Raw, doc['row'])
        if row['split'] != 'development' or doc['sha256'] != search_quality._row_digest(row):
            raise ValueError(f'invalid_development_reference: {key}')
        references[key] = row
    oracles: dict[str, Raw] = {}
    for key in cast(list[str], plan['critical_ids']):
        row = references[key]
        if row['exact_status'] != 'oracle_agrees':
            raise ValueError(f'no_critical_oracle: {key}')
        oracles[key] = cast(Raw, row['exact'])
    with tarfile.open(_TT_ARCHIVE) as archive:
        files = [
            x
            for x in archive.getnames()
            if '/endgame/endgame-oracle/' in x
            and x.endswith('.json')
            and not x.endswith('/summary.json')
        ]
        for name in files:
            source = archive.extractfile(name)
            assert source is not None
            doc = json.load(source)
            fixture = doc['fixture']
            key = str(fixture['id'])
            if key not in positions:
                positions[key] = cast(speed_1._Position, fixture)
            oracles[key] = cast(Raw, doc['oracle']['result'])
    return historical, references, oracles


def _oracle(
    output: Path,
    option: str,
    label: str,
    config: Raw,
    common: Raw,
    positions: dict[str, speed_1._Position],
    oracles: dict[str, Raw],
) -> int:
    """同値の局面でも保存済み独立oracleの最善手集合と石差を照合する。"""
    for key, expected in oracles.items():
        position = positions[key]
        budget = 'fixed6.5' if sum(row.count('E') for row in position['board']) <= 6 else 'time9.0'
        path = _pair(
            output / 'a-oracle' / option / label / key,
            position,
            config,
            common,
            option,
            ('ref', 'new'),
            budget,
            'plain',
            0,
        )
        for label_result in ('ref', 'new'):
            data = _search(_result(path, label_result))
            result = cast(Raw, data['result'])
            move = cast(list[int], result['move'])
            if (
                move is None
                or ' '.join(map(str, move)) not in cast(list[str], expected['optimal_moves'])
                or result['value'] != tt_1._terminal_value(int(str(expected['margin'])))
                or cast(Raw, data['hash_move'])['illegal']
                or result['stop_reason'] not in ('max_depth_completed', 'terminal_depth_completed')
            ):
                raise CorrectnessError(f'oracle_mismatch: {path} {label_result} {result}')
    return 2 * len(oracles)


def _response(path: Path, label: str, reference: Raw | None, target: int) -> Raw:
    """親の通信時刻と子の探索・参照の記録を突き合わせる。"""
    result = _result(path, label)
    (file,) = path.glob(f'*-{label}.receipt.json')
    parent = _read(file)
    responses = cast(list[Raw], parent['commands'])
    life = cast(dict[str, int], parent['lifecycle'])
    startup = life['startup_end_ns'] - life['spawn_before_ns']
    s = _search(result)
    peak = int(str(result['peak_working_set_bytes']))
    if startup > 10_000_000_000 or peak >= 2_000_000_000 or parent['exit_code'] != 0:
        raise CorrectnessError(f'protocol_startup_memory_or_exit: {path}')
    commands = [row for row in responses if str(row['command']).startswith('genmove ')]
    routine = [
        int(str(row['external_response_ns']))
        for row in responses[1:]
        if row['command'] != 'quit' and not str(row['command']).startswith('genmove ')
    ]
    if any(ns > 1_000_000_000 for ns in routine):
        raise CorrectnessError(f'protocol_normal_timeout: {path}')
    scores: Raw = dict(startup_ns=startup, peak=peak, routine_ns=max(routine, default=0))
    if not commands:
        if s:
            raise CorrectnessError(f'pass_search: {path}')
        return scores
    (genmove,) = commands
    external = int(str(genmove['external_response_ns']))
    if external > target:
        raise CorrectnessError(f'protocol_genmove_target: {path} {external}')
    search = cast(Raw, s['result'])
    if cast(Raw, s['hash_move'])['illegal']:
        raise CorrectnessError(f'illegal_hash_move: {path}')
    move_text = ' '.join(map(str, cast(list[int], search['move'])))
    if genmove['response'] != [move_text]:
        raise CorrectnessError(f'protocol_search_result_mismatch: {path}')
    stopped = search['stop_requested_ns']
    scores.update(
        external_ns=external,
        search_ns=s['elapsed_ns'],
        depth=search['completed_depth'],
        max_internal_ns=6_500_000_000 if target == 7_000_000_000 else 9_000_000_000,
        nodes=search['nodes'],
        exact=search['stop_reason'] == 'terminal_depth_completed',
        delay_ns=(
            int(str(stopped)) - int(str(search['stop_deadline_ns']))
            if stopped is not None
            else None
        ),
        unwind_ns=(int(str(s['end_ns'])) - int(str(stopped)) if stopped is not None else None),
    )
    if reference is not None and reference.get('stratum') == 'early_mid':
        fixed = cast(list[object], reference['fixed_root_values'])
        values = search_quality._depth_values(fixed, 8)
        if len(values) == len(fixed) and move_text in values:
            scores['d8_regret'] = max(values.values()) - values[move_text]
    return scores


def _sources() -> dict[str, str]:
    """計測基盤と候補、登録、参照アーカイブに実バイト列のハッシュを付ける。"""
    result = speed_1._sources()
    result['tools/speed_1_worker.py'] = speed_1._hash(Path('tools/speed_1_worker.py'))
    result.update(
        {
            p.as_posix(): speed_1._hash(p)
            for p in (_PLAN, _WORKER, Path('tools/speed_2.py'), _S1_ARCHIVE, _TT_ARCHIVE)
        }
    )
    return result


def _run(output: Path) -> None:
    """単独候補を段階別に判定し、完了したペアから再開できるようにする。"""
    seed = str(_read(_PLAN)['python_hash_seed'])
    with (
        _lease(output / 'run.lock'),
        patch.object(speed_1, '_WORKER', _WORKER),
        patch.dict(os.environ, {'PYTHONHASHSEED': seed}),
    ):
        _execute(output)


def _execute(output: Path) -> None:
    """A〜Dを実行して既登録の判定に必要な全指標を保存する。"""
    plan = _read(_PLAN)
    speed_1._assert_registered_agents(plan)
    source = _sources()
    registration = output / 'registration.json'
    if not registration.is_file():
        speed_1._write(registration, dict(plan=plan, sources=source))
    elif _read(registration) != dict(plan=plan, sources=source):
        raise ValueError('resume_requires_same_source')
    env = speed_1._environment()
    speed_1._assert_environment(env)
    count = len(list(output.glob('session-*.json')))
    speed_1._write(
        output / f'session-{count:03d}.json',
        dict(pid=os.getpid(), argv=sys.argv, python=sys.version, environment=env),
    )
    population = _read(Path(str(plan['population'])))
    if speed_1._hash(Path(str(plan['population']))) != plan['population_sha256']:
        raise ValueError('invalid_population')
    positions = {
        row['id']: row
        for row in cast(list[speed_1._Position], population['positions'])
        if row['split'] == 'development'
    }
    history, references, oracles = _load_assets(output, plan, positions)
    configs = cast(dict[str, Raw], plan['conditions'])
    common = cast(Raw, plan['tt_common'])
    repeats = cast(dict[str, int], plan['repeats'])
    ids = cast(list[str], plan['screen_ids'])
    for name, option in cast(dict[str, str], plan['candidates']).items():
        target = output / f'{name}.json'
        if target.is_file():
            continue
        group: Raw = {'candidate': name, 'option': option}
        try:
            first = {
                label: _fixed(
                    output, 'a', option, label, ids, 1, positions, config, common, plan, history
                )
                for label, config in configs.items()
            }
            group['a'] = first
            group['oracle_trials'] = sum(
                _oracle(output, option, label, config, common, positions, oracles)
                for label, config in configs.items()
            )
            print(f'{name}: A and oracle complete', flush=True)
            screen = {
                label: _fixed(
                    output,
                    'b',
                    option,
                    label,
                    ids,
                    repeats['screen'],
                    positions,
                    config,
                    common,
                    plan,
                    history,
                )
                for label, config in configs.items()
            }
            group['screen'] = screen
            print(f'{name}: B complete', flush=True)
            group['diagnostics'] = {
                label: _fixed(
                    output,
                    'diag',
                    option,
                    label,
                    cast(list[str], plan['diagnostic_ids']),
                    repeats['diagnostics'],
                    positions,
                    config,
                    common,
                    plan,
                    history,
                    diagnostics=True,
                )
                for label, config in configs.items()
            }
            ratios = [float(str(row['median_ratio'])) for row in screen.values()]
            if max(ratios) >= 1 or min(ratios) > 0.95:
                group['decision'] = 'screen_fail'
            else:
                confirm = {
                    f'{label}-{split}': _fixed(
                        output,
                        'c-' + split,
                        option,
                        label,
                        cast(list[str], plan[split + '_ids']),
                        repeats['confirm'],
                        positions,
                        config,
                        common,
                        plan,
                        history,
                    )
                    for label, config in configs.items()
                    for split in ('main', 'validation')
                }
                group['confirm'] = confirm
                print(f'{name}: C complete', flush=True)
                if not all(
                    float(str(row['median_ratio'])) <= 0.95
                    and cast(list[float], row['ci95'])[1] < 1
                    and float(str(cast(Raw, row['non_overlap'])['median_ratio'])) < 1
                    for row in confirm.values()
                ):
                    group['decision'] = 'confirm_fail'
                else:
                    timed: dict[str, list[Raw]] = {}
                    for label, config in configs.items():
                        for budget, limit in [
                            ('time6.5', 7_000_000_000),
                            ('time9.0', 9_500_000_000),
                        ]:
                            for key, repeat, order in _ordered(
                                cast(list[str], plan['timed_ids']), repeats['protocol']
                            ):
                                path = _pair(
                                    output / 'd' / option / label / f'{budget}-{key}-{repeat}',
                                    positions[key],
                                    config,
                                    common,
                                    option,
                                    order,
                                    budget,
                                    'protocol',
                                    repeat,
                                )
                                for side in ('ref', 'new'):
                                    row = _response(path, side, references.get(key), limit)
                                    timed.setdefault(f'{label}-{budget}-{side}', []).append(
                                        dict(id=key, repeat=repeat, **row)
                                    )
                    group['timed'] = timed
                    group['decision'] = 'advance'
        except CorrectnessError as error:
            group.update(decision='correctness_or_safety_fail', error=str(error))
        if _sources() != source:
            raise ValueError('source_changed')
        speed_1._write(target, group)
        print(f'{name}: {group["decision"]}', flush=True)
    results = [_read(output / f'{name}.json') for name in cast(dict[str, str], plan['candidates'])]
    if not (output / 'completed.json').exists():
        speed_1._write(output / 'completed.json', dict(sources=source, candidates=results))
    print('completed', flush=True)


def main() -> None:
    """同じ出力先で実行を再開するか、既存Windows起動APIで切り離す。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--detach', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.detach:
        count = len(list(output.glob('process-*.log')))
        process = child(
            [sys.executable, '-B', '-m', 'tools.speed_2', str(output)],
            Path.cwd(),
            output / f'process-{count:03d}.log',
            detached=True,
        )
        print(process.pid)
    else:
        _run(output)


if __name__ == '__main__':
    main()
