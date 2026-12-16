"""CPU Probeと凍結候補の探索応答を短時間で比較する。

この診断は実験専用の候補を変更せず、現行の電源プラン・自動スケジューリング・Normal優先度で実行する。
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib
import json
import math
import os
import platform
import random
import re
import statistics
import subprocess
import sys
import time
import zipfile
import zipimport
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Literal
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness import protocol  # noqa: E402
from tools import environment_reliability_measure as reliability  # noqa: E402
from tools import experiment_environment as environment  # noqa: E402
from tools import research_assets  # noqa: E402
from tools.experiment_environment import _cpu_probe  # noqa: E402
from tools.phase7_longrun_os import replace_json  # noqa: E402

PowerLabel = Literal['AC', 'battery']
FROZEN_CONFIG = ROOT / 'benchmark_sets/submission_candidate_a2/20261213-01.json'
POSITIONS = ROOT / 'benchmark_sets/environment_calibration/20261213-01_calibration_positions.json'
SMOKE_POSITIONS = ROOT / 'benchmark_sets/environment_calibration/20261213-01_smoke_positions.json'
REGISTRATION = ROOT / 'benchmark_sets/environment_calibration/20261213-01_preregistration_v4.json'
OUTPUT_ROOT = ROOT / 'evaluation_results/environment-calibration/20261213-01'
PLAN_GUID = '7c5f52b1-78ba-4765-a0ce-6a9503e6e674'
P0_REPEATS = 20
P1_REPEATS = 20
P1_OPERATIONS = 2_000_000
P2_REPEATS = 3
P3_REPEATS = 4
P2_DEPTH = 4
P3_METRIC_LIMIT_NS = 6_500_000_000
P3_GENMOVE_LIMIT_S = 10.0
ORDER_SEED = 2026121319
NORMAL_PRIORITY_CLASS = 0x20
FROZEN_WORKER_MODULES = ('reversi', 'timed_search', 'search_trace')


def _sha(path: Path) -> str:
    """実ファイルbytesのSHA-256を返す。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical(value: object) -> bytes:
    """登録hash用の安定JSON bytesを返す。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode(
        'utf-8'
    )


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError(f'expected_object:{path}')
    return value


def _frozen() -> tuple[Path, dict[str, Any]]:
    """登録済みFのZIPを、登録hashを検証して返す。"""
    config = _read_json(FROZEN_CONFIG)
    frozen = research_assets.resolve_asset(
        str(config['frozen']['zip_path']),
        expected_sha256=str(config['frozen']['sha256']),
    )
    return frozen, config


def _source_hashes() -> dict[str, str]:
    """実験ソース、候補、設定、盤面資産の実bytes hashを返す。"""
    frozen, config = _frozen()
    paths = {
        'calibration_script': Path(__file__),
        'p0_probe': ROOT / 'tools/experiment_environment.py',
        'p2_reference': ROOT / 'tools/environment_reliability_measure.py',
        'opening_generator': ROOT / 'harness/openings.py',
        'candidate_registration': FROZEN_CONFIG,
        'calibration_positions': POSITIONS,
        'smoke_positions': SMOKE_POSITIONS,
        'mt_entrypoint': ROOT / 'reversi_player/reversi.py',
        'mt_engine': ROOT / 'reversi_player/ai_engine.py',
        'mt_bitboard': ROOT / 'reversi_player/bitboard.py',
        'mt_manual_evaluation': ROOT / 'reversi_player/manual_evaluation.py',
        'mt_timed_search': ROOT / 'reversi_player/timed_search.py',
        'mt_search_trace': ROOT / 'reversi_player/search_trace.py',
        'mt_response_config': ROOT / 'reversi_player/response_config.json',
    }
    result = {name: _sha(path) for name, path in paths.items()}
    result['frozen_F_zip'] = _sha(frozen)
    for name, expected in config['frozen']['members'].items():
        result[f'frozen_F/{name}'] = str(expected)
    return result


def _validate_registration() -> tuple[dict[str, Any], str]:
    """事前登録hash、測定コード、候補、設定、盤面の一致を確認する。"""
    registration = _read_json(REGISTRATION)
    recorded = registration.get('registration_sha256')
    content = {key: value for key, value in registration.items() if key != 'registration_sha256'}
    actual = hashlib.sha256(_canonical(content)).hexdigest()
    if not isinstance(recorded, str) or recorded != actual:
        raise ValueError('registration_hash_mismatch')
    current = _source_hashes()
    current['calibration_tests'] = _sha(ROOT / 'tests/test_environment_calibration_measure.py')
    if registration.get('source_hashes') != current:
        raise ValueError('registered_source_hash_mismatch')
    opening_audit = registration.get('opening_audit')
    if not isinstance(opening_audit, dict):
        raise ValueError('registration_opening_audit_missing')
    if opening_audit.get('calibration_positions_sha256') != _sha(POSITIONS):
        raise ValueError('registered_calibration_positions_mismatch')
    if opening_audit.get('smoke_positions_sha256') != _sha(SMOKE_POSITIONS):
        raise ValueError('registered_smoke_positions_mismatch')
    return registration, actual


def _active_plan() -> tuple[str, str]:
    completed = subprocess.run(
        ['powercfg.exe', '/getactivescheme'],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        check=True,
    )
    match = re.search(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', completed.stdout)
    if match is None:
        raise RuntimeError('active_power_plan_guid_unavailable')
    return match.group(0).lower(), completed.stdout.strip()


def _process_policy() -> dict[str, int | None]:
    """現在の計測プロセスの優先度とWindows affinity maskを読む。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    handle = kernel.GetCurrentProcess()
    get_priority = kernel.GetPriorityClass
    get_priority.argtypes = [ctypes.c_void_p]
    get_priority.restype = ctypes.c_uint32
    priority = get_priority(handle)
    if priority == 0:
        raise ctypes.WinError(ctypes.get_last_error())
    process_mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
    get_affinity = kernel.GetProcessAffinityMask
    get_affinity.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    get_affinity.restype = ctypes.c_int
    if not get_affinity(handle, ctypes.byref(process_mask), ctypes.byref(system_mask)):
        raise ctypes.WinError(ctypes.get_last_error())
    return {
        'priority_class': int(priority),
        'process_affinity_mask': int(process_mask.value),
        'system_affinity_mask': int(system_mask.value),
    }


def _require_normal_priority(policy: dict[str, int | None]) -> None:
    """正式校正実験の開始条件としてNormal優先度を要求する。"""
    if policy['priority_class'] != NORMAL_PRIORITY_CLASS:
        raise RuntimeError('calibration_process_priority_is_not_normal')


def _frozen_modules(archive_path: Path) -> tuple[ModuleType, ModuleType, ModuleType]:
    """凍結ZIP直下のworker moduleを読み、全import元が同じZIPであることを確認する。"""
    archive_path = archive_path.resolve()
    if not archive_path.exists():
        raise FileNotFoundError(f'frozen_candidate_archive_not_found:{archive_path}')
    if not archive_path.is_file() or not zipfile.is_zipfile(archive_path):
        raise ValueError(f'frozen_candidate_archive_must_be_zip:{archive_path}')
    with zipfile.ZipFile(archive_path) as archive:
        members = set(archive.namelist())
    missing = [f'{name}.py' for name in FROZEN_WORKER_MODULES if f'{name}.py' not in members]
    if missing:
        raise ImportError(f'frozen_candidate_worker_modules_missing:{missing}')

    sys.path.insert(0, str(archive_path))
    modules: list[ModuleType] = []
    for name in FROZEN_WORKER_MODULES:
        module = importlib.import_module(name)
        spec = module.__spec__
        loader = None if spec is None else spec.loader
        if not isinstance(loader, zipimport.zipimporter) or Path(loader.archive).resolve() != (
            archive_path
        ):
            raise ImportError(f'frozen_candidate_import_origin_mismatch:{name}')
        modules.append(module)
    reversi, timed, trace = modules
    return reversi, timed, trace


def _safe(power_label: PowerLabel, saver: bool | None) -> str | None:
    """登録済み電源条件、20%安全停止、節電状態、プラン維持を確認する。"""
    power = environment.read_power()
    if power_label == 'AC' and power.get('source') != 'ac':
        return 'power_source_changed_or_unknown'
    if power_label == 'battery':
        percent = power.get('battery_percent')
        if power.get('source') != 'battery' or type(percent) is not int:
            return 'battery_power_or_charge_unknown'
        if percent <= 20:
            return 'battery_at_or_below_20_percent'
    if power.get('power_saver') != saver:
        return 'power_saver_state_changed'
    guid, _ = _active_plan()
    if guid != PLAN_GUID:
        return 'power_plan_changed'
    return None


def _stats(values: list[float]) -> dict[str, float | int | None]:
    """標本の中央値、p95、端点、標準偏差、CVを計算する。"""
    if not values:
        return {
            'count': 0,
            'median': None,
            'p95': None,
            'minimum': None,
            'maximum': None,
            'standard_deviation': None,
            'coefficient_of_variation': None,
        }
    ordered = sorted(values)
    mean = statistics.fmean(values)
    return {
        'count': len(values),
        'median': statistics.median(values),
        'p95': ordered[math.ceil(0.95 * (len(ordered) - 1))],
        'minimum': ordered[0],
        'maximum': ordered[-1],
        'standard_deviation': statistics.pstdev(values),
        'coefficient_of_variation': statistics.pstdev(values) / mean if mean else 0.0,
    }


def _sym_ratio(a: float, b: float) -> float:
    """二つの正値の対称性能比を返す。"""
    return max(a, b) / min(a, b) if min(a, b) > 0 else float('inf')


def _probe_p1() -> dict[str, Any]:
    """固定2,000,000整数演算をwall/process CPU時計で測る。"""
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    value = 7
    for index in range(P1_OPERATIONS):
        value = (value ^ (index * 1327217885)) * 4294967357 & ((1 << 64) - 1)
    cpu_ns = time.process_time_ns() - cpu_start
    wall_ns = time.perf_counter_ns() - wall_start
    return {
        'wall_ns': wall_ns,
        'process_cpu_ns': cpu_ns,
        'cpu_wall_ratio': cpu_ns / wall_ns,
        'operations': P1_OPERATIONS,
        'checksum': value,
    }


def _fixed_worker(candidate: str, frozen_path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """別CPythonプロセス内で候補を一つだけ固定深度探索する。"""
    if candidate == 'F':
        reversi, timed, trace = _frozen_modules(frozen_path)
    else:
        reversi = importlib.import_module('reversi_player.reversi')
        timed = importlib.import_module('reversi_player.timed_search')
        trace = importlib.import_module('reversi_player.search_trace')
    rows = tuple(entry['board'])
    color = str(entry['to_move'])
    moves = reversi.legal_moves_for(rows, color)
    evaluator = trace.direct_evaluator('rows', 'bitboard', None, manual='manual-mobility')
    wall_start = time.perf_counter_ns()
    cpu_start = time.process_time_ns()
    answer = timed.search_iterative(
        rows,
        color,
        moves,
        reversi.legal_moves_for,
        reversi.apply_move,
        command_received_ns=wall_start,
        policy=timed.ResponsePolicy(max_depth=P2_DEPTH),
        limit_ns=P3_METRIC_LIMIT_NS,
        ordered=True,
        move_ordering='static',
        board_backend='bitboard',
        bitboard_evaluator=evaluator,
    )
    cpu_ns = time.process_time_ns() - cpu_start
    wall_ns = time.perf_counter_ns() - wall_start
    return {
        'candidate': candidate,
        'move': answer.move,
        'value': answer.value,
        'completed_depth': answer.completed_depth,
        'max_depth_started': answer.max_depth_started,
        'nodes': answer.nodes,
        'leaves': answer.leaves,
        'cutoffs': answer.cutoffs,
        'stop_reason': answer.stop_reason,
        'wall_ns': wall_ns,
        'process_cpu_ns': cpu_ns,
        'cpu_wall_ratio': cpu_ns / wall_ns,
    }


def _launch_fixed(candidate: str, frozen_path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """候補ごとの別プロセスを起動し、探索時間とプロセス起動時間を分けて記録する。"""
    start = time.perf_counter_ns()
    process = subprocess.Popen(
        [
            sys.executable,
            '-B',
            str(Path(__file__).resolve()),
            '--fixed-worker',
            candidate,
            str(frozen_path),
        ],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    stdout, stderr = process.communicate(json.dumps(entry), timeout=60)
    external_ns = time.perf_counter_ns() - start
    if process.returncode != 0:
        raise RuntimeError(f'fixed_worker_failed:{candidate}:{process.returncode}:{stderr[-1000:]}')
    value = json.loads(stdout)
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError('fixed_worker_result_must_be_object')
    result: dict[str, Any] = value
    result['worker_external_wall_ns'] = external_ns
    result['worker_stderr'] = stderr[-1000:]
    return result


def _extract_frozen(output: Path, zip_path: Path, config: dict[str, Any]) -> Path:
    """凍結ZIPを検証して作業用ディレクトリへ展開し、元ZIPには触れない。"""
    destination = output / 'frozen_F'
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        for name, expected in config['frozen']['members'].items():
            data = archive.read(name)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError(f'frozen_member_hash_mismatch:{name}')
            path = destination / name
            if path.exists() and _sha(path) != expected:
                raise ValueError(f'frozen_extraction_conflict:{name}')
            if not path.exists():
                path.write_bytes(data)
    return destination


def _player_probe(
    candidate: str, entry: dict[str, Any], frozen_dir: Path, trace_dir: Path, run_id: str
) -> dict[str, Any]:
    """開発局面を外部Playerへ再生し、実genmoveの応答時間を計る。"""
    script = frozen_dir / 'reversi.py' if candidate == 'F' else ROOT / 'reversi_player/reversi.py'
    metric_path = trace_dir / f'{run_id}-{candidate}-depth.jsonl'
    if metric_path.exists():
        raise FileExistsError(metric_path)
    child_env: dict[str, str] = {}
    if candidate == 'MT':
        child_env = {
            'REVERSI_RESEARCH_DEPTH': 'time',
            'REVERSI_BOARD_BACKEND': 'bitboard',
            'REVERSI_MANUAL_EVALUATION': 'manual-mobility',
            'REVERSI_MOVE_ORDERING': 'static',
            'REVERSI_DEPTH_METRICS': str(metric_path),
        }
    player: protocol.Player | None = None
    replay_ns = 0
    try:
        with patch.dict(os.environ, child_env, clear=False):
            player = protocol.Player(
                script,
                startup_timeout=5.0,
                command_timeout=1.0,
                genmove_timeout=P3_GENMOVE_LIMIT_S,
            )
            replay_start = time.perf_counter_ns()
            for move in entry['moves']:
                if move['position'] is not None:
                    x, y = move['position']
                    player.command(f'play {move["color"]} {x} {y}')
            replay_ns = time.perf_counter_ns() - replay_start
            before = environment._process_cpu_snapshot()
            idle_before = environment._idle_ticks()
            external_start = time.perf_counter_ns()
            response = player.command(f'genmove {entry["to_move"]}')
            external_ns = time.perf_counter_ns() - external_start
            idle_after = environment._idle_ticks()
            after = environment._process_cpu_snapshot()
            pid = player.process.pid
            cpu_delta = reliability._process_cpu_delta(before, after)
            own_cpu = next((item['cpu_delta_s'] for item in cpu_delta if item['pid'] == pid), None)
            command = dict(player.commands[-1])
            startup_s = player.startup_seconds
            player.finish()
        metrics: dict[str, Any] | None = None
        if metric_path.is_file():
            lines = [line for line in metric_path.read_text(encoding='utf-8').splitlines() if line]
            if len(lines) != 1:
                raise ValueError('expected_one_actual_search_metric')
            metrics = json.loads(lines[0])
        return {
            'candidate': candidate,
            'pid': pid,
            'startup_s': startup_s,
            'opening_replay_ns': replay_ns,
            'genmove_external_ns': external_ns,
            'genmove_command': command,
            'response': response,
            'child_process_cpu_s': own_cpu,
            'system_cpu_load_fraction': environment._load(idle_before, idle_after),
            'depth_metrics_path': str(metric_path) if metrics is not None else None,
            'depth_metrics_sha256': _sha(metric_path) if metrics is not None else None,
            'depth_metrics': metrics,
            'stderr_tail': list(player.stderr_tail),
        }
    except BaseException:
        if player is not None and not player._closed:
            player.abort()
        raise


def _ratio_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """P0/P1/P2/P3標本の分布と1.20対称比の頻度を集計する。"""
    grouped: dict[str, list[float]] = {}
    for row in rows:
        key = str(row['metric'])
        value = row.get('value_ns')
        if isinstance(value, (int, float)):
            grouped.setdefault(key, []).append(float(value))
    summary: dict[str, Any] = {}
    for key, values in grouped.items():
        median = float(statistics.median(values))
        ratios = [_sym_ratio(value, median) for value in values]
        summary[key] = {
            **_stats(values),
            'ratio_reference': 'same-stage same-metric median; symmetric max/min; descriptive only',
            'ratio_reference_value': median,
            'over_1_20_count': sum(ratio > 1.20 for ratio in ratios),
            'over_1_20_fraction': sum(ratio > 1.20 for ratio in ratios) / len(ratios),
            'ratios': ratios,
        }
    return summary


def _run_stage(label: PowerLabel, output: Path, *, stress: bool) -> dict[str, Any]:
    """固定済み実験計画を一電源条件で一度実行し、各項目後にcheckpointを保存する。"""
    output.mkdir(parents=True, exist_ok=True)
    position_data = _read_json(POSITIONS)
    smoke_data = _read_json(SMOKE_POSITIONS)
    positions = position_data['entries']
    smoke_positions = smoke_data['entries']
    frozen_zip, candidate_config = _frozen()
    registration, registration_hash = _validate_registration()
    registered_mt = candidate_config['depth']['profiles']['MT']
    expected_mt = {
        'evaluation': 'manual-mobility',
        'weights': [100, 32, 5, -6, 25, -35, -12, 0],
        'depth': 'time',
        'ordering': 'static',
        'tt_capacity': 0,
        'backend': 'bitboard',
    }
    if registered_mt != expected_mt:
        raise ValueError('registered_MT_profile_changed')
    frozen_dir = _extract_frozen(output, frozen_zip, candidate_config)
    initial_power = environment.read_power()
    expected_source = 'ac' if label == 'AC' else 'battery'
    if initial_power.get('source') != expected_source:
        raise RuntimeError('requested_power_source_not_confirmed')
    if label == 'battery':
        battery_percent = initial_power.get('battery_percent')
        if not isinstance(battery_percent, int) or isinstance(battery_percent, bool):
            raise RuntimeError('battery_measurement_requires_charge_above_20_percent')
        if battery_percent <= 20:
            raise RuntimeError('battery_measurement_requires_charge_above_20_percent')
    if initial_power.get('power_saver') is None:
        raise RuntimeError('power_saver_state_unknown')
    plan_guid, plan_text = _active_plan()
    if plan_guid != PLAN_GUID:
        raise RuntimeError('baseline_power_plan_not_active')
    process_policy = _process_policy()
    _require_normal_priority(process_policy)
    standby_before, standby_error_before = environment._sleep_events()
    start_hashes = _source_hashes()
    raw: dict[str, Any] = {
        'format_version': 1,
        'experiment_id': '20261213-01',
        'registration_path': str(REGISTRATION.relative_to(ROOT)).replace('\\', '/'),
        'registration_sha256': registration_hash,
        'power_label': label,
        'started_utc': datetime.now(UTC).isoformat(),
        'python_version': sys.version,
        'platform': platform.platform(),
        'pid': os.getpid(),
        'power_plan': plan_text,
        'power_plan_guid': plan_guid,
        'power_before': initial_power,
        'process_policy': process_policy,
        'cpu_sets': reliability._cpu_sets(),
        'cpu_count': os.cpu_count(),
        'thermal_power_observations': {
            'actual_clock_mhz': None,
            'temperature_c': None,
            'thermal_throttling': None,
            'power_limit_throttling': None,
            'status': 'unavailable_from_existing_read_only_environment_api',
        },
        'source_hashes_start': start_hashes,
        'measurement_order_seed': ORDER_SEED,
        'measurement_order': [],
        'warmups': {
            'p0': 5,
            'p1': 5,
            'p2_per_candidate': 1,
            'smoke_positions': len(smoke_positions),
        },
        'parameters': {
            'p0_operations': 90_000,
            'p0_subsamples': 5,
            'p1_operations': P1_OPERATIONS,
            'p1_repeats': P1_REPEATS,
            'p2_depth': P2_DEPTH,
            'p2_repeats': P2_REPEATS,
            'p3_repeats': P3_REPEATS,
            'p3_genmove_external_limit_s': P3_GENMOVE_LIMIT_S,
            'p3_internal_limit_ns': P3_METRIC_LIMIT_NS,
        },
        'smoke': [],
        'rows': [],
        'stress': None,
        'status': 'running',
    }
    checkpoint = output / f'{label}-checkpoint.json'
    final = output / f'{label}.json'
    trace_dir = output / 'traces'
    trace_dir.mkdir(parents=True, exist_ok=True)
    plan = environment.Environment(
        output, environment.PowerPolicy(20), stage=f'calibration-{label}'
    )

    def save() -> None:
        raw['updated_utc'] = datetime.now(UTC).isoformat()
        replace_json(checkpoint, raw)

    def safety() -> str | None:
        return _safe(label, initial_power.get('power_saver'))

    try:
        with plan.hold():
            for candidate in ('F', 'MT'):
                for position in smoke_positions:
                    reason = safety()
                    if reason is not None:
                        raise RuntimeError(reason)
                    result = _launch_fixed(candidate, frozen_zip, position)
                    raw['smoke'].append(
                        {
                            'kind': 'p2_fixed_depth',
                            'position': position['case_id'],
                            'result': result,
                        }
                    )
                    save()
            for candidate in ('F', 'MT'):
                entry = smoke_positions[0]
                result = _player_probe(candidate, entry, frozen_dir, trace_dir, f'{label}-smoke')
                raw['smoke'].append(
                    {'kind': 'p3_genmove', 'position': entry['case_id'], 'result': result}
                )
                save()

            for _ in range(5):
                reason = safety()
                if reason is not None:
                    raise RuntimeError(reason)
                _cpu_probe()
                _probe_p1()
            for candidate in ('F', 'MT'):
                _launch_fixed(candidate, frozen_zip, smoke_positions[0])

            tasks: list[dict[str, Any]] = []
            tasks.extend({'kind': 'p0', 'repeat': index} for index in range(P0_REPEATS))
            tasks.extend({'kind': 'p1', 'repeat': index} for index in range(P1_REPEATS))
            for position in positions:
                for candidate in ('F', 'MT'):
                    tasks.extend(
                        {
                            'kind': 'p2',
                            'repeat': index,
                            'position': position,
                            'candidate': candidate,
                        }
                        for index in range(P2_REPEATS)
                    )
                    tasks.extend(
                        {
                            'kind': 'p3',
                            'repeat': index,
                            'position': position,
                            'candidate': candidate,
                        }
                        for index in range(P3_REPEATS)
                    )
            random.Random(ORDER_SEED + (1 if label == 'AC' else 2)).shuffle(tasks)
            raw['measurement_order'] = [
                {
                    'kind': task['kind'],
                    'repeat': task['repeat'],
                    'position': task['position']['case_id'] if 'position' in task else None,
                    'candidate': task.get('candidate'),
                }
                for task in tasks
            ]
            previous_ticks = environment._idle_ticks()
            previous_processes = environment._process_cpu_snapshot()
            process_windows: list[dict[str, Any]] = []
            for index, task in enumerate(tasks):
                reason = safety()
                if reason is not None:
                    raw['status'], raw['safety_stop_reason'] = 'safety_stopped', reason
                    break
                started = time.perf_counter_ns()
                cpu_started = time.process_time_ns()
                row: dict[str, Any] = {
                    'kind': task['kind'],
                    'repeat': task['repeat'],
                    'started_ns': started,
                    'position_id': None,
                    'candidate': task.get('candidate'),
                }
                if task['kind'] == 'p0':
                    samples = _cpu_probe()
                    row.update(
                        samples_ns=samples,
                        median_ns=statistics.median(samples),
                        wall_ns=time.perf_counter_ns() - started,
                        process_cpu_ns=time.process_time_ns() - cpu_started,
                        operations_per_subsample=90_000,
                        subsamples=5,
                    )
                    row['metric'], row['value_ns'] = f'p0:{label}', statistics.median(samples)
                elif task['kind'] == 'p1':
                    values = _probe_p1()
                    row.update(values)
                    row['metric'], row['value_ns'] = f'p1:{label}', values['wall_ns']
                elif task['kind'] == 'p2':
                    entry = task['position']
                    result = _launch_fixed(task['candidate'], frozen_zip, entry)
                    row.update(result, position_id=entry['case_id'])
                    row['metric'] = f'p2:{task["candidate"]}:{entry["placements"]}:{label}'
                    row['value_ns'] = result['wall_ns']
                else:
                    entry = task['position']
                    result = _player_probe(
                        task['candidate'], entry, frozen_dir, trace_dir, f'{label}-{index:03d}'
                    )
                    row.update(result, position_id=entry['case_id'])
                    row['metric'] = f'p3:{task["candidate"]}:{entry["placements"]}:{label}'
                    row['value_ns'] = result['genmove_external_ns']
                row['process_cpu_ns'] = row.get(
                    'process_cpu_ns', time.process_time_ns() - cpu_started
                )
                row['power'] = environment.read_power()
                raw['rows'].append(row)
                if (index + 1) % 5 == 0 or index + 1 == len(tasks):
                    current_ticks = environment._idle_ticks()
                    current_processes = environment._process_cpu_snapshot()
                    process_window = {
                        'first_row': max(0, index - 4),
                        'last_row': index,
                        'system_cpu_busy_fraction': environment._load(
                            previous_ticks, current_ticks
                        ),
                        'process_cpu_deltas': reliability._process_cpu_delta(
                            previous_processes, current_processes
                        ),
                    }
                    process_windows.append(process_window)
                    previous_ticks, previous_processes = current_ticks, current_processes
                reason = safety()
                if reason is not None:
                    raw['status'], raw['safety_stop_reason'] = 'safety_stopped', reason
                    break
                save()
            raw['process_windows'] = process_windows
            if raw['status'] == 'running':
                raw['status'] = 'completed'
            if stress and label == 'AC' and raw['status'] == 'completed':
                raw['stress'] = _controlled_contention(initial_power.get('power_saver'))
            raw['summary'] = _ratio_summary(raw['rows'])
            raw['source_hashes_end'] = _source_hashes()
            raw['source_hashes_unchanged'] = raw['source_hashes_start'] == raw['source_hashes_end']
            raw['finished_utc'] = datetime.now(UTC).isoformat()
            raw['power_after'] = environment.read_power()
            raw['standby_before'] = standby_before
            raw['standby_read_error_before'] = standby_error_before
            raw['standby_after'], raw['standby_read_error_after'] = environment._sleep_events()
            replace_json(final, raw)
            return raw
    except BaseException as error:
        raw['status'] = 'interrupted' if raw['status'] == 'running' else raw['status']
        raw['error'] = f'{type(error).__name__}:{error}'
        raw['finished_utc'] = datetime.now(UTC).isoformat()
        raw['power_after'] = environment.read_power()
        raw['standby_before'] = standby_before
        raw['standby_read_error_before'] = standby_error_before
        raw['standby_after'], raw['standby_read_error_after'] = environment._sleep_events()
        raw['source_hashes_end'] = _source_hashes()
        raw['source_hashes_unchanged'] = raw['source_hashes_start'] == raw['source_hashes_end']
        replace_json(checkpoint, raw)
        raise


def _burn_worker(seconds: int) -> None:
    """校正専用CPU負荷を秒数限定で実行する。"""
    end = time.monotonic() + seconds
    value = 7
    index = 1
    while time.monotonic() < end:
        value = (value ^ (index * 1327217885)) * 4294967357 & ((1 << 64) - 1)
        index += 1
    print(json.dumps({'operations': index - 1, 'checksum': value}))


def _controlled_contention(saver: bool | None) -> dict[str, Any]:
    """自分が起動したCPU負荷process二つだけを90秒後に確実に終了する。"""
    seconds = 90
    workers: list[subprocess.Popen[str]] = []
    worker_records: list[dict[str, Any]] = []
    values: list[dict[str, Any]] = []
    started = time.perf_counter_ns()
    ticks_before = environment._idle_ticks()
    processes_before = environment._process_cpu_snapshot()
    stop_reason: str | None = None
    try:
        for _ in range(2):
            workers.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        '-B',
                        str(Path(__file__).resolve()),
                        '--burn-worker',
                        str(seconds),
                    ],
                    cwd=ROOT,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                )
            )
        begin = time.monotonic()
        for index in range(20):
            stop_reason = _safe('AC', saver)
            if stop_reason is not None:
                break
            order = ['p0', 'p1']
            random.Random(ORDER_SEED + 100 + index).shuffle(order)
            for kind in order:
                wall = time.perf_counter_ns()
                cpu = time.process_time_ns()
                if kind == 'p0':
                    samples = _cpu_probe()
                    values.append(
                        {
                            'kind': kind,
                            'samples_ns': samples,
                            'median_ns': statistics.median(samples),
                            'wall_ns': time.perf_counter_ns() - wall,
                            'process_cpu_ns': time.process_time_ns() - cpu,
                        }
                    )
                else:
                    values.append({'kind': kind, **_probe_p1()})
            target = begin + seconds * (index + 1) / 20
            if time.monotonic() < target:
                time.sleep(target - time.monotonic())
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.terminate()
        for worker in workers:
            try:
                stdout, stderr = worker.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                stdout, stderr = worker.communicate(timeout=5)
            worker_records.append(
                {
                    'pid': worker.pid,
                    'returncode': worker.returncode,
                    'stdout_tail': stdout[-500:],
                    'stderr_tail': stderr[-500:],
                }
            )
    ticks_after = environment._idle_ticks()
    processes_after = environment._process_cpu_snapshot()
    summary = {
        kind: _stats(
            [
                float(item['median_ns'] if kind == 'p0' else item['wall_ns'])
                for item in values
                if item['kind'] == kind
            ]
        )
        for kind in ('p0', 'p1')
    }
    return {
        'duration_s': (time.perf_counter_ns() - started) / 1e9,
        'workers': worker_records,
        'samples': values,
        'summary': summary,
        'system_cpu_busy_fraction': environment._load(ticks_before, ticks_after),
        'process_cpu_deltas': reliability._process_cpu_delta(processes_before, processes_after),
        'safety_stop_reason': stop_reason,
        'workers_completed_naturally': (
            stop_reason is None
            and len(worker_records) == 2
            and all(item['returncode'] == 0 for item in worker_records)
        ),
    }


def main() -> int:
    """通常測定、P2の別process worker、制御負荷workerを実行する。"""
    parser = argparse.ArgumentParser()
    parser.add_argument('--power-label', choices=('AC', 'battery'))
    parser.add_argument('--output', type=Path, default=OUTPUT_ROOT)
    parser.add_argument('--stress', action='store_true')
    parser.add_argument('--fixed-worker', nargs=2, metavar=('CANDIDATE', 'FROZEN_ZIP'))
    parser.add_argument('--burn-worker', type=int)
    args = parser.parse_args()
    if args.fixed_worker:
        entry = json.load(sys.stdin)
        result = _fixed_worker(args.fixed_worker[0], Path(args.fixed_worker[1]), entry)
        print(json.dumps(result, allow_nan=False))
        return 0
    if args.burn_worker is not None:
        _burn_worker(args.burn_worker)
        return 0
    if args.power_label is None:
        parser.error('--power-label is required')
    result = _run_stage(args.power_label, args.output, stress=args.stress)
    print(
        json.dumps(
            {
                'experiment_id': result['experiment_id'],
                'power_label': result['power_label'],
                'status': result['status'],
                'rows': len(result['rows']),
                'safety_stop_reason': result.get('safety_stop_reason'),
                'output': str(args.output / f'{args.power_label}.json'),
            },
            ensure_ascii=False,
        )
    )
    return 0 if result['status'] == 'completed' else 2


if __name__ == '__main__':
    raise SystemExit(main())
