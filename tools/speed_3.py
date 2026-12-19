"""Speed-3の単独・組み合わせ・除去・実通信比較を事前登録条件で実行する。"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics
import sys
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import cast
from unittest.mock import patch

from harness import referee
from tools import search_quality, speed_1, speed_1_summary, tt_1
from tools.development_pairs import _inventory, _lease
from tools.phase7_longrun_os import child

_PLAN = Path('configs/speed_3/20261219-01.json')
_WORKER = Path('tools/speed_3_worker.py')
_S2_ARCHIVE = Path('docs/reports/speed_2/evidence.tar.gz')
_TT_ARCHIVE = Path('docs/reports/tt_3/evidence.tar.gz')
_DEV_REFERENCES = Path(
    '../main-integration/evaluation_results/search-quality/20261215-01/development'
)
Raw = dict[str, object]


def _read(path: Path) -> Raw:
    """保存済みJSONを辞書として読み、形式不正を拒否する。"""
    result = json.loads(path.read_bytes())
    if not isinstance(result, dict):
        raise ValueError(f'record_required: {path}')
    return cast(Raw, result)


def _ordered(ids: list[str], repeats: int) -> Iterator[tuple[str, int, tuple[str, str]]]:
    """局面ごとに基準と候補の先後を交互にし、反復で先頭をずらす。"""
    for repeat in range(repeats):
        offset = repeat % len(ids)
        for key in ids[offset:] + ids[:offset]:
            order = ('ref', 'new') if (ids.index(key) + repeat) % 2 == 0 else ('new', 'ref')
            yield key, repeat, order


def _result(path: Path, label: str) -> Raw:
    """完了ペアから指定側の結果JSONを読む。"""
    (file,) = path.glob(f'*-{label}.result.json')
    return _read(file)


def _search(result: Raw) -> Raw:
    """結果レコードの探索部分を返す。"""
    return cast(Raw, result['search'])


def _signature(result: Raw) -> Raw:
    """探索木一致確認に使う結果と反復の署名を返す。"""
    search = _search(result)
    outcome = cast(Raw, search['result'])
    return {
        'result': {
            key: outcome[key]
            for key in ('move', 'value', 'completed_depth', 'nodes', 'leaves', 'passes', 'cutoffs')
        },
        'iterations': [
            {key: row[key] for key in ('depth', 'completed', 'nodes', 'leaves', 'value', 'move')}
            for row in cast(list[Raw], search['iterations'])
        ],
    }


def _value_signature(signature: Raw) -> list[tuple[object, ...]]:
    """反復ごとの深さ・完了・着手・評価値だけを取り出す。"""
    return [
        (row['depth'], row['completed'], row['move'], row['value'])
        for row in cast(list[Raw], signature['iterations'])
    ]


def _option_key(options: list[str]) -> str:
    """候補の組から証拠ディレクトリ用の安定した名前を作る。"""
    return '__'.join(options) if options else 'baseline'


def _canonical(options: list[str]) -> list[str]:
    """timed_searchと同じ候補順へ正規化する。"""
    order = (
        'share_leaf_mask',
        'skip_leaf_coordinates',
        'reuse_pass_moves',
        'known_coordinate',
        'unroll_w0_sum',
    )
    unknown = [item for item in options if item not in order]
    if unknown or len(set(options)) != len(options):
        raise ValueError(f'invalid_options: {options}')
    return [item for item in order if item in options]


def _new_conditions(base: Raw, options: list[str]) -> Raw:
    """候補の数に応じて後方互換の単独APIまたは複数指定APIを選ぶ。"""
    if not options:
        return dict(base, speed_option='baseline')
    if len(options) == 1:
        return dict(base, speed_option=options[0])
    return dict(base, speed_options=list(options))


def _pair(
    folder: Path,
    position: speed_1._Position,
    base: Raw,
    common: Raw,
    options: list[str],
    order: tuple[str, str],
    budget: str,
    mode: str,
    repeat: int,
) -> Path:
    """同一局面の基準・候補ペアを保存し、完了済みペアは再利用する。"""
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
            'new': _new_conditions(base, options),
        },
    }
    for label in order:
        speed_1._trial(attempt, plan, position, label, budget, mode, repeat)
    receipts = list(attempt.glob('*.receipt.json'))
    if len(receipts) != 2:
        raise ValueError(f'incomplete_pair: {attempt}')
    speed_1._write(attempt / 'complete.json', {'order': order, 'files': _inventory(attempt)})
    return attempt


def _paired_median(
    values: dict[str, list[tuple[int, int]]],
    ids: list[str],
    seed: int,
    repeats: int,
) -> Raw:
    """局面ごとの反復中央比を単位に、中央値とブートストラップ区間を返す。"""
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


def _position_analysis(
    times: dict[str, list[tuple[int, int]]],
    positions: dict[str, speed_1._Position],
) -> dict[str, Raw]:
    """局面ごとの比率・方向・空き数・終盤区分を保存する。"""
    result: dict[str, Raw] = {}
    for key, pairs in times.items():
        ratio = statistics.median(other / ref for ref, other in pairs)
        ref_median = statistics.median(ref for ref, _ in pairs)
        new_median = statistics.median(other for _, other in pairs)
        empties = sum(row.count('E') for row in positions[key]['board'])
        result[key] = {
            'ratio': ratio,
            'ref_median_ns': ref_median,
            'new_median_ns': new_median,
            'improvement_pct': (1.0 - ratio) * 100.0,
            'direction': 'faster' if ratio < 1.0 else 'slower' if ratio > 1.0 else 'equal',
            'empties': empties,
            'endgame': empties <= 6,
        }
    return result


def _fixed(
    output: Path,
    stage: str,
    options: list[str],
    label: str,
    ids: list[str],
    repeats: int,
    positions: dict[str, speed_1._Position],
    base: Raw,
    common: Raw,
    plan: Raw,
    *,
    diagnostics: bool = False,
) -> Raw:
    """固定D1〜D6の同値性を確認し、時間と局面別の探索結果を集計する。"""
    times: dict[str, list[tuple[int, int]]] = {key: [] for key in ids}
    peak = {'ref': 0, 'new': 0}
    rows: list[Raw] = []
    passes: dict[str, Raw] = {
        key: {
            'passes_ref': [],
            'passes_new': [],
            'moves_ref': [],
            'moves_new': [],
            'stop_reasons_ref': [],
            'stop_reasons_new': [],
        }
        for key in ids
    }
    key_name = _option_key(options)
    for key, repeat, order in _ordered(ids, repeats):
        board = positions[key]
        legal = referee.legal_moves(tuple(board['board']), board['to_move'])
        mode = 'tt_profile' if diagnostics else 'plain'
        path = _pair(
            output / stage / key_name / label / f'{key}-{repeat}',
            board,
            base,
            common,
            options,
            order,
            'fixed6.5',
            mode,
            repeat,
        )
        original, candidate = (_result(path, side) for side in ('ref', 'new'))
        orig_sig = _signature(original)
        cand_sig = _signature(candidate)
        required = 6 if legal else 0
        if orig_sig != cand_sig or cast(Raw, orig_sig['result'])['completed_depth'] != required:
            raise CorrectnessError(f'fixed_mismatch: {path}')
        for name, result in (('ref', original), ('new', candidate)):
            outcome = cast(Raw, _search(result)['result'])
            move = outcome['move']
            if legal and (not isinstance(move, list) or tuple(move) not in legal):
                raise CorrectnessError(f'illegal_move:{path}')
            if cast(Raw, _search(result)['hash_move'])['illegal'] or (
                not legal and move is not None
            ):
                raise CorrectnessError(f'illegal_pass_or_hash_move:{path}')
            measurement = result['peak_working_set_bytes']
            if isinstance(measurement, int):
                peak[name] = max(peak[name], measurement)
        for name, result in (('ref', original), ('new', candidate)):
            outcome = cast(Raw, _search(result)['result'])
            bucket = passes[key]
            cast(list[object], bucket[f'passes_{name}']).append(outcome['passes'])
            cast(list[object], bucket[f'moves_{name}']).append(outcome['move'])
            cast(list[object], bucket[f'stop_reasons_{name}']).append(outcome['stop_reason'])
        a, b = [int(str(_search(item)['elapsed_ns'])) for item in (original, candidate)]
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
                        '_mobility_value_from_mask_unrolled',
                        '_mobility_value_unrolled',
                        '_features',
                        '_weighted',
                    )
                ]
                data = _search(_result(path, name))
                routines[name] = dict(calls=chosen, tt=data['tt'], ordering=data['ordering'])
            rows.append({'id': key, **routines})
    if diagnostics:
        return {'trials': len(ids) * repeats * 2, 'rows': rows, 'peak': peak}
    boot = cast(dict[str, int], plan['bootstrap'])
    summary = _paired_median(times, ids, boot['seed'], boot['repeats'])
    non_endgame = [
        key for key in ids if sum(row.count('E') for row in positions[key]['board']) >= 12
    ]
    if non_endgame and len(non_endgame) != len(ids):
        summary['non_endgame'] = _paired_median(times, non_endgame, boot['seed'], boot['repeats'])
        summary['non_endgame_ids'] = non_endgame
    analysis = _position_analysis(times, positions)
    for key, row in analysis.items():
        row.update(passes[key])
    summary.update(
        peak=peak,
        trials=len(ids) * repeats * 2,
        times=times,
        counted_ids=ids,
        positions=analysis,
        slower_positions=[key for key, row in analysis.items() if float(str(row['ratio'])) > 1.0],
        faster_positions=[key for key, row in analysis.items() if float(str(row['ratio'])) < 1.0],
    )
    return summary


class CorrectnessError(ValueError):
    """同値性または独立oracle照合に失敗した研究候補を表す。"""


def _load_assets(
    output: Path,
    plan: Raw,
    positions: dict[str, speed_1._Position],
) -> tuple[dict[str, Raw], dict[str, Raw]]:
    """保存済み開発参照と既存独立oracleを読み取り専用で取得する。"""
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
    return references, oracles


def _oracle(
    output: Path,
    options: list[str],
    label: str,
    config: Raw,
    common: Raw,
    positions: dict[str, speed_1._Position],
    oracles: dict[str, Raw],
) -> int:
    """独立oracleの最善手集合と石差を基準・候補の両方で照合する。"""
    key_name = _option_key(options)
    for key, expected in oracles.items():
        position = positions[key]
        empties = sum(row.count('E') for row in position['board'])
        budget = 'fixed6.5' if empties <= 6 else 'time9.0'
        path = _pair(
            output / 'oracle' / key_name / label / key,
            position,
            config,
            common,
            options,
            ('ref', 'new'),
            budget,
            'plain',
            0,
        )
        for side in ('ref', 'new'):
            data = _search(_result(path, side))
            result = cast(Raw, data['result'])
            move = cast(list[int] | None, result['move'])
            if (
                move is None
                or ' '.join(map(str, move)) not in cast(list[str], expected['optimal_moves'])
                or result['value'] != tt_1._terminal_value(int(str(expected['margin'])))
                or cast(Raw, data['hash_move'])['illegal']
                or result['stop_reason'] not in ('max_depth_completed', 'terminal_depth_completed')
            ):
                raise CorrectnessError(f'oracle_mismatch: {path} {side} {result}')
    return 2 * len(oracles)


def _ensure_oracle(
    output: Path,
    options: list[str],
    configs: dict[str, Raw],
    common: Raw,
    positions: dict[str, speed_1._Position],
    oracles: dict[str, Raw],
) -> Raw:
    """候補の組ごとにoracle照合を一度だけ実行し、完了記録を再利用する。"""
    key_name = _option_key(options)
    marker = output / 'oracle-done' / f'{key_name}.json'
    if marker.is_file():
        return _read(marker)
    marker.parent.mkdir(parents=True, exist_ok=True)
    counts = {
        label: _oracle(output, options, label, config, common, positions, oracles)
        for label, config in configs.items()
    }
    record: Raw = {'by_condition': counts, 'trials': sum(counts.values())}
    speed_1._write(marker, record)
    return record


def _response(
    path: Path,
    label: str,
    reference: Raw | None,
    target: int,
    internal_limit: int,
) -> Raw:
    """親の通信時刻と子の探索記録を突き合わせ、時間・メモリ安全を確認する。"""
    result = _result(path, label)
    (file,) = path.glob(f'*-{label}.receipt.json')
    parent = _read(file)
    responses = cast(list[Raw], parent['commands'])
    life = cast(dict[str, int], parent['lifecycle'])
    startup = life['startup_end_ns'] - life['spawn_before_ns']
    search = _search(result)
    peak = int(str(result['peak_working_set_bytes']))
    if startup > 10_000_000_000 or peak >= 2_000_000_000 or parent['exit_code'] != 0:
        raise CorrectnessError(f'protocol_startup_memory_or_exit: {path}')
    if responses and responses[0]['command'] == 'name':
        if responses[0]['response'] != ['ranger']:
            raise CorrectnessError(f'protocol_name_mismatch: {path}')
    commands = [row for row in responses if str(row['command']).startswith('genmove ')]
    routine = [
        int(str(row['external_response_ns']))
        for row in responses[1:]
        if row['command'] != 'quit' and not str(row['command']).startswith('genmove ')
    ]
    if any(ns > 1_000_000_000 for ns in routine):
        raise CorrectnessError(f'protocol_normal_timeout: {path}')
    first_name = (
        int(str(responses[0]['external_response_ns']))
        if responses and responses[0]['command'] == 'name'
        else None
    )
    scores: Raw = dict(
        startup_ns=startup,
        peak=peak,
        routine_ns=max(routine, default=0),
        first_name_ns=first_name,
    )
    if not commands:
        if search:
            raise CorrectnessError(f'pass_search: {path}')
        return scores
    (genmove,) = commands
    external = int(str(genmove['external_response_ns']))
    if external > 10_000_000_000:
        raise CorrectnessError(f'protocol_genmove_hard_limit: {path} {external}')
    if external > target:
        raise CorrectnessError(f'protocol_genmove_target: {path} {external}')
    outcome = cast(Raw, search['result'])
    if cast(Raw, search['hash_move'])['illegal']:
        raise CorrectnessError(f'illegal_hash_move: {path}')
    move_text = ' '.join(map(str, cast(list[int], outcome['move'])))
    if genmove['response'] != [move_text]:
        raise CorrectnessError(f'protocol_search_result_mismatch: {path}')
    stopped = outcome['stop_requested_ns']
    search_ns = int(str(search['elapsed_ns']))
    scores.update(
        external_ns=external,
        search_ns=search_ns,
        cpu_ns=int(str(search['cpu_ns'])),
        depth=outcome['completed_depth'],
        max_depth_started=outcome['max_depth_started'],
        internal_limit_ns=internal_limit,
        internal_overshoot_ns=max(0, search_ns - internal_limit),
        nodes=outcome['nodes'],
        leaves=outcome['leaves'],
        cutoffs=outcome['cutoffs'],
        passes=outcome['passes'],
        value=outcome['value'],
        move=outcome['move'],
        stop_reason=outcome['stop_reason'],
        exact=outcome['stop_reason'] == 'terminal_depth_completed',
        delay_ns=(
            int(str(stopped)) - int(str(outcome['stop_deadline_ns']))
            if stopped is not None
            else None
        ),
        unwind_ns=(int(str(search['end_ns'])) - int(str(stopped)) if stopped is not None else None),
    )
    if reference is not None and reference.get('stratum') == 'early_mid':
        fixed = cast(list[object], reference['fixed_root_values'])
        values = search_quality._depth_values(fixed, 8)
        if len(values) == len(fixed) and move_text in values:
            regret = max(values.values()) - values[move_text]
            scores['d8_regret'] = regret
            scores['d8_agree'] = regret == 0.0
    return scores


def _median_optional(values: list[float]) -> float | None:
    """空リストならNone、それ以外は中央値を返す。"""
    return statistics.median(values) if values else None


def _timed_summary(rows: list[Raw]) -> Raw:
    """実通信試行から平均・局面別の探索と安全指標を集計する。"""
    genmove = [row for row in rows if 'search_ns' in row]
    per_position: dict[str, Raw] = {}
    for key in sorted({str(row['id']) for row in rows}):
        position_rows = [row for row in rows if row['id'] == key]
        gen = [row for row in position_rows if 'search_ns' in row]
        delays = [float(str(row['delay_ns'])) for row in gen if row.get('delay_ns') is not None]
        unwinds = [float(str(row['unwind_ns'])) for row in gen if row.get('unwind_ns') is not None]
        regrets = [float(str(row['d8_regret'])) for row in gen if row.get('d8_regret') is not None]
        agrees = [bool(row['d8_agree']) for row in gen if row.get('d8_agree') is not None]
        per_position[key] = {
            'runs': len(position_rows),
            'genmove_runs': len(gen),
            'depth_mean': (
                statistics.mean(float(str(row['depth'])) for row in gen) if gen else None
            ),
            'depth_min': min((int(str(row['depth'])) for row in gen), default=None),
            'depth_max': max((int(str(row['depth'])) for row in gen), default=None),
            'exact_rate': statistics.mean(bool(row['exact']) for row in gen) if gen else None,
            'nodes_mean': (
                statistics.mean(float(str(row['nodes'])) for row in gen) if gen else None
            ),
            'nps_mean': (
                statistics.mean(
                    float(str(row['nodes'])) / (float(str(row['search_ns'])) / 1e9)
                    for row in gen
                    if int(str(row['search_ns'])) > 0
                )
                if gen
                else None
            ),
            'external_ns_mean': (
                statistics.mean(float(str(row['external_ns'])) for row in gen) if gen else None
            ),
            'external_ns_max': max((int(str(row['external_ns'])) for row in gen), default=None),
            'search_ns_mean': (
                statistics.mean(float(str(row['search_ns'])) for row in gen) if gen else None
            ),
            'search_ns_max': max((int(str(row['search_ns'])) for row in gen), default=None),
            'internal_overshoot_ns_max': max(
                (int(str(row['internal_overshoot_ns'])) for row in gen), default=None
            ),
            'delay_ns_max': max(delays) if delays else None,
            'delay_overshoot_ns_max': max((max(0.0, item) for item in delays), default=None),
            'unwind_ns_max': max(unwinds) if unwinds else None,
            'd8_regret_values': regrets,
            'd8_agree_rate': statistics.mean(agrees) if agrees else None,
            'max_peak_bytes': max(int(str(row['peak'])) for row in position_rows),
        }
    all_delays = [float(str(row['delay_ns'])) for row in genmove if row.get('delay_ns') is not None]
    all_unwinds = [
        float(str(row['unwind_ns'])) for row in genmove if row.get('unwind_ns') is not None
    ]
    all_regrets = [
        float(str(row['d8_regret'])) for row in genmove if row.get('d8_regret') is not None
    ]
    all_agrees = [bool(row['d8_agree']) for row in genmove if row.get('d8_agree') is not None]
    return {
        'runs': len(rows),
        'genmove_runs': len(genmove),
        'depth_mean': (
            statistics.mean(float(str(row['depth'])) for row in genmove) if genmove else None
        ),
        'depth_by_position': {key: row['depth_mean'] for key, row in per_position.items()},
        'exact_rate': (statistics.mean(bool(row['exact']) for row in genmove) if genmove else None),
        'nodes_mean': (
            statistics.mean(float(str(row['nodes'])) for row in genmove) if genmove else None
        ),
        'nps_mean': (
            statistics.mean(
                float(str(row['nodes'])) / (float(str(row['search_ns'])) / 1e9)
                for row in genmove
                if int(str(row['search_ns'])) > 0
            )
            if genmove
            else None
        ),
        'd8_agree_rate': statistics.mean(all_agrees) if all_agrees else None,
        'd8_regret_mean': statistics.mean(all_regrets) if all_regrets else None,
        'd8_regret_max': max(all_regrets) if all_regrets else None,
        'max_internal_search_ns': max(
            (int(str(row['search_ns'])) for row in genmove), default=None
        ),
        'max_internal_overshoot_ns': max(
            (int(str(row['internal_overshoot_ns'])) for row in genmove), default=None
        ),
        'max_external_ns': max((int(str(row['external_ns'])) for row in genmove), default=None),
        'max_delay_ns': max(all_delays) if all_delays else None,
        'max_delay_overshoot_ns': max((max(0.0, item) for item in all_delays), default=None),
        'max_unwind_ns': max(all_unwinds) if all_unwinds else None,
        'max_startup_ns': max(int(str(row['startup_ns'])) for row in rows),
        'max_first_name_ns': max(
            (
                int(str(row['first_name_ns']))
                for row in rows
                if row.get('first_name_ns') is not None
            ),
            default=None,
        ),
        'max_routine_ns': max(int(str(row['routine_ns'])) for row in rows),
        'max_peak_bytes': max(int(str(row['peak'])) for row in rows),
        'per_position': per_position,
    }


def _compact_summary(summary: Raw) -> Raw:
    """Speed-2再利用表示用に大きな時刻配列と診断を除いた要約を返す。"""
    result: Raw = {}
    for key in ('median_ratio', 'ratio_by_position', 'ci95', 'trials', 'peak', 'counted_ids'):
        if key in summary:
            result[key] = summary[key]
    if 'non_overlap' in summary:
        nested = cast(Raw, summary['non_overlap'])
        result['non_overlap'] = {
            key: nested[key] for key in ('median_ratio', 'ci95') if key in nested
        }
    return result


def _speed2_reuse() -> dict[str, Raw]:
    """Speed-2の既存証拠から単独候補の判定と要約を読み取り専用で抽出する。"""
    result: dict[str, Raw] = {}
    with tarfile.open(_S2_ARCHIVE) as archive:
        for name in ('1a', '1b', '2a', '3a'):
            source = archive.extractfile(f'evaluation_results/s2r/{name}.json')
            if source is None:
                raise ValueError(f'missing_speed2_candidate: {name}')
            doc = cast(Raw, json.load(source))
            entry: Raw = {
                key: doc[key]
                for key in ('candidate', 'option', 'decision', 'oracle_trials')
                if key in doc
            }
            for section in ('screen', 'confirm'):
                if section in doc and isinstance(doc[section], dict):
                    entry[section] = {
                        str(label): _compact_summary(summary)
                        for label, summary in cast(dict[str, Raw], doc[section]).items()
                    }
            if 'timed' in doc and isinstance(doc['timed'], dict):
                timed = cast(dict[str, list[Raw]], doc['timed'])
                entry['timed_keys'] = sorted(timed)
                entry['timed_rows'] = {key: len(rows) for key, rows in timed.items()}
            result[name] = entry
    return result


def _interaction(
    entry: Raw,
    stage_a: dict[str, Raw],
) -> Raw:
    """組み合わせの倍率を単独倍率の積と比較し、相乗・重複を保存する。"""
    options = cast(list[str], entry['options'])
    single_by_option: dict[str, Raw] = {}
    for single in stage_a.values():
        single_options = cast(list[str], single['options'])
        if len(single_options) == 1:
            single_by_option[single_options[0]] = single
    result: Raw = {}
    fixed = cast(dict[str, Raw], entry['fixed'])
    single_ratios: dict[str, dict[str, dict[str, float]]] = {}
    single_medians: dict[str, dict[str, float]] = {}
    for option, single in single_by_option.items():
        single_fixed = cast(dict[str, Raw], single['fixed'])
        single_ratios[option] = {
            str(label): cast(dict[str, float], summary['ratio_by_position'])
            for label, summary in single_fixed.items()
        }
        single_medians[option] = {
            str(label): float(str(summary['median_ratio']))
            for label, summary in single_fixed.items()
        }
    for label, summary in fixed.items():
        ratios = cast(dict[str, float], summary['ratio_by_position'])
        by_position: dict[str, Raw] = {}
        log_interactions: list[float] = []
        vs_best: list[float] = []
        for key, observed in ratios.items():
            component = [float(single_ratios[item][label][key]) for item in options]
            expected = math.prod(component)
            log_interaction = math.log(observed) - sum(math.log(value) for value in component)
            best_component = min(component)
            by_position[key] = {
                'observed_ratio': observed,
                'expected_product_ratio': expected,
                'log_interaction': log_interaction,
                'ratio_vs_best_component': observed / best_component,
            }
            log_interactions.append(log_interaction)
            vs_best.append(observed / best_component)
        median_log = statistics.median(log_interactions)
        result[label] = {
            'median_ratio': summary['median_ratio'],
            'ci95': summary['ci95'],
            'improvement_pct': (1.0 - float(str(summary['median_ratio']))) * 100.0,
            'expected_product_ratio': math.prod(single_medians[item][label] for item in options),
            'median_log_interaction': median_log,
            'interaction_ratio': math.exp(median_log),
            'interaction_type': 'synergy' if median_log < 0.0 else 'overlap_or_subadditive',
            'median_ratio_vs_best_component': statistics.median(vs_best),
            'slower_than_best_component_positions': sum(1 for item in vs_best if item > 1.0),
            'positions': by_position,
        }
    return result


def _kendall(value: Raw, key: str) -> float:
    """summaryから指定比率をfloatとして取り出す。"""
    return float(str(value[key]))


def _sources() -> dict[str, str]:
    """計測基盤・候補コード・登録・再利用アーカイブの実バイトハッシュを返す。"""
    result = speed_1._sources()
    result['tools/speed_1_worker.py'] = speed_1._hash(Path('tools/speed_1_worker.py'))
    result.update(
        {
            p.as_posix(): speed_1._hash(p)
            for p in (_PLAN, _WORKER, Path('tools/speed_3.py'), _S2_ARCHIVE, _TT_ARCHIVE)
        }
    )
    return result


def _run_stage_a(
    output: Path,
    plan: Raw,
    configs: dict[str, Raw],
    common: Raw,
    positions: dict[str, speed_1._Position],
    references: dict[str, Raw],
    oracles: dict[str, Raw],
    reused: dict[str, Raw],
) -> Raw:
    """Stage A: 単独候補の確認集合・oracle・実通信を検証する。"""
    folder = output / 'stage-a'
    folder.mkdir(exist_ok=True)
    candidates = cast(dict[str, list[str]], plan['stage_a_candidates'])
    repeats = int(str(plan['stage_a_repeats']))
    ids = cast(list[str], plan['stage_a_confirm_ids'])
    protocol_ids = cast(list[str], plan['stage_a_protocol_ids'])
    protocol_repeats = int(str(plan['stage_a_protocol_repeats']))
    entries: dict[str, Raw] = {}
    for name in candidates:
        target = folder / f'{name}.json'
        if target.is_file():
            entries[name] = _read(target)
            continue
        options = candidates[name]
        entry: Raw = {'candidate': name, 'options': options}
        try:
            entry['fixed'] = {
                label: _fixed(
                    output, 'a', options, label, ids, repeats, positions, config, common, plan
                )
                for label, config in configs.items()
            }
            entry['oracle'] = _ensure_oracle(output, options, configs, common, positions, oracles)
            protocol: dict[str, list[Raw]] = {}
            for label, config in configs.items():
                for budget, limit, internal in (
                    ('time6.5', 7_000_000_000, 6_500_000_000),
                    ('time9.0', 9_500_000_000, 9_000_000_000),
                ):
                    for key, repeat, order in _ordered(protocol_ids, protocol_repeats):
                        path = _pair(
                            output
                            / 'a-protocol'
                            / _option_key(options)
                            / label
                            / f'{budget}-{key}-{repeat}',
                            positions[key],
                            config,
                            common,
                            options,
                            order,
                            budget,
                            'protocol',
                            repeat,
                        )
                        for side in ('ref', 'new'):
                            row = _response(path, side, references.get(key), limit, internal)
                            protocol.setdefault(f'{label}-{budget}-{side}', []).append(
                                dict(id=key, repeat=repeat, **row)
                            )
            entry['protocol'] = protocol
            entry['reused_speed2'] = reused.get(name)
            entry['decision'] = 'measured'
        except CorrectnessError as error:
            entry.update(error=str(error), decision='correctness_or_safety_fail')
        speed_1._write(target, entry)
        entries[name] = entry
        print(f'stage-a {name}: {entry["decision"]}', flush=True)
    stage: Raw = {'candidates': entries}
    if not (output / 'stage_a.json').exists():
        speed_1._write(output / 'stage_a.json', stage)
    return stage


def _best_of(candidates: dict[str, Raw], names: list[str]) -> tuple[str, Raw]:
    """A/Bの中央比平均が最小の候補を選び、同点は候補数と登録順で解く。"""

    def key(name: str) -> tuple[float, int, int]:
        """登録済みの選択規則の並び替えキーを返す。"""
        entry = candidates[name]
        fixed = cast(dict[str, Raw], entry['fixed'])
        score = sum(_kendall(fixed[label], 'median_ratio') for label in ('A', 'B')) / 2.0
        return score, len(cast(list[str], entry['options'])), names.index(name)

    chosen = min(names, key=key)
    return chosen, candidates[chosen]


def _run_stage_b(
    output: Path,
    plan: Raw,
    configs: dict[str, Raw],
    common: Raw,
    positions: dict[str, speed_1._Position],
    oracles: dict[str, Raw],
    stage_a: Raw,
) -> Raw:
    """Stage B: 組み合わせを測定し、最良構成へ2Aを加えた構成を選ぶ。"""
    folder = output / 'stage-b'
    folder.mkdir(exist_ok=True)
    candidates = cast(dict[str, list[str]], plan['stage_b_candidates'])
    repeats = int(str(plan['stage_b_repeats']))
    ids = cast(list[str], plan['stage_b_ids'])
    stage_a_entries = cast(dict[str, Raw], stage_a['candidates'])
    entries: dict[str, Raw] = {}
    for name in candidates:
        target = folder / f'{name}.json'
        if target.is_file():
            entries[name] = _read(target)
            continue
        options = candidates[name]
        if name == 's1':
            source = stage_a_entries['1a']
            entry: Raw = {
                'candidate': name,
                'options': options,
                'reused_from': 'stage-a/1a.json',
                'fixed': source['fixed'],
                'oracle': source['oracle'],
                'decision': 'measured',
            }
            speed_1._write(target, entry)
            entries[name] = entry
            continue
        entry = {'candidate': name, 'options': options}
        try:
            entry['fixed'] = {
                label: _fixed(
                    output, 'b', options, label, ids, repeats, positions, config, common, plan
                )
                for label, config in configs.items()
            }
            entry['oracle'] = _ensure_oracle(output, options, configs, common, positions, oracles)
            entry['decision'] = 'measured'
        except CorrectnessError as error:
            entry.update(error=str(error), decision='correctness_or_safety_fail')
        speed_1._write(target, entry)
        entries[name] = entry
        print(f'stage-b {name}: {entry["decision"]}', flush=True)
    first_names = [name for name in candidates if name != 's5']
    best_name, best_entry = _best_of(entries, first_names)
    best_options = cast(list[str], best_entry['options'])
    s5_options = _canonical(best_options + ['known_coordinate'])
    s5_entry: Raw
    s5_path = folder / 's5.json'
    if s5_path.is_file():
        s5_entry = _read(s5_path)
    else:
        s5_entry = {'candidate': 's5', 'options': s5_options, 'source': best_name}
        try:
            s5_entry['fixed'] = {
                label: _fixed(
                    output,
                    'b',
                    s5_options,
                    label,
                    ids,
                    repeats,
                    positions,
                    config,
                    common,
                    plan,
                )
                for label, config in configs.items()
            }
            s5_entry['oracle'] = _ensure_oracle(
                output, s5_options, configs, common, positions, oracles
            )
            s5_entry['decision'] = 'measured'
        except CorrectnessError as error:
            s5_entry.update(error=str(error), decision='correctness_or_safety_fail')
        speed_1._write(s5_path, s5_entry)
        print(f'stage-b s5: {s5_entry["decision"]}', flush=True)
    entries['s5'] = s5_entry
    for entry in entries.values():
        if 'fixed' in entry:
            entry['analysis'] = _interaction(entry, stage_a_entries)
    multi_names: list[str] = [name for name in ('s2', 's3', 's4', 's5') if name in entries]
    best_integrated_name, best_integrated = _best_of(entries, multi_names)
    stage: Raw = {
        'candidates': entries,
        's1_reused_from_stage_a': True,
        's5_source': best_name,
        's5_options': s5_options,
        'selected_best_name': best_integrated_name,
        'selected_best_options': best_integrated['options'],
    }
    if not (output / 'stage_b.json').exists():
        speed_1._write(output / 'stage_b.json', stage)
    return stage


def _short_name(option: str) -> str:
    """候補名を報告用の短い識別子へ変換する。"""
    mapping = {
        'share_leaf_mask': '1a',
        'skip_leaf_coordinates': '1b',
        'known_coordinate': '2a',
        'unroll_w0_sum': '3a',
    }
    return mapping.get(option, option)


def _ratio_of_ratios(value: Raw, other: Raw, ids: list[str]) -> Raw:
    """同じ局面集合の比率どうしから、位置単位の相対倍率を求める。"""
    left = cast(dict[str, float], value['ratio_by_position'])
    right = cast(dict[str, float], other['ratio_by_position'])
    ratios = [left[key] / right[key] for key in ids]
    return {
        'median_ratio': statistics.median(ratios),
        'ratio_by_position': {key: left[key] / right[key] for key in ids},
        'faster_positions': [key for key in ids if left[key] / right[key] < 1.0],
        'slower_positions': [key for key in ids if left[key] / right[key] > 1.0],
    }


def _run_stage_c(
    output: Path,
    plan: Raw,
    configs: dict[str, Raw],
    common: Raw,
    positions: dict[str, speed_1._Position],
    oracles: dict[str, Raw],
    stage_b: Raw,
) -> Raw:
    """Stage C: 主・検証集合で最良統合候補と各技術の除去効果を測る。"""
    folder = output / 'stage-c'
    folder.mkdir(exist_ok=True)
    best_options = cast(list[str], stage_b['selected_best_options'])
    best_source = str(stage_b['selected_best_name'])
    candidate_map: dict[str, list[str]] = {
        'baseline': [],
        '1a': ['share_leaf_mask'],
        'best': list(best_options),
    }
    for option in best_options:
        removed = [item for item in best_options if item != option]
        key = f'without_{_short_name(option)}'
        if removed not in candidate_map.values():
            candidate_map[key] = removed
    plan_path = output / 'stage_c_plan.json'
    c_plan: Raw = {
        'best_source': best_source,
        'best_options': best_options,
        'candidates': candidate_map,
    }
    if plan_path.is_file():
        if _read(plan_path) != c_plan:
            raise ValueError('stage_c_plan_changed')
    else:
        speed_1._write(plan_path, c_plan)
    splits = {
        'main': cast(list[str], plan['stage_c_main_ids']),
        'validation': cast(list[str], plan['stage_c_validation_ids']),
    }
    repeats = int(str(plan['stage_c_repeats']))
    entries: dict[str, Raw] = {}
    for name, options in candidate_map.items():
        target = folder / f'{name}.json'
        if target.is_file():
            entries[name] = _read(target)
            continue
        entry: Raw = {'candidate': name, 'options': options}
        try:
            entry['fixed'] = {}
            for split, ids in splits.items():
                for label, config in configs.items():
                    cast(dict[str, Raw], entry['fixed'])[f'{label}-{split}'] = _fixed(
                        output,
                        'c-' + split,
                        options,
                        label,
                        ids,
                        repeats,
                        positions,
                        config,
                        common,
                        plan,
                    )
            entry['oracle'] = _ensure_oracle(output, options, configs, common, positions, oracles)
            entry['decision'] = 'measured'
        except CorrectnessError as error:
            entry.update(error=str(error), decision='correctness_or_safety_fail')
        speed_1._write(target, entry)
        entries[name] = entry
        print(f'stage-c {name}: {entry["decision"]}', flush=True)
    analysis: dict[str, Raw] = {}
    if 'best' in entries and 'fixed' in entries['best']:
        best_fixed = cast(dict[str, Raw], entries['best']['fixed'])
        for name, entry in entries.items():
            if 'fixed' not in entry or name == 'baseline':
                continue
            fixed = cast(dict[str, Raw], entry['fixed'])
            relative: dict[str, Raw] = {}
            for tag, summary in fixed.items():
                if name == 'best' and '1a' in entries and 'fixed' in entries['1a']:
                    other = cast(dict[str, Raw], entries['1a']['fixed'])[tag]
                    ids = cast(list[str], summary['counted_ids'])
                    relative[tag] = _ratio_of_ratios(summary, other, ids)
                elif name != 'best':
                    ids = cast(list[str], summary['counted_ids'])
                    relative[tag] = _ratio_of_ratios(summary, best_fixed[tag], ids)
            analysis[name] = {
                'relative_to': '1a' if name == 'best' else 'best',
                'by_label_split': relative,
            }
    stage: Raw = {
        'plan': c_plan,
        'candidates': entries,
        'analysis': analysis,
    }
    if not (output / 'stage_c.json').exists():
        speed_1._write(output / 'stage_c.json', stage)
    return stage


def _run_stage_d(
    output: Path,
    plan: Raw,
    configs: dict[str, Raw],
    common: Raw,
    positions: dict[str, speed_1._Position],
    references: dict[str, Raw],
    stage_c: Raw,
) -> Raw:
    """Stage D: 基準・1A・最良統合候補を実通信の時間制限下で比較する。"""
    folder = output / 'stage-d'
    folder.mkdir(exist_ok=True)
    stage_c_plan = cast(Raw, stage_c['plan'])
    best_options = cast(list[str], stage_c_plan['best_options'])
    candidate_map: dict[str, list[str]] = {
        'baseline': [],
        '1a': ['share_leaf_mask'],
        'best': list(best_options),
    }
    if best_options == ['share_leaf_mask']:
        candidate_map.pop('1a')
    ids = cast(list[str], plan['timed_ids'])
    repeats = int(str(plan['stage_d_repeats']))
    entries: dict[str, Raw] = {}
    for name, options in candidate_map.items():
        target = folder / f'{name}.json'
        if target.is_file():
            entries[name] = _read(target)
            continue
        entry: Raw = {'candidate': name, 'options': options}
        timed: dict[str, list[Raw]] = {}
        try:
            for label, config in configs.items():
                for budget, limit, internal in (
                    ('time6.5', 7_000_000_000, 6_500_000_000),
                    ('time9.0', 9_500_000_000, 9_000_000_000),
                ):
                    for key, repeat, order in _ordered(ids, repeats):
                        path = _pair(
                            output
                            / 'd'
                            / _option_key(options)
                            / label
                            / f'{budget}-{key}-{repeat}',
                            positions[key],
                            config,
                            common,
                            options,
                            order,
                            budget,
                            'protocol',
                            repeat,
                        )
                        for side in ('ref', 'new'):
                            row = _response(path, side, references.get(key), limit, internal)
                            timed.setdefault(f'{label}-{budget}-{side}', []).append(
                                dict(id=key, repeat=repeat, **row)
                            )
            entry['timed'] = timed
            entry['summary'] = {key: _timed_summary(rows) for key, rows in timed.items()}
            entry['decision'] = 'measured'
        except CorrectnessError as error:
            entry.update(error=str(error), decision='correctness_or_safety_fail')
        speed_1._write(target, entry)
        entries[name] = entry
        print(f'stage-d {name}: {entry["decision"]}', flush=True)
    stage: Raw = {'candidates': entries, 'best_options': best_options}
    if not (output / 'stage_d.json').exists():
        speed_1._write(output / 'stage_d.json', stage)
    return stage


def _run(output: Path) -> None:
    """単独登録を固定した環境で実行し、完了ペアから再開できるようにする。"""
    seed = str(_read(_PLAN)['python_hash_seed'])
    with (
        _lease(output / 'run.lock'),
        patch.object(speed_1, '_WORKER', _WORKER),
        patch.dict(os.environ, {'PYTHONHASHSEED': seed}),
    ):
        _execute(output)


def _execute(output: Path) -> None:
    """Stage A〜Dを順に実行し、原証拠と再利用資産を保存する。"""
    plan = _read(_PLAN)
    if plan['agents_sha256'] != speed_1._hash(Path('AGENTS.md')):
        raise ValueError('agents_mismatch')
    if plan['speed2_evidence_sha256'] != speed_1._hash(_S2_ARCHIVE):
        raise ValueError('speed2_evidence_changed')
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
    references, oracles = _load_assets(output, plan, positions)
    reused = _speed2_reuse()
    if not (output / 'speed2_reused.json').exists():
        speed_1._write(output / 'speed2_reused.json', reused)
    configs = cast(dict[str, Raw], plan['conditions'])
    common = cast(Raw, plan['tt_common'])
    stage_a = _run_stage_a(output, plan, configs, common, positions, references, oracles, reused)
    stage_b = _run_stage_b(output, plan, configs, common, positions, oracles, stage_a)
    stage_c = _run_stage_c(output, plan, configs, common, positions, oracles, stage_b)
    _run_stage_d(output, plan, configs, common, positions, references, stage_c)
    speed_1._assert_environment(speed_1._environment())
    if _sources() != source:
        raise ValueError('source_changed')
    if not (output / 'completed.json').exists():
        speed_1._write(
            output / 'completed.json', dict(experiment=plan['experiment'], sources=source)
        )
    print('completed', flush=True)


def main() -> None:
    """同じ出力先で再開するか、既存Windows起動APIで切り離して実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--detach', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.detach:
        count = len(list(output.glob('process-*.log')))
        process = child(
            [sys.executable, '-B', '-m', 'tools.speed_3', str(output)],
            Path.cwd(),
            output / f'process-{count:03d}.log',
            detached=True,
        )
        print(process.pid)
    else:
        _run(output)


if __name__ == '__main__':
    main()
