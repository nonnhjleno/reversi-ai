"""TT-2の段階的スクリーニングと最終ベンチマークを、独立プロセスで実行・集計する。"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tools import experiment_environment as environment
from tools import search_quality
from tools import tt_1
from tools.development_pairs import _lease
from tools.experiment_environment import PowerPolicy, _event_id, _sample, stop_reason
from tools.phase7_longrun_os import replace_json

Raw = dict[str, Any]

ROOT = Path(__file__).resolve().parents[1]
POPULATION = tt_1.POPULATION
REFERENCE_DIR = tt_1.REFERENCE_DIR
DEFAULT_OUTPUT = ROOT / 'evaluation_results/tt-2/20261218-01'
EXPERIMENT = 'tt-2-20261218-01'
MODE = tt_1.MODE
POWER = PowerPolicy(battery_stop_percent=20, require_ac=True)
CPU_RATIO_LIMIT = 1.20
ENDGAME_LIMITS = tt_1.ENDGAME_LIMITS
MAIN_IDS = tt_1.DEV_MAIN_IDS
HOLDOUT_IDS = (
    'SQ-085',
    'SQ-086',
    'SQ-087',
    'SQ-088',
    'SQ-069',
    'SQ-070',
    'SQ-071',
    'SQ-072',
    'SQ-053',
    'SQ-054',
    'SQ-055',
    'SQ-056',
    'SQ-037',
    'SQ-038',
    'SQ-039',
    'SQ-040',
    'SQ-021',
    'SQ-022',
    'SQ-023',
    'SQ-024',
    'SQ-005',
    'SQ-006',
    'SQ-007',
    'SQ-008',
)
CRITICAL_IDS = ('SQ-074', 'SQ-076', 'SQ-089', 'SQ-072', 'SQ-087', 'SQ-092')
CAPACITIES = (4096, 16_384, 65_536, 262_144, 1_048_576)
STRUCTURES = ('object', 'packed', 'dict')
REPLACEMENTS = (
    ('tt1', 1),
    ('always', 1),
    ('depth', 1),
    ('newest', 1),
    ('depth_newest', 1),
    ('depth_newest', 2),
)
THRESHOLDS = ((0, 0), (1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (1, 0))
SCREENING_STAGES = ('capacity', 'structure', 'replacement', 'threshold')
FINAL_CONDITIONS = ('tt_off', 'tt1_4096', 'tt2_best')


def _candidate(
    label: str,
    *,
    capacity: int = 0,
    key_mode: str = 'object',
    replacement: str = 'tt1',
    ways: int = 1,
    min_probe_depth: int = 0,
    min_store_depth: int = 0,
    profile: bool = False,
) -> Raw:
    """1つのTT構成条件を表す辞書を返す。"""
    return {
        'label': label,
        'tt_capacity': capacity,
        'tt_key_mode': key_mode,
        'tt_replacement': replacement,
        'tt_ways': ways,
        'tt_min_probe_depth': min_probe_depth,
        'tt_min_store_depth': min_store_depth,
        'tt_profile': profile,
    }


def _tt_off() -> Raw:
    """TT無効条件を返す。"""
    return _candidate('tt_off')


def _tt1() -> Raw:
    """TT-1の既存構成（容量4096・objectキー・直接配置・tt1置換）を返す。"""
    return _candidate('tt1_4096', capacity=4096)


def _positions(ids: tuple[str, ...]) -> list[Raw]:
    """開発母集団から指定IDの局面を指定順で返す。"""
    data = tt_1._read_json(POPULATION)
    positions = data.get('positions')
    if not isinstance(positions, list):
        raise ValueError('positions_required')
    found: dict[str, Raw] = {}
    for item in positions:
        if isinstance(item, dict):
            record = cast(Raw, item)
            found[str(record['id'])] = record
    missing = [position_id for position_id in ids if position_id not in found]
    if missing:
        raise ValueError('positions_missing:' + ','.join(missing))
    return [found[position_id] for position_id in ids]


def _main_positions() -> list[Raw]:
    """開発用主集合24局面をTT-1と同じ契約で返す。"""
    positions = tt_1._main_positions()
    if tuple(str(row['id']) for row in positions) != MAIN_IDS:
        raise ValueError('main_ids_changed')
    return positions


def _holdout_positions() -> list[Raw]:
    """主集合と重ならない開発用検証24局面を空き数層ごとに4件ずつ返す。"""
    selected = _positions(HOLDOUT_IDS)
    if tuple(str(row['id']) for row in selected) != HOLDOUT_IDS:
        raise ValueError('holdout_ids_changed')
    if set(HOLDOUT_IDS) & set(MAIN_IDS):
        raise ValueError('holdout_overlaps_main')
    counts: dict[int, int] = {}
    for row in selected:
        empties = int(row['empties'])
        counts[empties] = counts.get(empties, 0) + 1
    if counts != {2: 4, 6: 4, 20: 4, 28: 4, 36: 4, 44: 4}:
        raise ValueError('holdout_stratification_changed')
    return selected


def _write_json(path: Path, value: object) -> None:
    """原子的にJSONを保存する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(path, value)


def _read_selection(path: Path) -> Raw:
    """直前段階の選択結果を読み込む。"""
    if not path.is_file():
        raise ValueError('previous_selection_required:' + str(path))
    return tt_1._read_json(path)


def _source_manifest() -> dict[str, str]:
    """実行コード・設定・局面集合の実bytesハッシュを返す。"""
    manifest = tt_1._source_manifest()
    manifest['tools/tt_2.py'] = tt_1._file_sha(ROOT / 'tools/tt_2.py')
    manifest['tools/tt_1.py'] = tt_1._file_sha(ROOT / 'tools/tt_1.py')
    return manifest


def _stage_candidates(stage: str, base: Path) -> tuple[list[Raw], list[Raw]]:
    """段階の比較候補と参照条件を、前段階の選択から決定的に生成する。"""
    off = [_tt_off()]
    if stage == 'profile':
        conditions = [
            _tt_off(),
            _candidate('tt1_object_profile', capacity=4096, profile=True),
            _candidate('tt1_packed_profile', capacity=4096, key_mode='packed', profile=True),
        ]
        return conditions, off
    if stage == 'capacity':
        conditions = [
            _tt_off(),
            *[_candidate(f'cap_{capacity}', capacity=capacity) for capacity in CAPACITIES],
        ]
        return conditions, off
    if stage == 'structure':
        selected = _read_selection(base / 'capacity' / 'selection.json')
        capacity = int(selected['selected']['tt_capacity'])
        conditions = [_tt_off()]
        for key_mode in STRUCTURES:
            conditions.append(
                _candidate(f'struct_{key_mode}', capacity=capacity, key_mode=key_mode)
            )
        return conditions, off
    if stage == 'replacement':
        selected = _read_selection(base / 'structure' / 'selection.json')
        capacity = int(selected['selected']['tt_capacity'])
        key_mode = str(selected['array_key_mode'])
        conditions = [_tt_off()]
        for replacement, ways in REPLACEMENTS:
            conditions.append(
                _candidate(
                    f'rep_{replacement}_{ways}way',
                    capacity=capacity,
                    key_mode=key_mode,
                    replacement=replacement,
                    ways=ways,
                )
            )
        return conditions, off
    if stage == 'threshold':
        selected = _read_selection(base / 'replacement' / 'selection.json')
        chosen = selected['selected']
        conditions = [_tt_off()]
        for probe, store in THRESHOLDS:
            conditions.append(
                _candidate(
                    f'thr_probe{probe}_store{store}',
                    capacity=int(chosen['tt_capacity']),
                    key_mode=str(chosen['tt_key_mode']),
                    replacement=str(chosen['tt_replacement']),
                    ways=int(chosen['tt_ways']),
                    min_probe_depth=probe,
                    min_store_depth=store,
                )
            )
        return conditions, off
    if stage in (
        'final_fixed',
        'endgame',
        'time65',
        'time90',
        'holdout_fixed',
        'holdout_time65',
        'critical',
    ):
        selected = _read_selection(base / 'threshold' / 'selection.json')
        best = dict(cast(Raw, selected['selected']))
        best['label'] = 'tt2_best'
        return [_tt_off(), _tt1(), best], off
    raise ValueError('unknown_stage:' + stage)


def _policy_for(budget: str) -> timed_search.ResponsePolicy:
    """段階ごとの固定時間予算をTT-1と同じ契約で返す。"""
    return tt_1._policy_for(budget)


def _legal(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """独立refereeの合法手列挙を返す。"""
    return tuple(referee.legal_moves(rows, color))


def _worker(request_path: Path) -> int:
    """独立プロセスで1探索を実行し、JSONだけをstdoutへ出す。"""
    request = tt_1._read_json(request_path)
    board = request.get('board')
    if not isinstance(board, list) or any(not isinstance(row, str) for row in board):
        raise ValueError('invalid_request_board')
    rows = tuple(cast(list[str], board))
    color = str(request['to_move'])
    ai_engine.validate_position(rows, color)
    capacity = ai_engine.validate_tt_capacity(request['tt_capacity'])
    budget = str(request['budget'])
    policy = _policy_for(budget)
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    stats = ai_engine.TTDiagnostics()
    iterations: list[timed_search.Iteration] = []
    ordering = timed_search.OrderingDiagnostics()
    started = time.perf_counter_ns()
    result = timed_search.search_iterative(
        rows,
        color,
        legal,
        _legal,
        referee.apply_move,
        command_received_ns=started,
        policy=policy,
        tt_capacity=capacity,
        tt_stats=stats,
        iterations=iterations,
        ordering_stats=ordering,
        move_ordering=MODE,
        board_backend='bitboard',
        bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
        tt_key_mode=str(request['tt_key_mode']),
        tt_replacement=str(request['tt_replacement']),
        tt_ways=int(request['tt_ways']),
        tt_min_probe_depth=int(request['tt_min_probe_depth']),
        tt_min_store_depth=int(request['tt_min_store_depth']),
        tt_profile=bool(request['tt_profile']),
    )
    elapsed_ns = time.perf_counter_ns() - started
    payload: Raw = {
        'request_id': request['run_id'],
        'stage': request['stage'],
        'position_id': request['position_id'],
        'condition': request['condition'],
        'budget': budget,
        'tt_capacity': capacity,
        'tt_config': {
            'tt_key_mode': request['tt_key_mode'],
            'tt_replacement': request['tt_replacement'],
            'tt_ways': request['tt_ways'],
            'tt_min_probe_depth': request['tt_min_probe_depth'],
            'tt_min_store_depth': request['tt_min_store_depth'],
            'tt_profile': request['tt_profile'],
        },
        'mode': MODE,
        'policy': asdict(policy),
        'result': asdict(result),
        'iterations': [asdict(item) for item in iterations],
        'ordering': asdict(ordering),
        'tt_diagnostics': asdict(stats),
        'search_elapsed_ns': elapsed_ns,
        'peak_working_set_bytes': tt_1._peak_working_set(),
        'python': sys.version,
        'executable': sys.executable,
    }
    print(json.dumps(payload, ensure_ascii=False, allow_nan=False), flush=True)
    return 0


def _run_worker(request: Raw, output: Path, *, worker_module: str = 'tools.tt_2') -> Raw:
    """環境を前後確認し、原stdout/stderrを保存して1探索を実行する。

    worker_moduleは同じrequest契約を実装する独立実行モジュールを選ぶ。
    """
    stage = str(request['stage'])
    run_id = str(request['run_id'])
    base = output / 'runs' / stage / run_id
    receipt_path = base / 'receipt.json'
    request_bytes = tt_1._json_bytes(request)
    request_sha = tt_1._bytes_sha(request_bytes)
    if receipt_path.is_file():
        existing = tt_1._read_json(receipt_path)
        if existing.get('request_sha256') == request_sha and existing.get('environment_ok') is True:
            if tt_1._file_sha(base / 'stdout.txt') == existing.get('stdout_sha256') and (
                tt_1._file_sha(base / 'stderr.txt') == existing.get('stderr_sha256')
            ):
                return existing
        raise ValueError('different_or_failed_existing_receipt:' + str(base))
    before = _sample()
    if stop_reason(before['power'], POWER) is not None:
        raise environment.EnvironmentStop('ac_power_required')
    base.mkdir(parents=True, exist_ok=True)
    (base / 'request.json').write_bytes(request_bytes)
    started = time.perf_counter_ns()
    completed = subprocess.run(
        [
            sys.executable,
            '-B',
            '-m',
            worker_module,
            'worker',
            '--request',
            str(base / 'request.json'),
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=60,
    )
    wall_ns = time.perf_counter_ns() - started
    after = _sample()
    (base / 'stdout.txt').write_bytes(completed.stdout)
    (base / 'stderr.txt').write_bytes(completed.stderr)
    _write_json(base / 'environment.json', {'before': before, 'after': after})
    before_cpu = float(before['cpu_median_ns'])
    after_cpu = float(after['cpu_median_ns'])
    cpu_ratio = max(before_cpu, after_cpu) / min(before_cpu, after_cpu)
    event_changed = _event_id(before) != _event_id(after)
    env_reason = stop_reason(after['power'], POWER)
    environment_ok = (
        env_reason is None
        and before.get('event_error') is None
        and after.get('event_error') is None
        and not event_changed
        and completed.returncode == 0
    )
    worker: Raw = {}
    if completed.returncode == 0:
        worker = cast(Raw, json.loads(completed.stdout.decode('utf-8')))
    receipt: Raw = {
        'request': request,
        'request_sha256': request_sha,
        'stdout_sha256': tt_1._bytes_sha(completed.stdout),
        'stderr_sha256': tt_1._bytes_sha(completed.stderr),
        'returncode': completed.returncode,
        'process_wall_ns': wall_ns,
        'worker': worker,
        'environment_ok': environment_ok,
        'environment': {
            'power_before': before['power']['source'],
            'power_after': after['power']['source'],
            'stop_reason_after': env_reason,
            'cpu_before_ns': before_cpu,
            'cpu_after_ns': after_cpu,
            'cpu_ratio': cpu_ratio,
            'cpu_ratio_above_1_20': cpu_ratio > CPU_RATIO_LIMIT,
            'event_changed': event_changed,
            'event_error': before.get('event_error') or after.get('event_error'),
        },
    }
    _write_json(receipt_path, receipt)
    if not environment_ok:
        raise environment.EnvironmentStop(env_reason or 'worker_or_environment_failure')
    return receipt


def _request(
    stage: str,
    candidate: Raw,
    position_id: str,
    board: list[str],
    to_move: str,
    budget: str,
    repeat: int = 0,
) -> Raw:
    """1探索の固定requestを作る。repeatは同じ条件の反復番号を表す。"""
    label = str(candidate['label'])
    suffix = f'-r{repeat}' if repeat else ''
    return {
        'run_id': f'{position_id}-{label}{suffix}',
        'stage': stage,
        'position_id': position_id,
        'condition': label,
        'budget': budget,
        'tt_capacity': candidate['tt_capacity'],
        'tt_key_mode': candidate['tt_key_mode'],
        'tt_replacement': candidate['tt_replacement'],
        'tt_ways': candidate['tt_ways'],
        'tt_min_probe_depth': candidate['tt_min_probe_depth'],
        'tt_min_store_depth': candidate['tt_min_store_depth'],
        'tt_profile': candidate['tt_profile'],
        'mode': MODE,
        'board': board,
        'to_move': to_move,
        'repeat': repeat,
    }


def _run_positions(
    output: Path,
    stage: str,
    conditions: list[Raw],
    positions: list[Raw],
    budget: str,
    repeats: int = 1,
) -> None:
    """候補と局面の条件順を回転し、指定反復数だけ独立プロセスで実行する。"""
    for index, record in enumerate(positions):
        for repeat in range(repeats):
            ordered = conditions if (index + repeat) % 2 == 0 else list(reversed(conditions))
            for candidate in ordered:
                request = _request(
                    stage,
                    candidate,
                    str(record['id']),
                    cast(list[str], record['board']),
                    str(record['to_move']),
                    budget,
                    repeat=repeat,
                )
                receipt = _run_worker(request, output)
                print(
                    stage,
                    record['id'],
                    candidate['label'],
                    repeat,
                    receipt['worker']['result']['completed_depth'],
                    receipt['worker']['result']['stop_reason'],
                    flush=True,
                )


def _run_endgame(output: Path, conditions: list[Raw]) -> None:
    """開発用終盤fixtureの独立oracleと各条件の終盤完全読みを取得する。"""
    fixtures = tt_1._endgame_fixtures()
    _write_json(output / 'endgame-fixtures.json', fixtures)
    oracle_rows: list[Raw] = []
    for fixture in fixtures:
        rows = tuple(cast(list[str], fixture['board']))
        color = str(fixture['to_move'])
        try:
            exact = search_quality.exact_endgame(
                rows,
                color,
                max_empties=12,
                max_nodes=int(ENDGAME_LIMITS['max_nodes']),
                max_seconds=float(ENDGAME_LIMITS['max_seconds']),
            )
            oracle: Raw = {'status': 'complete', 'result': exact}
        except search_quality.ExactSearchLimit as error:
            oracle = {'status': 'limit', 'reason': str(error)}
        _write_json(
            output / 'endgame-oracle' / (str(fixture['id']) + '.json'),
            {'fixture': fixture, 'limits': ENDGAME_LIMITS, 'oracle': oracle},
        )
        oracle_rows.append({'id': fixture['id'], **oracle})
    _write_json(output / 'endgame-oracle' / 'summary.json', oracle_rows)
    for index, fixture in enumerate(fixtures):
        ordered = conditions if index % 2 == 0 else list(reversed(conditions))
        for candidate in ordered:
            request = _request(
                'endgame',
                candidate,
                str(fixture['id']),
                cast(list[str], fixture['board']),
                str(fixture['to_move']),
                'endgame',
            )
            receipt = _run_worker(request, output)
            print(
                'endgame',
                fixture['id'],
                candidate['label'],
                receipt['worker']['result']['stop_reason'],
                flush=True,
            )


def _run_time9_safe(output: Path, conditions: list[Raw]) -> bool:
    """9秒条件の前に最有力候補で1探索の安全性を確認し、失敗時は本測定を行わない。"""
    record = _main_positions()[0]
    candidate = conditions[-1]
    request = _request(
        'time90-preflight',
        candidate,
        str(record['id']),
        cast(list[str], record['board']),
        str(record['to_move']),
        'time9.0',
    )
    receipt = _run_worker(request, output)
    worker = receipt['worker']
    result = worker['result']
    elapsed = int(worker['search_elapsed_ns'])
    wall = int(receipt['process_wall_ns'])
    safe = (
        elapsed <= 9_000_000_000
        and wall <= 10_000_000_000
        and result['move'] is not None
        and receipt['stderr_sha256'] == tt_1._bytes_sha(b'')
    )
    _write_json(
        output / 'time90-preflight' / 'result.json',
        {
            'safe': safe,
            'search_elapsed_ns': elapsed,
            'process_wall_ns': wall,
            'condition': candidate['label'],
            'result': result,
        },
    )
    return safe


def _run_critical(output: Path, conditions: list[Raw]) -> None:
    """開発用の敗着・Critical局面を固定D6と時間優先で追加診断する。"""
    positions = {str(row['id']): row for row in _positions(CRITICAL_IDS)}
    rows_out: list[Raw] = []
    for budget, stage in (('fixed6.5', 'critical-fixed65'), ('time6.5', 'critical-time65')):
        for position_id in CRITICAL_IDS:
            record = positions[position_id]
            for candidate in conditions:
                request = _request(
                    stage,
                    candidate,
                    position_id,
                    cast(list[str], record['board']),
                    str(record['to_move']),
                    budget,
                )
                receipt = _run_worker(request, output)
                rows_out.append(
                    {
                        'position_id': position_id,
                        'budget': budget,
                        'condition': candidate['label'],
                        'receipt': {
                            'process_wall_ns': receipt['process_wall_ns'],
                            'environment_ok': receipt['environment_ok'],
                            'worker': receipt['worker'],
                        },
                    }
                )
    _write_json(output / 'critical-runs.json', rows_out)


def _run_profile(output: Path, conditions: list[Raw]) -> None:
    """Stage Aのプロファイリング計測を固定D1〜D6で取得する。"""
    _run_positions(output, 'profile', conditions, _main_positions(), 'fixed6.5')


def _grouped_receipts(rows: list[Raw]) -> dict[str, dict[str, list[Raw]]]:
    """局面ID、条件、反復番号の順でreceiptをまとめる。"""
    grouped: dict[str, dict[str, list[Raw]]] = {}
    for receipt in rows:
        request = receipt['request']
        position_id = str(request['position_id'])
        condition = str(request['condition'])
        grouped.setdefault(position_id, {}).setdefault(condition, []).append(receipt)
    for pair in grouped.values():
        for receipts in pair.values():
            receipts.sort(key=lambda item: int(item['request'].get('repeat', 0)))
    return grouped


def _aggregate_condition(rows: list[Raw]) -> Raw:
    """1条件の探索量・時間・TT・メモリ・プロファイルを集計する。"""
    if not rows:
        return {'runs': 0}
    workers = [row['worker'] for row in rows]
    results = [worker['result'] for worker in workers]
    tts = [worker['tt_diagnostics'] for worker in workers]
    total_nodes = sum(int(result['nodes']) for result in results)
    total_leaves = sum(int(result['leaves']) for result in results)
    total_elapsed = sum(int(worker['search_elapsed_ns']) for worker in workers)
    total_wall = sum(int(row['process_wall_ns']) for row in rows)
    total_tt = dict(tts[0])
    for tt in tts[1:]:
        for key, value in tt.items():
            if key == 'peak_entries':
                continue
            if isinstance(value, int) and type(value) is int:
                total_tt[key] = int(total_tt.get(key, 0)) + value
            elif total_tt.get(key) != value:
                total_tt[key] = None
    total_tt['capacity'] = int(rows[0]['request']['tt_capacity'])
    total_tt['peak_entries'] = max(int(tt.get('peak_entries', 0)) for tt in tts)
    memory = [
        int(worker['peak_working_set_bytes'])
        for worker in workers
        if isinstance(worker.get('peak_working_set_bytes'), int)
    ]
    elapsed_list = [int(worker['search_elapsed_ns']) for worker in workers]
    wall_list = [int(row['process_wall_ns']) for row in rows]
    return {
        'runs': len(rows),
        'total_nodes': total_nodes,
        'total_leaves': total_leaves,
        'total_elapsed_ns': total_elapsed,
        'total_process_wall_ns': total_wall,
        'nps': total_nodes * 1e9 / total_elapsed if total_elapsed else None,
        'elapsed_ns_median': statistics.median(elapsed_list),
        'elapsed_ns_max': max(elapsed_list),
        'process_wall_ns_median': statistics.median(wall_list),
        'process_wall_ns_max': max(wall_list),
        'terminal_completion_rate': (
            sum(
                int(result['stop_reason'] in ('terminal_depth_completed', 'max_depth_completed'))
                for result in results
            )
            / len(results)
        ),
        'completed_depth_mean': statistics.mean(
            int(result['completed_depth']) for result in results
        ),
        'completed_depth_max': max(int(result['completed_depth']) for result in results),
        'all_completed_depth_6': all(int(result['completed_depth']) == 6 for result in results),
        'tt': total_tt,
        'tt_rates': tt_1._tt_rates(total_tt),
        'peak_working_set_bytes_max': max(memory) if memory else None,
        'peak_working_set_bytes_median': statistics.median(memory) if memory else None,
        'peak_working_set_measured': len(memory),
    }


def _load_stage_receipts(output: Path, stage: str) -> list[Raw]:
    """段階の正常receiptを読み込む。"""
    folder = output / 'runs' / stage
    if not folder.is_dir():
        return []
    rows: list[Raw] = []
    for path in sorted(folder.glob('*/receipt.json')):
        receipt = tt_1._read_json(path)
        if receipt.get('environment_ok') is not True or receipt.get('returncode') != 0:
            raise ValueError('invalid_receipt:' + str(path))
        rows.append(receipt)
    return rows


def _analyze_fixed(output: Path, stage: str, conditions: list[Raw]) -> Raw:
    """固定深度の候補を参照条件と照合し、総時間・ノード・TT・正しさを集計する。"""
    rows = _load_stage_receipts(output, stage)
    if not rows:
        raise ValueError('stage_receipts_required:' + stage)
    reference_label = 'tt_off'
    grouped = _grouped_receipts(rows)
    labels = [str(candidate['label']) for candidate in conditions]
    pair_rows: list[Raw] = []
    correctness: dict[str, Raw] = {}
    for label in labels:
        mismatches: list[Raw] = []
        for position_id, pair in sorted(grouped.items()):
            references = pair.get(reference_label)
            tested_list = pair.get(label)
            if not references or not tested_list:
                raise ValueError('incomplete_pair:' + position_id + ':' + label)
            if label == reference_label:
                continue
            if len(references) != len(tested_list):
                raise ValueError('repeat_count_mismatch:' + position_id + ':' + label)
            for repeat, (reference, tested) in enumerate(zip(references, tested_list)):
                ref_result = reference['worker']['result']
                our_result = tested['worker']['result']
                if (ref_result['move'], ref_result['value'], ref_result['completed_depth']) != (
                    our_result['move'],
                    our_result['value'],
                    our_result['completed_depth'],
                ):
                    mismatches.append(
                        {
                            'position_id': position_id,
                            'repeat': repeat,
                            'reference': {
                                'move': ref_result['move'],
                                'value': ref_result['value'],
                                'completed_depth': ref_result['completed_depth'],
                            },
                            'tested': {
                                'move': our_result['move'],
                                'value': our_result['value'],
                                'completed_depth': our_result['completed_depth'],
                            },
                        }
                    )
                ref_steps = {
                    int(item['depth']): item
                    for item in reference['worker']['iterations']
                    if item['completed']
                }
                our_steps = {
                    int(item['depth']): item
                    for item in tested['worker']['iterations']
                    if item['completed']
                }
                for depth in sorted(ref_steps.keys() & our_steps.keys()):
                    left, right = ref_steps[depth], our_steps[depth]
                    if (left['move'], left['value']) != (right['move'], right['value']):
                        mismatches.append(
                            {
                                'position_id': position_id,
                                'repeat': repeat,
                                'depth': depth,
                                'reference_move': left['move'],
                                'tested_move': right['move'],
                                'reference_value': left['value'],
                                'tested_value': right['value'],
                            }
                        )
                    pair_rows.append(
                        {
                            'position_id': position_id,
                            'condition': label,
                            'repeat': repeat,
                            'depth': depth,
                            'reference_move': left['move'],
                            'tested_move': right['move'],
                            'reference_value': left['value'],
                            'tested_value': right['value'],
                            'reference_nodes': left['nodes'],
                            'tested_nodes': right['nodes'],
                            'reference_elapsed_ns': left['elapsed_ns'],
                            'tested_elapsed_ns': right['elapsed_ns'],
                        }
                    )
        correctness[label] = {'mismatch_count': len(mismatches), 'mismatches': mismatches}
    aggregates: dict[str, Raw] = {}
    for label in labels:
        selected = [row for row in rows if str(row['request']['condition']) == label]
        aggregates[label] = _aggregate_condition(selected)
    ref_elapsed = int(aggregates[reference_label]['total_elapsed_ns'])
    ref_nodes = int(aggregates[reference_label]['total_nodes'])
    comparisons: dict[str, Raw] = {}
    for label in labels:
        aggregate = aggregates[label]
        elapsed = int(aggregate['total_elapsed_ns'])
        nodes = int(aggregate['total_nodes'])
        comparisons[label] = {
            'mismatch_count': correctness[label]['mismatch_count'],
            'all_completed_depth_6': aggregate['all_completed_depth_6'],
            'total_elapsed_ns': elapsed,
            'total_nodes': nodes,
            'nps': aggregate['nps'],
            'time_change_percent': (elapsed - ref_elapsed) / ref_elapsed * 100
            if ref_elapsed
            else None,
            'node_change_percent': (nodes - ref_nodes) / ref_nodes * 100 if ref_nodes else None,
            'meets_5pct_target': elapsed <= ref_elapsed * 0.95,
        }
    summary: Raw = {
        'format_version': 1,
        'experiment': EXPERIMENT,
        'stage': stage,
        'reference': reference_label,
        'positions': len(grouped),
        'conditions': aggregates,
        'correctness': correctness,
        'comparisons': comparisons,
        '_pair_rows': pair_rows,
    }
    return summary


def _select_from_fixed(summary: Raw, conditions: list[Raw], *, stage: str) -> Raw:
    """正確性を満たす候補を総時間・ノード・メモリ・単純さの順で選ぶ。"""
    comparisons = cast(dict[str, Raw], summary['comparisons'])
    eligible: list[Raw] = []
    for candidate in conditions:
        label = str(candidate['label'])
        if label == 'tt_off':
            continue
        comparison = comparisons[label]
        if comparison['mismatch_count'] != 0 or not comparison['all_completed_depth_6']:
            continue
        aggregate = summary['conditions'][label]
        eligible.append(
            {
                'label': label,
                'candidate': candidate,
                'total_elapsed_ns': int(comparison['total_elapsed_ns']),
                'total_nodes': int(comparison['total_nodes']),
                'peak_working_set_bytes_max': aggregate.get('peak_working_set_bytes_max'),
                'time_change_percent': comparison['time_change_percent'],
                'node_change_percent': comparison['node_change_percent'],
                'meets_5pct_target': comparison['meets_5pct_target'],
            }
        )
    if not eligible:
        raise ValueError('no_eligible_candidate:' + stage)
    eligible.sort(
        key=lambda item: (
            int(item['total_elapsed_ns']),
            int(item['total_nodes']),
            int(item['peak_working_set_bytes_max'] or 0),
            str(item['label']),
        )
    )
    selected_row = eligible[0]
    selected = dict(cast(Raw, selected_row['candidate']))
    selection: Raw = {
        'stage': stage,
        'rule': (
            'mismatch_count==0 and all completed D1-D6, then minimal total fixed-depth '
            'elapsed_ns, total_nodes, peak memory, label'
        ),
        'eligible': eligible,
        'selected': selected,
        'selected_label': selected_row['label'],
        'meets_5pct_target': selected_row['meets_5pct_target'],
    }
    if stage == 'structure':
        array_eligible = [
            item
            for item in eligible
            if str(item['candidate']['tt_key_mode']) in ('object', 'packed')
        ]
        if not array_eligible:
            raise ValueError('array_candidate_required')
        selection['array_key_mode'] = array_eligible[0]['candidate']['tt_key_mode']
    return selection


def _analyze_profile(summary: Raw) -> Raw:
    """Stage Aのプロファイル時間とノードあたり費用を集計する。"""
    conditions = summary['conditions']
    ref = conditions['tt_off']
    out: Raw = {'conditions': {}}
    for label, aggregate in conditions.items():
        tt = aggregate['tt']
        probes = int(tt.get('probes', 0))
        stores = int(tt.get('stores', 0))
        out['conditions'][label] = {
            'total_nodes': aggregate['total_nodes'],
            'total_elapsed_ns': aggregate['total_elapsed_ns'],
            'nps': aggregate['nps'],
            'probes': probes,
            'stores': stores,
            'stores_per_probe': stores / probes if probes else None,
            'tt_total_ns': int(tt.get('key_ns', 0))
            + int(tt.get('index_ns', 0))
            + int(tt.get('probe_ns', 0))
            + int(tt.get('store_ns', 0)),
            'tt_ns_per_node': (
                int(tt.get('key_ns', 0))
                + int(tt.get('index_ns', 0))
                + int(tt.get('probe_ns', 0))
                + int(tt.get('store_ns', 0))
            )
            / int(aggregate['total_nodes'])
            if aggregate['total_nodes']
            else None,
            'key_ns': int(tt.get('key_ns', 0)),
            'index_ns': int(tt.get('index_ns', 0)),
            'probe_ns': int(tt.get('probe_ns', 0)),
            'store_ns': int(tt.get('store_ns', 0)),
            'init_ns': int(tt.get('init_ns', 0)),
            'peak_entries': tt.get('peak_entries'),
            'collisions': tt.get('collisions'),
            'replacements': tt.get('replacements'),
            'probes_per_node': probes / int(aggregate['total_nodes'])
            if aggregate['total_nodes']
            else None,
            'nps_vs_off': (float(aggregate['nps']) / float(ref['nps']) if ref['nps'] else None),
        }
    return out


def _analyze_endgame(output: Path) -> Raw:
    """終盤fixtureを独立oracleと照合する。"""
    fixtures = json.loads((output / 'endgame-fixtures.json').read_text(encoding='utf-8'))
    if not isinstance(fixtures, list):
        raise ValueError('endgame_fixture_list_required')
    fixture_list = cast(list[Raw], fixtures)
    rows = _load_stage_receipts(output, 'endgame')
    grouped: dict[str, dict[str, Raw]] = {}
    for receipt in rows:
        request = receipt['request']
        grouped.setdefault(str(request['position_id']), {})[str(request['condition'])] = receipt
    results: list[Raw] = []
    mismatches: list[str] = []
    unverified: list[str] = []
    for fixture in fixture_list:
        position_id = str(fixture['id'])
        oracle_doc = tt_1._read_json(output / 'endgame-oracle' / (position_id + '.json'))
        oracle = oracle_doc['oracle']
        optimal: list[str] = []
        expected_value: float | None = None
        if oracle['status'] == 'complete':
            exact = oracle['result']
            optimal = [str(move) for move in exact['optimal_moves']]
            expected_value = tt_1._terminal_value(int(exact['margin']))
        for label, receipt in sorted(grouped.get(position_id, {}).items()):
            result = receipt['worker']['result']
            move = result['move']
            selected = f'{move[0]} {move[1]}' if move is not None else None
            completed = result['stop_reason'] == 'terminal_depth_completed'
            if oracle['status'] != 'complete':
                status = 'oracle_unavailable'
            elif not completed:
                status = 'search_incomplete'
            elif selected not in optimal or result['value'] != expected_value:
                status = 'mismatch'
                mismatches.append(f'{position_id}:{label}')
            else:
                status = 'match'
            if oracle['status'] != 'complete' or not completed:
                unverified.append(f'{position_id}:{label}')
            results.append(
                {
                    'position_id': position_id,
                    'condition': label,
                    'status': status,
                    'move': result['move'],
                    'value': result['value'],
                    'optimal': selected in optimal if oracle['status'] == 'complete' else None,
                    'completed_depth': result['completed_depth'],
                    'stop_reason': result['stop_reason'],
                    'nodes': result['nodes'],
                    'elapsed_ns': receipt['worker']['search_elapsed_ns'],
                }
            )
    return {
        'fixtures': len(fixture_list),
        'runs': len(results),
        'mismatch_count': len(mismatches),
        'mismatches': mismatches,
        'unverified_count': len(unverified),
        'unverified': unverified,
        'rows': results,
    }


def _analyze_timed(output: Path, stage: str) -> Raw:
    """時間制限比較を条件別に集計する。"""
    rows = _load_stage_receipts(output, stage)
    if not rows:
        return {'status': 'not_run', 'runs': 0}
    references = tt_1._load_reference([str(row['id']) for row in _main_positions()])
    by_condition: Raw = {}
    labels = sorted({str(row['request']['condition']) for row in rows})
    for label in labels:
        selected = [row for row in rows if str(row['request']['condition']) == label]
        aggregate = _aggregate_condition(selected)
        aggregate['reference_metrics'] = tt_1._reference_metrics(selected, references)
        aggregate['response_over_7s'] = sum(
            int(row['process_wall_ns']) > 7_000_000_000 for row in selected
        )
        aggregate['response_over_9_5s'] = sum(
            int(row['process_wall_ns']) > 9_500_000_000 for row in selected
        )
        aggregate['response_over_10s'] = sum(
            int(row['process_wall_ns']) > 10_000_000_000 for row in selected
        )
        aggregate['search_over_target'] = sum(
            int(row['worker']['search_elapsed_ns'])
            > (6_500_000_000 if stage in ('time65', 'holdout_time65') else 9_000_000_000)
            for row in selected
        )
        by_condition[label] = aggregate
    return {'status': 'complete', 'runs': len(rows), 'by_condition': by_condition}


def _analyze_critical(output: Path) -> Raw:
    """Critical局面を保存済み独立oracleと照合する。"""
    if not (output / 'critical-runs.json').is_file():
        return {'status': 'not_run'}
    # critical-runs.jsonは配列のため、配列を許す読み込みを行う。
    loaded = json.loads((output / 'critical-runs.json').read_text(encoding='utf-8'))
    if not isinstance(loaded, list):
        raise ValueError('critical_runs_list_required')
    rows = cast(list[Raw], loaded)
    references: dict[str, Raw] = {}
    for position_id in CRITICAL_IDS:
        receipt = tt_1._read_json(REFERENCE_DIR / f'{position_id}.json')
        row = receipt.get('row')
        if not isinstance(row, dict):
            raise ValueError('reference_row_required')
        exact = row.get('exact')
        if row.get('exact_status') != 'oracle_agrees' or not isinstance(exact, dict):
            raise ValueError('oracle_reference_required:' + position_id)
        references[position_id] = {
            'optimal_moves': [str(move) for move in exact['optimal_moves']],
            'margin': int(exact['margin']),
        }
    details: list[Raw] = []
    mismatches = 0
    incomplete = 0
    for row in rows:
        position_id = str(row['position_id'])
        receipt = cast(Raw, row['receipt'])
        worker = cast(Raw, receipt['worker'])
        result = cast(Raw, worker['result'])
        move = result['move']
        selected = f'{move[0]} {move[1]}' if move is not None else None
        reference = references[position_id]
        expected = tt_1._terminal_value(int(reference['margin']))
        completed = result['stop_reason'] in ('max_depth_completed', 'terminal_depth_completed')
        optimal = selected in reference['optimal_moves']
        value_matches = result['value'] == expected
        if not (optimal and value_matches):
            mismatches += 1
        if not completed:
            incomplete += 1
        details.append(
            {
                'position_id': position_id,
                'budget': row['budget'],
                'condition': row['condition'],
                'selected_move': selected,
                'selected_value': result['value'],
                'optimal': optimal,
                'value_matches': value_matches,
                'completed': completed,
                'completed_depth': result['completed_depth'],
                'stop_reason': result['stop_reason'],
                'nodes': result['nodes'],
                'elapsed_ns': worker['search_elapsed_ns'],
                'peak_working_set_bytes': worker['peak_working_set_bytes'],
            }
        )
    return {
        'status': 'complete',
        'rows': len(details),
        'mismatch_count': mismatches,
        'incomplete_count': incomplete,
        'details': details,
    }


def _write_stage_summary(output: Path, stage: str, summary: Raw) -> Raw:
    """共通のサマリーを保存し、段階別の選択結果を返す。"""
    conditions, _ = _stage_candidates(stage, output.parent)
    if stage in SCREENING_STAGES or stage in ('profile', 'final_fixed', 'holdout_fixed'):
        pairs = summary.pop('_pair_rows', [])
        _write_json(output / 'pairs.json', pairs)
    if stage == 'profile':
        summary['profile'] = _analyze_profile(summary)
        _write_json(output / 'summary.json', summary)
        return {}
    if stage in SCREENING_STAGES:
        selection = _select_from_fixed(summary, conditions, stage=stage)
        _write_json(output / 'summary.json', summary)
        _write_json(output / 'selection.json', selection)
        return selection
    if stage == 'endgame':
        summary['endgame'] = _analyze_endgame(output)
    elif stage in ('time65', 'time90', 'holdout_time65'):
        summary['timed'] = _analyze_timed(output, stage)
    elif stage == 'critical':
        summary['critical'] = _analyze_critical(output)
    _write_json(output / 'summary.json', summary)
    return {}


def analyze(output: Path, stage: str) -> Raw:
    """保存済み原証拠から段階のsummary.jsonとselection.jsonを再生成する。"""
    conditions, _ = _stage_candidates(stage, output.parent)
    if stage in ('endgame', 'time65', 'time90', 'holdout_time65', 'critical'):
        summary: Raw = {
            'format_version': 1,
            'experiment': EXPERIMENT,
            'stage': stage,
            'conditions': [candidate['label'] for candidate in conditions],
        }
        _write_stage_summary(output, stage, summary)
        return tt_1._read_json(output / 'summary.json')
    summary = _analyze_fixed(output, stage, conditions)
    _write_stage_summary(output, stage, summary)
    return tt_1._read_json(output / 'summary.json')


def _registration(stage: str, candidates: list[Raw], repeats: int = 1) -> Raw:
    """段階の事前登録内容を返す。"""
    return {
        'format_version': 1,
        'experiment': EXPERIMENT,
        'stage': stage,
        'mode': MODE,
        'population': POPULATION.relative_to(ROOT).as_posix(),
        'population_sha256': tt_1._file_sha(POPULATION),
        'main_position_ids': list(MAIN_IDS),
        'holdout_position_ids': list(HOLDOUT_IDS),
        'critical_position_ids': list(CRITICAL_IDS),
        'candidates': candidates,
        'budgets': {
            'fixed6.5': asdict(_policy_for('fixed6.5')),
            'endgame': asdict(_policy_for('endgame')),
            'time6.5': asdict(_policy_for('time6.5')),
            'time9.0': asdict(_policy_for('time9.0')),
        },
        'selection_rule': (
            'screening: mismatch_count==0 and all completed D1-D6; then minimal total '
            'fixed-depth search elapsed_ns, total_nodes, peak memory, label. '
            'target: fixed-depth total search time <= 95% of tt_off.'
        ),
        'final_targets': {
            'fixed_depth_accuracy': 'D1-D6 move, value, completed_depth match tt_off',
            'time65': 'internal 6.5s, response target 7s, external limit 10s',
            'time90': 'internal 9s, response target 9.5s, external limit 10s',
            'endgame': 'independent oracle match',
        },
        'workers': 1,
        'require_ac': True,
        'cpu_ratio_limit': CPU_RATIO_LIMIT,
        'endgame_limits': ENDGAME_LIMITS,
        'repeats': repeats,
        'source_manifest': _source_manifest(),
    }


def run(output: Path, stage: str, repeats: int = 1) -> int:
    """登録を固定し、指定段階を1ワーカーで実行して集計する。"""
    output.mkdir(parents=True, exist_ok=True)
    conditions, _ = _stage_candidates(stage, output.parent)
    registration = _registration(stage, conditions, repeats)
    with _lease(output / 'run.lock'):
        reg_path = output / 'registration.json'
        if reg_path.is_file():
            if tt_1._read_json(reg_path) != registration:
                raise ValueError('registration_changed')
        else:
            _write_json(reg_path, registration)
            _write_json(
                output / 'launch.json',
                {
                    'started_at': tt_1._now(),
                    'argv': sys.argv,
                    'python': sys.version,
                    'executable': sys.executable,
                    'platform': platform.platform(),
                    'computer': platform.node(),
                },
            )
        with environment.Environment(output, POWER, stage='tt-2').hold():
            if stage == 'profile':
                _run_profile(output, conditions)
            elif stage in SCREENING_STAGES:
                _run_positions(output, stage, conditions, _main_positions(), 'fixed6.5', repeats)
            elif stage == 'final_fixed':
                _run_positions(output, stage, conditions, _main_positions(), 'fixed6.5', repeats)
            elif stage == 'holdout_fixed':
                _run_positions(output, stage, conditions, _holdout_positions(), 'fixed6.5', repeats)
            elif stage == 'endgame':
                _run_endgame(output, conditions)
            elif stage == 'time65':
                _run_positions(output, stage, conditions, _main_positions(), 'time6.5', repeats)
            elif stage == 'time90':
                if _run_time9_safe(output, conditions):
                    _run_positions(output, stage, conditions, _main_positions(), 'time9.0', repeats)
                else:
                    _write_json(
                        output / 'time90-preflight' / 'skipped.json',
                        {'reason': 'time90_safety_preflight_failed', 'at': tt_1._now()},
                    )
            elif stage == 'holdout_time65':
                _run_positions(output, stage, conditions, _holdout_positions(), 'time6.5', repeats)
            elif stage == 'critical':
                _run_critical(output, conditions)
            else:
                raise ValueError('unknown_stage:' + stage)
        analyze(output, stage)
    return 0


def main() -> int:
    """CLI入口。worker・run・analyzeを分ける。"""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest='command', required=True)
    worker = subparsers.add_parser('worker')
    worker.add_argument('--request', type=Path, required=True)
    run_parser = subparsers.add_parser('run')
    run_parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    run_parser.add_argument('--repeats', type=int, default=1)
    run_parser.add_argument(
        '--stage',
        required=True,
        choices=(
            'profile',
            'capacity',
            'structure',
            'replacement',
            'threshold',
            'final_fixed',
            'holdout_fixed',
            'endgame',
            'time65',
            'time90',
            'holdout_time65',
            'critical',
        ),
    )
    analyze_parser = subparsers.add_parser('analyze')
    analyze_parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    analyze_parser.add_argument('--stage', required=True)
    args = parser.parse_args()
    if args.command == 'worker':
        return _worker(args.request)
    if args.command == 'analyze':
        analyze(args.output, args.stage)
        return 0
    if args.repeats < 1 or args.repeats > 10:
        raise ValueError('invalid_repeats')
    return run(args.output, args.stage, args.repeats)


if __name__ == '__main__':
    raise SystemExit(main())
