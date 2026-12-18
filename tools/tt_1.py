"""TT-1の正確性・性能検証を、独立プロセスと原証拠保存で実行・再集計する。"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import asdict
from datetime import UTC, datetime
import hashlib
import json
import platform
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, cast

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tools import experiment_environment as environment
from tools import search_quality
from tools.development_pairs import _lease
from tools.experiment_environment import PowerPolicy, _event_id, _sample, stop_reason
from tools.phase7_longrun_os import replace_json

Raw = dict[str, Any]

ROOT = Path(__file__).resolve().parents[1]
POPULATION = ROOT / 'benchmark_sets/search_quality/20261215-01/development.json'
REFERENCE_DIR = (
    ROOT
    / 'evaluation_results/worktrees/main-integration/evaluation_results'
    / 'search-quality/20261215-01/development'
)
DEFAULT_OUTPUT = ROOT / 'evaluation_results/tt-1/20261218-01'
MODE = 'adap-d3-ekh-m1'
TT_OFF = 0
TT_ON = 4096
POWER = PowerPolicy(battery_stop_percent=20, require_ac=True)
CPU_RATIO_LIMIT = 1.20
CONDITIONS = {'tt_off': TT_OFF, 'tt_on': TT_ON}
ENDGAME_LIMITS = {'max_nodes': 20_000_000, 'max_seconds': 30.0}
PASS_ROWS: ai_engine.BoardRows = (
    'BBBBWBBB',
    'BBWWWWBB',
    'BBWBWWWB',
    'BWBBBBWB',
    'WWWWBWBB',
    'BWBBBBWB',
    'BBBBBBBB',
    'BWWBEWWE',
)
DEV_MAIN_IDS = (
    'SQ-081',
    'SQ-082',
    'SQ-083',
    'SQ-084',
    'SQ-065',
    'SQ-066',
    'SQ-067',
    'SQ-068',
    'SQ-049',
    'SQ-050',
    'SQ-051',
    'SQ-052',
    'SQ-033',
    'SQ-034',
    'SQ-035',
    'SQ-036',
    'SQ-017',
    'SQ-018',
    'SQ-019',
    'SQ-020',
    'SQ-001',
    'SQ-002',
    'SQ-003',
    'SQ-004',
)


def _now() -> str:
    """UTCのISO-8601時刻を返す。"""
    return datetime.now(UTC).isoformat()


def _file_sha(path: Path) -> str:
    """実ファイルbytesのSHA-256を返す。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bytes_sha(data: bytes) -> str:
    """bytesのSHA-256を返す。"""
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path) -> Raw:
    """UTF-8 JSONオブジェクトを読み込む。"""
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError(f'json_object_required:{path}')
    return cast(Raw, value)


def _json_bytes(value: object) -> bytes:
    """ソート済みキー・改行付きの再現可能なJSON bytesを返す。"""
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + '\n'
    ).encode('utf-8')


def _write_json(path: Path, value: object) -> None:
    """原子的にJSONを保存する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(path, value)


def _source_manifest() -> dict[str, str]:
    """実行コード・設定・局面集合の実bytesハッシュを返す。"""
    files = [
        *sorted((ROOT / 'harness').glob('*.py')),
        *sorted((ROOT / 'reversi_player').glob('*.py')),
        *sorted((ROOT / 'reversi_player').glob('*.json')),
        ROOT / 'tools/tt_1.py',
        ROOT / 'tools/search_quality.py',
        ROOT / 'tools/experiment_environment.py',
        ROOT / 'tools/development_pairs.py',
        ROOT / 'tools/phase7_longrun_os.py',
        ROOT / 'baselines/manual_mt_v1/manifest.json',
        ROOT / 'baselines/manual_mt_v1/response_config.json',
        POPULATION,
    ]
    return {path.relative_to(ROOT).as_posix(): _file_sha(path) for path in files}


def _main_positions() -> list[Raw]:
    """開発72局面から、空き数層ごとにID順先頭4件の計24件を返す。"""
    data = _read_json(POPULATION)
    positions = data.get('positions')
    if not isinstance(positions, list):
        raise ValueError('positions_required')
    grouped: dict[int, list[Raw]] = {}
    for item in positions:
        if not isinstance(item, dict):
            raise ValueError('position_object_required')
        record = cast(Raw, item)
        grouped.setdefault(int(record['empties']), []).append(record)
    selected: list[Raw] = []
    for empties in sorted(grouped):
        selected.extend(sorted(grouped[empties], key=lambda row: str(row['id']))[:4])
    if tuple(str(row['id']) for row in selected) != DEV_MAIN_IDS:
        raise ValueError('development_selection_changed')
    return selected


def _playout(seed: int, empties: int) -> tuple[ai_engine.BoardRows, str]:
    """固定seedの合法履歴から終盤局面を作る。"""
    rng = random.Random(seed)
    rows: ai_engine.BoardRows = referee.INITIAL_ROWS
    turn = 'B'
    while sum(row.count('E') for row in rows) > empties:
        moves = tuple(referee.legal_moves(rows, turn))
        other = 'W' if turn == 'B' else 'B'
        if moves:
            rows = referee.apply_move(rows, turn, rng.choice(moves))
        turn = other
    return rows, turn


def _endgame_fixtures() -> list[Raw]:
    """Stage C用の合成・開発終盤局面を返す。"""
    development = {str(row['id']): row for row in _main_positions()}
    cases = [
        ('E2-pass', PASS_ROWS, 'W', 'root legal, pass in child'),
        (
            str(development['SQ-081']['id']),
            tuple(development['SQ-081']['board']),
            str(development['SQ-081']['to_move']),
            'development',
        ),
    ]
    for label, seed, empties, reason in (
        ('E6-tie', 18, 6, 'reachable tie'),
        ('E8-tie', 15, 8, 'reachable tie'),
        ('E10-tie', 29, 10, 'reachable tie'),
        ('E12', 40, 12, 'reachable low branching'),
    ):
        rows, color = _playout(seed, empties)
        cases.append((label, rows, color, reason))
    return [
        {
            'id': label,
            'board': list(rows),
            'to_move': color,
            'empties': sum(row.count('E') for row in rows),
            'source': reason,
        }
        for label, rows, color, reason in cases
    ]


def _peak_working_set() -> int | None:
    """Windows APIで現プロセスのピーク作業セットbytesを返す。"""
    if sys.platform != 'win32':
        return None

    class _Counters(ctypes.Structure):
        _fields_ = [
            ('cb', wintypes.DWORD),
            ('PageFaultCount', wintypes.DWORD),
            ('PeakWorkingSetSize', ctypes.c_size_t),
            ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
            ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t),
            ('PeakPagefileUsage', ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_Counters),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    counters = _Counters()
    counters.cb = ctypes.sizeof(_Counters)
    if not psapi.GetProcessMemoryInfo(
        kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    ):
        return None
    return int(counters.PeakWorkingSetSize)


def _policy_for(budget: str) -> timed_search.ResponsePolicy:
    """段階ごとの固定時間予算を返す。"""
    if budget == 'fixed6.5':
        return timed_search.ResponsePolicy(
            target_ns=7_000_000_000,
            new_depth_margin_ns=1_000_000_000,
            stop_margin_ns=500_000_000,
            max_depth=6,
            research_depth=6,
        )
    if budget == 'endgame':
        return timed_search.ResponsePolicy(
            target_ns=9_900_000_000,
            new_depth_margin_ns=500_000_000,
            stop_margin_ns=100_000_000,
            research_depth='time',
        )
    if budget == 'time6.5':
        return timed_search.ResponsePolicy(research_depth='time')
    if budget == 'time9.0':
        return timed_search.ResponsePolicy(
            target_ns=9_500_000_000,
            new_depth_margin_ns=1_000_000_000,
            stop_margin_ns=510_000_000,
            research_depth='time',
        )
    raise ValueError('unknown_budget:' + budget)


def _legal(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """独立refereeの合法手列挙を返す。"""
    return tuple(referee.legal_moves(rows, color))


def _worker(request_path: Path) -> int:
    """独立プロセスで1探索を実行し、JSONだけをstdoutへ出す。"""
    request = _read_json(request_path)
    board = request.get('board')
    if not isinstance(board, list) or any(not isinstance(row, str) for row in board):
        raise ValueError('invalid_request_board')
    rows = tuple(board)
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
    )
    elapsed_ns = time.perf_counter_ns() - started
    payload: Raw = {
        'request_id': request['run_id'],
        'stage': request['stage'],
        'position_id': request['position_id'],
        'condition': request['condition'],
        'budget': budget,
        'tt_capacity': capacity,
        'mode': MODE,
        'policy': asdict(policy),
        'result': asdict(result),
        'iterations': [asdict(item) for item in iterations],
        'ordering': asdict(ordering),
        'tt_diagnostics': asdict(stats),
        'search_elapsed_ns': elapsed_ns,
        'peak_working_set_bytes': _peak_working_set(),
        'python': sys.version,
        'executable': sys.executable,
    }
    print(json.dumps(payload, ensure_ascii=False, allow_nan=False), flush=True)
    return 0


def _run_worker(request: Raw, output: Path) -> Raw:
    """環境を前後確認し、原stdout/stderrを保存して1探索を実行する。"""
    stage = str(request['stage'])
    run_id = str(request['run_id'])
    base = output / 'runs' / stage / run_id
    receipt_path = base / 'receipt.json'
    request_bytes = _json_bytes(request)
    request_sha = _bytes_sha(request_bytes)
    if receipt_path.is_file():
        existing = _read_json(receipt_path)
        if existing.get('request_sha256') == request_sha and existing.get('environment_ok') is True:
            if _file_sha(base / 'stdout.txt') == existing.get('stdout_sha256') and _file_sha(
                base / 'stderr.txt'
            ) == existing.get('stderr_sha256'):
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
            'tools.tt_1',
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
        'stdout_sha256': _bytes_sha(completed.stdout),
        'stderr_sha256': _bytes_sha(completed.stderr),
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
    condition: str,
    position_id: str,
    board: list[str],
    to_move: str,
    budget: str,
) -> Raw:
    """1探索の固定requestを作る。"""
    return {
        'run_id': f'{position_id}-{condition}',
        'stage': stage,
        'position_id': position_id,
        'condition': condition,
        'budget': budget,
        'tt_capacity': CONDITIONS[condition],
        'mode': MODE,
        'board': board,
        'to_move': to_move,
    }


def _run_fixed(output: Path) -> None:
    """Stage B/Dの固定深度D1〜D6・6.5秒上限を条件順を回転して取得する。"""
    positions = _main_positions()
    for index, record in enumerate(positions):
        names = ('tt_off', 'tt_on') if index % 2 == 0 else ('tt_on', 'tt_off')
        for condition in names:
            request = _request(
                'fixed',
                condition,
                str(record['id']),
                cast(list[str], record['board']),
                str(record['to_move']),
                'fixed6.5',
            )
            receipt = _run_worker(request, output)
            print(
                'fixed',
                record['id'],
                condition,
                receipt['worker']['result']['completed_depth'],
                flush=True,
            )


def _run_endgame(output: Path) -> None:
    """Stage Cの独立oracleとTT無効・有効の終盤完全読みを取得する。"""
    fixtures = _endgame_fixtures()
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
            {
                'fixture': fixture,
                'limits': ENDGAME_LIMITS,
                'oracle': oracle,
            },
        )
        oracle_rows.append({'id': fixture['id'], **oracle})
    _write_json(output / 'endgame-oracle' / 'summary.json', oracle_rows)
    for index, fixture in enumerate(fixtures):
        names = ('tt_off', 'tt_on') if index % 2 == 0 else ('tt_on', 'tt_off')
        for condition in names:
            request = _request(
                'endgame',
                condition,
                str(fixture['id']),
                cast(list[str], fixture['board']),
                str(fixture['to_move']),
                'endgame',
            )
            receipt = _run_worker(request, output)
            print(
                'endgame',
                fixture['id'],
                condition,
                receipt['worker']['result']['stop_reason'],
                flush=True,
            )


def _run_timed(output: Path, budget: str, stage: str) -> None:
    """Stage Eの同一時間条件を条件順と局面順の偏りを抑えて取得する。"""
    positions = _main_positions()
    for index, record in enumerate(positions):
        names = ('tt_off', 'tt_on') if index % 2 == 0 else ('tt_on', 'tt_off')
        for condition in names:
            request = _request(
                stage,
                condition,
                str(record['id']),
                cast(list[str], record['board']),
                str(record['to_move']),
                budget,
            )
            receipt = _run_worker(request, output)
            print(
                stage,
                record['id'],
                condition,
                receipt['worker']['result']['completed_depth'],
                flush=True,
            )


def _run_time9_safe(output: Path) -> bool:
    """9秒条件の前に1探索の安全性を確認し、失敗時は本測定を行わない。"""
    record = _main_positions()[0]
    request = _request(
        'time90-preflight',
        'tt_on',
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
        and receipt['stderr_sha256'] == _bytes_sha(b'')
    )
    _write_json(
        output / 'time90-preflight' / 'result.json',
        {
            'safe': safe,
            'search_elapsed_ns': elapsed,
            'process_wall_ns': wall,
            'result': result,
        },
    )
    return safe


def _cancel_9s(output: Path) -> None:
    """9秒条件を安全確認できず中止した記録を残す。"""
    _write_json(
        output / 'time90-preflight' / 'skipped.json',
        {
            'reason': 'time90_safety_preflight_failed',
            'at': _now(),
        },
    )


def _load_reference(ids: list[str]) -> dict[str, Raw]:
    """開発用参照をexact-discとW0-D8の尺度を混ぜずに読み込む。"""
    references: dict[str, Raw] = {}
    for position_id in ids:
        path = REFERENCE_DIR / f'{position_id}.json'
        if not path.is_file():
            continue
        receipt = _read_json(path)
        row = receipt.get('row')
        if not isinstance(row, dict) or receipt.get('sha256') != search_quality._row_digest(row):
            raise ValueError('reference_digest_mismatch:' + str(path))
        typed = cast(Raw, row)
        exact = typed.get('exact')
        if typed.get('exact_status') == 'oracle_agrees' and isinstance(exact, dict):
            values = exact.get('move_values')
            if isinstance(values, dict):
                references[position_id] = {
                    'kind': 'exact_disc_margin',
                    'values': {str(k): float(v) for k, v in values.items()},
                    'source': path.relative_to(ROOT).as_posix(),
                }
        elif typed.get('stratum') == 'early_mid':
            fixed = typed.get('fixed_root_values')
            if isinstance(fixed, list):
                values = search_quality._depth_values(fixed, 8)
                if len(values) == len(fixed) and values:
                    references[position_id] = {
                        'kind': 'w0_d8',
                        'values': values,
                        'source': path.relative_to(ROOT).as_posix(),
                    }
    return references


def _load_receipts(output: Path, stage: str) -> list[Raw]:
    """段階の正常receiptを位置ID順で読み込む。"""
    folder = output / 'runs' / stage
    if not folder.is_dir():
        return []
    rows: list[Raw] = []
    for path in sorted(folder.glob('*/receipt.json')):
        receipt = _read_json(path)
        if receipt.get('environment_ok') is not True or receipt.get('returncode') != 0:
            raise ValueError('invalid_receipt:' + str(path))
        rows.append(receipt)
    return rows


def _terminal_value(margin: int) -> float:
    """終局石差をW0終局評価値へ変換する。"""
    if margin > 0:
        return float(1000 + margin)
    if margin < 0:
        return float(-1000 + margin)
    return 0.0


def _tt_rates(tt: Raw) -> Raw:
    """TT診断の分母付き率を返す。"""
    probes = int(tt.get('probes', 0))
    valid_hits = int(tt.get('exact', 0)) + int(tt.get('lower', 0)) + int(tt.get('upper', 0))
    return {
        'probe_hit_rate': valid_hits / probes if probes else None,
        'state_hit_rate': int(tt.get('state_hits', 0)) / probes if probes else None,
        'depth_hit_rate': int(tt.get('depth_hits', 0)) / probes if probes else None,
        'value_reuses': valid_hits,
        'pruning_bound_reuses': int(tt.get('lower', 0)) + int(tt.get('upper', 0)),
        'pruning_bound_share': (
            (int(tt.get('lower', 0)) + int(tt.get('upper', 0))) / probes if probes else None
        ),
    }


def _aggregate_condition(rows: list[Raw], include_depth: bool = False) -> Raw:
    """1条件の探索量・時間・TT・メモリを集計する。"""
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
    total_tt['capacity'] = TT_ON if rows[0]['request']['condition'] == 'tt_on' else TT_OFF
    total_tt['peak_entries'] = max(int(tt.get('peak_entries', 0)) for tt in tts)
    memory = [
        int(worker['peak_working_set_bytes'])
        for worker in workers
        if isinstance(worker.get('peak_working_set_bytes'), int)
    ]
    elapsed_list = [int(worker['search_elapsed_ns']) for worker in workers]
    wall_list = [int(row['process_wall_ns']) for row in rows]
    summary: Raw = {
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
            sum(int(result['stop_reason'] == 'terminal_depth_completed') for result in results)
            / len(results)
        ),
        'completed_depth_mean': statistics.mean(
            int(result['completed_depth']) for result in results
        ),
        'completed_depth_max': max(int(result['completed_depth']) for result in results),
        'tt': total_tt,
        'tt_rates': _tt_rates(total_tt),
        'peak_working_set_bytes_max': max(memory) if memory else None,
        'peak_working_set_bytes_median': statistics.median(memory) if memory else None,
        'peak_working_set_measured': len(memory),
    }
    if include_depth:
        by_depth: dict[str, Raw] = {}
        for depth in range(1, 7):
            nodes: list[int] = []
            elapsed: list[int] = []
            completed = 0
            for worker in workers:
                for item in worker['iterations']:
                    if item['depth'] == depth and item['completed']:
                        completed += 1
                        nodes.append(int(item['nodes']))
                        elapsed.append(int(item['elapsed_ns']))
            by_depth[str(depth)] = {
                'completed_runs': completed,
                'nodes_total': sum(nodes),
                'nodes_mean': statistics.mean(nodes) if nodes else None,
                'elapsed_ns_total': sum(elapsed),
                'elapsed_ns_median': statistics.median(elapsed) if elapsed else None,
            }
        summary['by_depth'] = by_depth
    return summary


def _analyze_fixed(rows: list[Raw]) -> Raw:
    """Stage B/Dの固定深度比較・再集計を返す。"""
    grouped: dict[str, dict[str, Raw]] = {}
    for receipt in rows:
        request = receipt['request']
        grouped.setdefault(str(request['position_id']), {})[str(request['condition'])] = receipt
    comparisons: list[Raw] = []
    mismatches: list[Raw] = []
    depth_comparisons: list[Raw] = []
    for position_id, pair in sorted(grouped.items()):
        if set(pair) != {'tt_off', 'tt_on'}:
            raise ValueError('incomplete_fixed_pair:' + position_id)
        off, on = pair['tt_off'], pair['tt_on']
        off_result, on_result = off['worker']['result'], on['worker']['result']
        comparisons.append(
            {
                'position_id': position_id,
                'off': {
                    'move': off_result['move'],
                    'value': off_result['value'],
                    'completed_depth': off_result['completed_depth'],
                    'stop_reason': off_result['stop_reason'],
                    'nodes': off_result['nodes'],
                    'elapsed_ns': off['worker']['search_elapsed_ns'],
                },
                'on': {
                    'move': on_result['move'],
                    'value': on_result['value'],
                    'completed_depth': on_result['completed_depth'],
                    'stop_reason': on_result['stop_reason'],
                    'nodes': on_result['nodes'],
                    'elapsed_ns': on['worker']['search_elapsed_ns'],
                },
            }
        )
        off_steps = {
            int(item['depth']): item for item in off['worker']['iterations'] if item['completed']
        }
        on_steps = {
            int(item['depth']): item for item in on['worker']['iterations'] if item['completed']
        }
        for depth in sorted(off_steps.keys() & on_steps.keys()):
            left, right = off_steps[depth], on_steps[depth]
            row = {
                'position_id': position_id,
                'depth': depth,
                'off_move': left['move'],
                'on_move': right['move'],
                'off_value': left['value'],
                'on_value': right['value'],
                'off_nodes': left['nodes'],
                'on_nodes': right['nodes'],
                'off_elapsed_ns': left['elapsed_ns'],
                'on_elapsed_ns': right['elapsed_ns'],
                'node_ratio': int(right['nodes']) / int(left['nodes']) if left['nodes'] else None,
                'elapsed_ratio': (
                    int(right['elapsed_ns']) / int(left['elapsed_ns'])
                    if left['elapsed_ns']
                    else None
                ),
            }
            depth_comparisons.append(row)
            if (left['move'], left['value']) != (right['move'], right['value']):
                mismatches.append(row)
    by_condition = {
        condition: _aggregate_condition(
            [row for row in rows if row['request']['condition'] == condition], include_depth=True
        )
        for condition in ('tt_off', 'tt_on')
    }
    node_ratios = [
        float(row['node_ratio']) for row in depth_comparisons if row['node_ratio'] is not None
    ]
    elapsed_ratios = [
        float(row['elapsed_ratio']) for row in depth_comparisons if row['elapsed_ratio'] is not None
    ]
    off_total = int(by_condition['tt_off']['total_nodes'])
    on_total = int(by_condition['tt_on']['total_nodes'])
    off_time = int(by_condition['tt_off']['total_elapsed_ns'])
    on_time = int(by_condition['tt_on']['total_elapsed_ns'])
    return {
        'positions': len(grouped),
        'mismatches': mismatches,
        'mismatch_count': len(mismatches),
        'by_condition': by_condition,
        'total_node_change_percent': (on_total - off_total) / off_total * 100
        if off_total
        else None,
        'total_time_change_percent': (on_time - off_time) / off_time * 100 if off_time else None,
        'completed_depth_pairs': len(depth_comparisons),
        'depth_node_ratio_median': statistics.median(node_ratios) if node_ratios else None,
        'depth_elapsed_ratio_median': statistics.median(elapsed_ratios) if elapsed_ratios else None,
        'per_position': comparisons,
        'depth_pairs': depth_comparisons,
    }


def _analyze_endgame(output: Path) -> Raw:
    """Stage Cのoracle照合結果を返す。"""
    fixtures = json.loads((output / 'endgame-fixtures.json').read_text(encoding='utf-8'))
    if not isinstance(fixtures, list):
        raise ValueError('endgame_fixture_list_required')
    fixture_list = cast(list[Raw], fixtures)
    grouped: dict[str, dict[str, Raw]] = {}
    for receipt in _load_receipts(output, 'endgame'):
        request = receipt['request']
        grouped.setdefault(str(request['position_id']), {})[str(request['condition'])] = receipt
    rows: list[Raw] = []
    mismatches: list[str] = []
    unverified: list[str] = []
    for fixture in fixture_list:
        position_id = str(fixture['id'])
        oracle_doc = _read_json(output / 'endgame-oracle' / (position_id + '.json'))
        oracle = oracle_doc['oracle']
        pair = grouped.get(position_id, {})
        row: Raw = {
            'id': position_id,
            'empties': fixture['empties'],
            'source': fixture['source'],
            'oracle_status': oracle['status'],
            'oracle_reason': oracle.get('reason'),
            'oracle_optimal_moves': None,
            'oracle_margin': None,
            'conditions': {},
        }
        if oracle['status'] == 'complete':
            exact = oracle['result']
            optimal = [str(move) for move in exact['optimal_moves']]
            expected_value = _terminal_value(int(exact['margin']))
            row['oracle_optimal_moves'] = optimal
            row['oracle_margin'] = exact['margin']
            row['oracle_nodes'] = exact['nodes']
            row['oracle_elapsed_ns'] = exact['elapsed_ns']
        for condition in ('tt_off', 'tt_on'):
            selected_receipt = pair.get(condition)
            if selected_receipt is None:
                row['conditions'][condition] = {'status': 'missing'}
                continue
            result = selected_receipt['worker']['result']
            selected = (
                f'{result["move"][0]} {result["move"][1]}' if result['move'] is not None else None
            )
            completed = result['stop_reason'] == 'terminal_depth_completed'
            if oracle['status'] != 'complete':
                status = 'oracle_unavailable'
            elif not completed:
                status = 'search_incomplete'
            elif selected not in optimal or result['value'] != expected_value:
                status = 'mismatch'
                mismatches.append(f'{position_id}:{condition}')
            else:
                status = 'match'
            if oracle['status'] != 'complete' or not completed:
                unverified.append(f'{position_id}:{condition}')
            row['conditions'][condition] = {
                'status': status,
                'move': result['move'],
                'value': result['value'],
                'completed_depth': result['completed_depth'],
                'stop_reason': result['stop_reason'],
                'optimal': selected in optimal if oracle['status'] == 'complete' else None,
                'nodes': result['nodes'],
                'elapsed_ns': selected_receipt['worker']['search_elapsed_ns'],
                'tt': selected_receipt['worker']['tt_diagnostics'],
            }
        rows.append(row)
    return {
        'fixtures': len(rows),
        'mismatch_count': len(mismatches),
        'mismatches': mismatches,
        'unverified_count': len(unverified),
        'unverified': unverified,
        'rows': rows,
    }


def _reference_metrics(rows: list[Raw], references: dict[str, Raw]) -> Raw:
    """参照が揃う局面だけを尺度別に集計する。"""
    groups: dict[str, list[Raw]] = {}
    for receipt in rows:
        position_id = str(receipt['request']['position_id'])
        reference = references.get(position_id)
        if reference is None:
            continue
        move = receipt['worker']['result']['move']
        selected = (
            (int(move[0]), int(move[1])) if isinstance(move, list) and len(move) == 2 else None
        )
        scored = search_quality.metrics(selected, {}, reference['values'])
        if scored.get('status') != 'scored':
            continue
        groups.setdefault(str(reference['kind']), []).append(
            {
                'position_id': position_id,
                'regret': scored['regret'],
                'match': scored['best_move_accuracy'] is True,
            }
        )
    result: Raw = {}
    for kind, samples in sorted(groups.items()):
        regrets = [float(item['regret']) for item in samples]
        result[kind] = {
            'scored_positions': len(samples),
            'match_count': sum(1 for item in samples if item['match']),
            'match_rate': sum(1 for item in samples if item['match']) / len(samples),
            'mean_regret': statistics.mean(regrets),
            'median_regret': statistics.median(regrets),
            'max_regret': max(regrets),
        }
    return result


def _analyze_timed(output: Path, stage: str, references: dict[str, Raw]) -> Raw:
    """Stage Eの時間制限比較を集計する。"""
    rows = _load_receipts(output, stage)
    if not rows:
        return {'status': 'not_run', 'runs': 0}
    by_condition: Raw = {}
    for condition in ('tt_off', 'tt_on'):
        selected = [row for row in rows if row['request']['condition'] == condition]
        aggregate = _aggregate_condition(selected)
        aggregate['reference_metrics'] = _reference_metrics(selected, references)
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
            > (6_500_000_000 if stage == 'time65' else 9_000_000_000)
            for row in selected
        )
        by_condition[condition] = aggregate
    return {'status': 'complete', 'runs': len(rows), 'by_condition': by_condition}


def _markdown(summary: Raw) -> str:
    """要約Markdownを生成する。"""
    lines = ['# TT-1 集計要約', '', '## 固定深度D1〜D6（6.5秒上限）', '']
    fixed = summary.get('fixed', {})
    if fixed:
        lines.append(f'- 局面数: {fixed["positions"]}')
        lines.append(f'- 値・着手不一致: {fixed["mismatch_count"]}')
        lines.append(f'- TT OFF→ON 総ノード変化: {fixed["total_node_change_percent"]:.2f}%')
        lines.append(f'- TT OFF→ON 総探索時間変化: {fixed["total_time_change_percent"]:.2f}%')
        for condition in ('tt_off', 'tt_on'):
            row = fixed['by_condition'][condition]
            rates = row['tt_rates']
            lines.append(
                f'- {condition}: nodes={row["total_nodes"]}, elapsed={row["total_elapsed_ns"] / 1e9:.2f}s, '
                f'probe_hit={rates["probe_hit_rate"]}, peak_memory={row["peak_working_set_bytes_max"]}'
            )
    lines.extend(['', '## 終盤oracle照合', ''])
    endgame = summary.get('endgame', {})
    if endgame:
        lines.append(f'- 局面数: {endgame["fixtures"]}')
        lines.append(f'- 不一致: {endgame["mismatch_count"]}')
        lines.append(f'- 未照合: {endgame["unverified_count"]}')
    lines.extend(['', '## 時間制限比較', ''])
    for stage in ('time65', 'time90'):
        timed = summary.get(stage, {})
        lines.append(f'### {stage}')
        if timed.get('status') != 'complete':
            lines.append(f'- 状態: {timed.get("status")}')
            continue
        for condition in ('tt_off', 'tt_on'):
            row = timed['by_condition'][condition]
            lines.append(
                f'- {condition}: depth_mean={row["completed_depth_mean"]:.3f}, '
                f'terminal_rate={row["terminal_completion_rate"]:.3f}, '
                f'nodes={row["total_nodes"]}, nps={row["nps"]:.1f}, '
                f'peak_memory={row["peak_working_set_bytes_max"]}'
            )
    lines.append('')
    return '\n'.join(lines)


def analyze(output: Path) -> Raw:
    """保存済み原証拠からsummary.jsonとsummary.mdを再生成する。"""
    fixed_rows = _load_receipts(output, 'fixed')
    if not fixed_rows:
        raise ValueError('fixed_receipts_required')
    references = _load_reference([str(row['id']) for row in _main_positions()])
    summary: Raw = {
        'format_version': 1,
        'experiment': 'tt-1-20261218-01',
        'generated_at': _now(),
        'analysis_definitions': {
            'fixed_cap': 'D1-D6, internal stop 6.5s, same-depth completed iterations compared',
            'node_change': '(tt_on_total - tt_off_total) / tt_off_total * 100',
            'time_change': '(tt_on_total - tt_off_total) / tt_off_total * 100',
            'probe_hit_rate': '(exact + lower + upper) / probes',
            'pruning_bound_share': '(lower + upper) / probes',
            'nps': 'total visited nodes / total search elapsed seconds',
            'memory': 'independent child process peak working set bytes',
            'reference_scales': 'exact_disc_margin and w0_d8 are reported separately',
        },
        'reference_positions': {
            key: {'kind': value['kind'], 'source': value['source']}
            for key, value in references.items()
        },
        'fixed': _analyze_fixed(fixed_rows),
        'endgame': _analyze_endgame(output),
        'time65': _analyze_timed(output, 'time65', references),
        'time90': _analyze_timed(output, 'time90', references),
    }
    _write_json(output / 'summary.json', summary)
    (output / 'summary.md').write_text(_markdown(summary), encoding='utf-8')
    return summary


def run(output: Path, stages: set[str]) -> int:
    """登録を固定し、指定段階を1ワーカーで実行して集計する。"""
    output.mkdir(parents=True, exist_ok=True)
    manifest = _source_manifest()
    registration: Raw = {
        'format_version': 1,
        'experiment': 'tt-1-20261218-01',
        'population': POPULATION.relative_to(ROOT).as_posix(),
        'population_sha256': _file_sha(POPULATION),
        'main_position_ids': list(DEV_MAIN_IDS),
        'reference_dir': REFERENCE_DIR.relative_to(ROOT).as_posix(),
        'mode': MODE,
        'conditions': CONDITIONS,
        'budgets': {
            'fixed6.5': asdict(_policy_for('fixed6.5')),
            'endgame': asdict(_policy_for('endgame')),
            'time6.5': asdict(_policy_for('time6.5')),
            'time9.0': asdict(_policy_for('time9.0')),
        },
        'workers': 1,
        'require_ac': True,
        'cpu_ratio_limit': CPU_RATIO_LIMIT,
        'endgame_limits': ENDGAME_LIMITS,
        'source_manifest': manifest,
    }
    with _lease(output / 'run.lock'):
        reg_path = output / 'registration.json'
        if reg_path.is_file():
            if _read_json(reg_path) != registration:
                raise ValueError('registration_changed')
        else:
            _write_json(reg_path, registration)
            _write_json(
                output / 'launch.json',
                {
                    'started_at': _now(),
                    'argv': sys.argv,
                    'python': sys.version,
                    'executable': sys.executable,
                    'platform': platform.platform(),
                    'computer': platform.node(),
                },
            )
        with environment.Environment(output, POWER, stage='tt-1').hold():
            if 'fixed' in stages:
                _run_fixed(output)
            if 'endgame' in stages:
                _run_endgame(output)
            if 'time65' in stages:
                _run_timed(output, 'time6.5', 'time65')
            if 'time90' in stages:
                if _run_time9_safe(output):
                    _run_timed(output, 'time9.0', 'time90')
                else:
                    _cancel_9s(output)
        if _load_receipts(output, 'fixed'):
            analyze(output)
    return 0


def main() -> int:
    """CLI入口。workerと親実行を分ける。"""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest='command', required=True)
    worker = subparsers.add_parser('worker')
    worker.add_argument('--request', type=Path, required=True)
    run_parser = subparsers.add_parser('run')
    run_parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    run_parser.add_argument(
        '--stages',
        nargs='+',
        choices=('fixed', 'endgame', 'time65', 'time90'),
        default=('fixed', 'endgame', 'time65', 'time90'),
    )
    analyze_parser = subparsers.add_parser('analyze')
    analyze_parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.command == 'worker':
        return _worker(args.request)
    if args.command == 'analyze':
        output = args.output if args.output.is_absolute() else ROOT / args.output
        analyze(output)
        return 0
    output = args.output if args.output.is_absolute() else ROOT / args.output
    return run(output, set(args.stages))


if __name__ == '__main__':
    raise SystemExit(main())
