"""Speed-1の原証拠を照合し、時間・呼び出し・記憶量を集計する。"""

from __future__ import annotations

import argparse
import json
import pstats
from pathlib import Path
from statistics import mean, median
from typing import Protocol, TypedDict, cast

from harness import referee
from tools import speed_1

_Function = tuple[str, int, str]
_Calls = dict[_Function, tuple[int, int, float, float]]


class _Stats(Protocol):
    """pstatsの集計に使う自己時間・呼び出し元の実データ。"""

    stats: dict[_Function, tuple[int, int, float, float, _Calls]]
    total_tt: float


class _Result(TypedDict):
    """探索の比較に使う公開結果。"""

    move: list[int] | None
    value: float | None
    completed_depth: int
    nodes: int
    stop_reason: str


class _Search(TypedDict):
    """子プロセスが探索呼び出しの前後で記録する値。"""

    result: _Result
    iterations: list[dict[str, object]]
    start_ns: int
    end_ns: int
    elapsed_ns: int
    cpu_ns: int
    gc_collections: list[int]
    tt: dict[str, int]
    ordering: dict[str, int]
    hash_move: dict[str, int]
    traced_peak_bytes: int


class _ChildCommand(TypedDict):
    """既存の処理を通った子側コマンドの時刻。"""

    command: list[str]
    received_ns: int
    dispatch_end_ns: int
    update_times: list[int] | None


class _Child(TypedDict):
    """子プロセス終了時の証拠。"""

    entry_ns: int
    imported_ns: int
    ready_ns: int
    search: _Search
    peak_working_set_bytes: int | None
    commands: list[_ChildCommand]


def _json(path: Path) -> object:
    """証拠をUTF-8として読み取る。"""
    return json.loads(path.read_text(encoding='utf-8'))


def _profile(paths: list[Path]) -> dict[str, object]:
    """重複を含まない自己時間と、合法手などの直近呼び出し元別内訳を返す。"""
    stats = cast(_Stats, pstats.Stats(*(str(path) for path in paths)))
    keys = (
        'legal_mask',
        'legal_moves_from_mask',
        '_flips',
        '_check',
        '_features',
        '_weighted',
        '_stable_edges',
        '_neighbors',
        'play',
        '_visit',
        '_child_snapshot',
        '_board_metric_for',
        'probe',
        'store',
        'move_for',
    )

    def name(key: _Function) -> str:
        """関数をファイル名・定義行・関数名で識別する。"""
        file, line, function = key
        return f'{Path(file).name}:{line}:{function}'

    routines = []
    edges = []
    for key, (primitive, calls, self_s, cumulative, callers) in stats.stats.items():
        routines.append(
            dict(
                function=name(key),
                calls=calls,
                primitive=primitive,
                self_s=self_s,
                cumulative_s=cumulative,
            )
        )
        if key[2] in keys:
            for source, (calls, _, self_s, cumulative) in callers.items():
                edges.append(
                    dict(
                        callee=name(key),
                        caller=name(source),
                        calls=calls,
                        self_s=self_s,
                        inclusive_s=cumulative,
                    )
                )
    return dict(
        total_s=stats.total_tt,
        routines=sorted(routines, key=lambda item: float(str(item['self_s'])), reverse=True),
        edges=sorted(edges, key=lambda item: float(str(item['self_s'])), reverse=True),
    )


def summarize(root: Path) -> dict[str, object]:
    """登録との一致、着手、深さ、計測区間を照合してから結果を返す。"""
    plan, positions = speed_1._load()
    launch = cast(dict[str, object], _json(root / 'launch.json'))
    end = cast(dict[str, object], _json(root / 'completed.json'))
    if launch['registered'] != plan or launch['source_hashes'] != end['source_hashes']:
        raise ValueError('registration_or_source_mismatch')
    if launch['source_hashes'] != speed_1._sources():
        raise ValueError('current_source_mismatch')
    expected: list[tuple[str, str, int, str, str]] = []
    for mode, repeats in cast(dict[str, int], plan['fixed']).items():
        expected.extend(
            ('fixed6.5', mode, *trial) for trial in speed_1._schedule(list(positions), repeats)
        )
    for budget, repeats in cast(dict[str, int], plan['timed']).items():
        expected.extend(
            (budget, 'protocol', *trial) for trial in speed_1._schedule(list(positions), repeats)
        )
    if end['trials'] != len(expected) or len(list(root.glob('*.receipt.json'))) != len(expected):
        raise ValueError('trial_count_mismatch')
    profiles: dict[str, list[Path]] = {'A': [], 'B': []}
    samples = []
    fixed_signatures: dict[str, list[tuple[object, object, object]]] = {}
    for budget, mode, repeat, key, label in expected:
        stem = root / f'{budget}-{mode}-{repeat}-{key}-{label}'
        # 予算に小数点を含むので、ここでは末尾に拡張子を足す。
        path = Path(str(stem) + '.json')
        request = cast(dict[str, object], _json(path))
        receipt = cast(dict[str, object], _json(path.with_suffix('.receipt.json')))
        child = cast(_Child, _json(path.with_suffix('.result.json')))
        position = positions[key]
        turn = position['to_move']
        rows = tuple(position['board'])
        legal = referee.legal_moves(rows, turn)
        conditions = cast(dict[str, dict[str, object]], plan['conditions'])
        tt = dict(cast(dict[str, object], plan['tt_common']), **conditions[label])
        if request != dict(
            position=key,
            rows=list(rows),
            turn=turn,
            condition=label,
            budget=budget,
            mode=mode,
            repeat=repeat,
            tt=tt,
        ):
            raise ValueError(f'request_mismatch: {stem.name}')
        if receipt['exit_code'] != 0 or 'error' in receipt:
            raise ValueError(f'failed_trial: {stem.name}')
        for point in ('before', 'after'):
            state = cast(dict[str, object], receipt[point])
            power = cast(dict[str, object], state['power'])
            if power['source'] != 'ac':
                raise ValueError(f'non_ac_trial: {stem.name}')
        search = child['search']
        sample: dict[str, object] = {
            'mode': mode,
            'budget': budget,
            'repeat': repeat,
            'id': key,
            'condition': label,
            'legal_count': len(legal),
            'empties': sum(row.count('E') for row in rows),
            'peak_working_set_bytes': child['peak_working_set_bytes'],
        }
        if legal or mode != 'protocol':
            move = search['result']['move']
            if (
                (not legal and move is not None)
                or (legal and (move is None or tuple(move) not in legal))
                or search['hash_move']['illegal']
            ):
                raise ValueError(f'illegal_search: {stem.name}')
            result = search['result']
            if mode != 'protocol':
                depth = 6 if legal else 0
                completed = result['completed_depth']
                if completed != depth and mode != 'memory':
                    raise ValueError(f'incomplete_fixed_depth: {stem.name}')
                done = [step for step in search['iterations'] if step['completed']]
                if completed != len(done) or completed > depth:
                    raise ValueError(f'iteration_count_mismatch: {stem.name}')
                signature = [(step['move'], step['value'], step['depth']) for step in done]
                expected_signature = fixed_signatures.setdefault(key, signature)
                if signature != expected_signature[:completed]:
                    raise ValueError(f'fixed_result_mismatch: {stem.name}')
                sample['fixed_complete'] = completed == depth
            sample.update(
                nodes=result['nodes'],
                depth=result['completed_depth'],
                reason=result['stop_reason'],
                search_ns=search['elapsed_ns'],
                cpu_ns=search['cpu_ns'],
                gc=search['gc_collections'],
                tt=search['tt'],
                ordering=search['ordering'],
                hash_move=search['hash_move'],
            )
        if mode == 'profile':
            profiles[label].append(path.with_suffix('.pstats'))
        if mode == 'memory':
            sample['traced_peak_bytes'] = search['traced_peak_bytes']
        if mode == 'protocol':
            parent_cmds = cast(list[dict[str, object]], receipt['commands'])
            lifecycle = cast(dict[str, int], receipt['lifecycle'])
            if receipt['stderr_tail']:
                raise ValueError(f'protocol_stderr: {stem.name}')
            sample.update(
                startup_ns=lifecycle['startup_end_ns'] - lifecycle['spawn_before_ns'],
                popen_ns=lifecycle['popen_return_ns'] - lifecycle['spawn_before_ns'],
                spawn_to_entry_ns=child['entry_ns'] - lifecycle['spawn_before_ns'],
                engine_import_ns=child['imported_ns'] - child['entry_ns'],
                initialization_ns=child['ready_ns'] - child['imported_ns'],
            )
            if (
                len(parent_cmds) != len(child['commands']) + 1
                or parent_cmds[-1]['command'] != 'quit'
            ):
                raise ValueError(f'length_mismatch: {stem.name}')
            for parent, command in zip(parent_cmds[:-1], child['commands'], strict=True):
                if parent['command'] != ' '.join(command['command']):
                    raise ValueError(f'command_mismatch: {stem.name}')
                name = command['command'][0]
                received = command['received_ns']
                start = cast(int, parent['send_start_ns'])
                read = cast(int, parent['response_read_end_ns'])
                if not start <= received <= read:
                    raise ValueError(f'clock_boundary: {stem.name}')
                sample[name + '_external_ns'] = parent['external_response_ns']
                update = command['update_times']
                if update is not None:
                    sample[name + '_update_ns'] = update[1] - update[0]
                if name == 'genmove':
                    if (
                        update is None
                        or not received
                        <= search['start_ns']
                        <= search['end_ns']
                        <= update[0]
                        <= update[1]
                        <= read
                    ):
                        raise ValueError(f'search_boundary: {stem.name}')
                    sample.update(
                        genmove_send_ns=received - start,
                        genmove_pre_search_ns=search['start_ns'] - received,
                        genmove_after_search_ns=update[0] - search['end_ns'],
                        genmove_return_ns=read - update[1],
                    )
            if ('genmove_external_ns' in sample) != bool(legal):
                raise ValueError(f'pass_protocol_mismatch: {stem.name}')
        else:
            if path.with_suffix('.stdout').read_bytes() or path.with_suffix('.stderr').read_bytes():
                raise ValueError(f'worker_extra_output: {stem.name}')
            sample['process_wall_ns'] = receipt['process_wall_ns']
        before = cast(dict[str, list[int]], receipt['before'])['cpu_ticks']
        after = cast(dict[str, list[int]], receipt['after'])['cpu_ticks']
        if after[1] > before[1]:
            sample['cpu_load'] = 1 - (after[0] - before[0]) / (after[1] - before[1])
        samples.append(sample)

    fixed = {}
    for label in profiles:
        plain = [item for item in samples if item['condition'] == label and item['mode'] == 'plain']
        medians = {
            key: median(cast(int, row['search_ns']) for row in plain if row['id'] == key)
            for key in positions
        }
        fixed[label] = dict(
            by_position_ns=medians,
            total_ns=sum(medians.values()),
            nodes=sum(cast(int, row['nodes']) for row in plain)
            // cast(dict[str, int], plan['fixed'])['plain'],
            process_minus_search_mean_ns=mean(
                cast(int, row['process_wall_ns']) - cast(int, row['search_ns']) for row in plain
            ),
        )
    return dict(
        trials=len(samples),
        fixed=fixed,
        samples=samples,
        profiles={label: _profile(paths) for label, paths in profiles.items()},
        micro=_json(root / 'micro.json'),
    )


def main() -> None:
    """検証後の集計を指定ファイルに新規保存する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('summary', type=Path)
    args = parser.parse_args()
    summary = summarize(args.root)
    speed_1._write(args.summary, summary)
    print(f'verified trials: {summary["trials"]}')


if __name__ == '__main__':
    main()
