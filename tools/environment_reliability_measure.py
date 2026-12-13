"""Windows CPU-probe comparison for registered environment conditions."""

from __future__ import annotations

import argparse
import ctypes
from datetime import UTC, datetime
import hashlib
import importlib
import json
import math
import os
import random
import re
import statistics
import sys
from pathlib import Path
import subprocess
import time
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.experiment_environment import (  # noqa: E402
    Power,
    _cpu_probe,
    _idle_ticks,
    _process_cpu_snapshot,
    read_power,
)


class _CpuSet(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ('size', ctypes.c_uint32),
        ('type', ctypes.c_uint32),
        ('set_id', ctypes.c_uint32),
        ('group', ctypes.c_uint16),
        ('logical_processor', ctypes.c_uint8),
        ('core_index', ctypes.c_uint8),
        ('cache_index', ctypes.c_uint8),
        ('numa_node', ctypes.c_uint8),
        ('efficiency_class', ctypes.c_uint8),
        ('flags', ctypes.c_uint8),
    ]


def _cpu_sets() -> list[dict[str, int]]:
    """Windows CPU Set APIから、番号順の推測をせずCPU属性を取得する。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    query = kernel.GetSystemCpuSetInformation
    query.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    query.restype = ctypes.c_bool
    required = ctypes.c_uint32()
    query(None, 0, ctypes.byref(required), None, 0)
    if required.value < ctypes.sizeof(_CpuSet):
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_string_buffer(required.value)
    if not query(buffer, required.value, ctypes.byref(required), None, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    data = buffer.raw
    entries = []
    offset = 0
    while offset < required.value:
        record = _CpuSet.from_buffer_copy(data[offset : offset + ctypes.sizeof(_CpuSet)])
        if record.size < ctypes.sizeof(_CpuSet):
            raise ValueError('invalid_cpu_set_record')
        if record.type == 0:
            entries.append(
                {
                    'set_id': int(record.set_id),
                    'group': int(record.group),
                    'logical_processor': int(record.logical_processor),
                    'core_index': int(record.core_index),
                    'efficiency_class': int(record.efficiency_class),
                    'parked': int(record.flags & 1),
                }
            )
        offset += record.size
    return entries


def _set_default_cpu_sets(set_ids: list[int] | None) -> None:
    """この診断プロセスのCPU Setだけを一時設定する。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    setter = kernel.SetProcessDefaultCpuSets
    setter.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32]
    setter.restype = ctypes.c_bool
    if set_ids:
        values = (ctypes.c_uint32 * len(set_ids))(*set_ids)
        ok = setter(kernel.GetCurrentProcess(), values, len(set_ids))
    else:
        ok = setter(kernel.GetCurrentProcess(), None, 0)
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _set_priority(value: int) -> int:
    """診断プロセスの優先度を変更し、変更前の値を返す。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    handle = kernel.GetCurrentProcess()
    kernel.GetPriorityClass.argtypes = [ctypes.c_void_p]
    kernel.GetPriorityClass.restype = ctypes.c_uint32
    kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.SetPriorityClass.restype = ctypes.c_bool
    previous = int(kernel.GetPriorityClass(handle))
    if not previous or not kernel.SetPriorityClass(handle, value):
        raise ctypes.WinError(ctypes.get_last_error())
    return previous


def _quantiles(values: list[float]) -> dict[str, float]:
    """生サンプルから比較指標を計算する。"""
    ordered = sorted(values)
    mean = statistics.fmean(values)
    return {
        'count': len(values),
        'median_ns': float(statistics.median(values)),
        'p95_ns': float(ordered[math.ceil(0.95 * (len(ordered) - 1))]),
        'minimum_ns': float(ordered[0]),
        'maximum_ns': float(ordered[-1]),
        'coefficient_of_variation': statistics.pstdev(values) / mean if mean else 0.0,
    }


def _load_searchers() -> tuple[dict[str, Any], dict[str, str]]:
    """FのZIPとMTの作業ソースから、同じ代表局面の深度4探索入口を読む。"""
    config = json.loads(
        (ROOT / 'benchmark_sets/submission_candidate_a2/20261213-01.json').read_bytes()
    )
    frozen = (ROOT.parent.parent / config['frozen']['zip_path']).resolve()
    if hashlib.sha256(frozen.read_bytes()).hexdigest() != config['frozen']['sha256']:
        raise ValueError('frozen_candidate_hash_mismatch')
    sys.path.insert(0, str(frozen))
    modules = {
        'F_reversi': importlib.import_module('reversi'),
        'F_timed': importlib.import_module('timed_search'),
        'F_trace': importlib.import_module('search_trace'),
        'MT_reversi': importlib.import_module('reversi_player.reversi'),
        'MT_timed': importlib.import_module('reversi_player.timed_search'),
        'MT_trace': importlib.import_module('reversi_player.search_trace'),
    }
    inputs = {'frozen_zip': hashlib.sha256(frozen.read_bytes()).hexdigest()}
    for path in (
        'ai_engine.py',
        'bitboard.py',
        'manual_evaluation.py',
        'reversi.py',
        'search_trace.py',
        'timed_search.py',
    ):
        source = ROOT / 'reversi_player' / path
        inputs[f'MT/{path}'] = hashlib.sha256(source.read_bytes()).hexdigest()
    return modules, inputs


def _fixed_depth_searches(
    modules: dict[str, Any], order: tuple[str, str] = ('F', 'MT')
) -> dict[str, Any]:
    """候補コードを変えず、初期局面を同一深度・同一時間上限で計測する。"""
    rows = (
        'EEEEEEEE',
        'EEEEEEEE',
        'EEEEEEEE',
        'EEEWBEEE',
        'EEEBWEEE',
        'EEEEEEEE',
        'EEEEEEEE',
        'EEEEEEEE',
    )
    result: dict[str, Any] = {}
    for name in order:
        reversi = modules[f'{name}_reversi']
        timed = modules[f'{name}_timed']
        trace = modules[f'{name}_trace']
        moves = reversi.legal_moves_for(rows, 'B')
        evaluator = trace.direct_evaluator('rows', 'bitboard', None, manual='manual-mobility')
        started = time.perf_counter_ns()
        answer = timed.search_iterative(
            rows,
            'B',
            moves,
            reversi.legal_moves_for,
            reversi.apply_move,
            command_received_ns=started,
            policy=timed.ResponsePolicy(max_depth=4),
            limit_ns=6_500_000_000,
            ordered=True,
            move_ordering='static',
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
        )
        elapsed_ns = time.perf_counter_ns() - started
        result[name] = {
            'move': answer.move,
            'value': answer.value,
            'completed_depth': answer.completed_depth,
            'max_depth_started': answer.max_depth_started,
            'nodes': answer.nodes,
            'leaves': answer.leaves,
            'cutoffs': answer.cutoffs,
            'elapsed_ns': elapsed_ns,
            'nps': answer.nodes / (elapsed_ns / 1e9) if elapsed_ns else None,
            'stop_reason': answer.stop_reason,
        }
    result['order'] = list(order)
    return result


def _process_cpu_delta(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """二つのWin32 process CPU時刻snapshotから、PID単位の増分を出す。"""
    previous = {
        item['pid']: item
        for item in before.get('processes', [])
        if isinstance(item, dict) and isinstance(item.get('pid'), int)
    }
    changes = []
    for item in after.get('processes', []):
        if not isinstance(item, dict) or not isinstance(item.get('pid'), int):
            continue
        prior = previous.get(item['pid'])
        delta = float(item.get('cpu_time_s', 0.0)) - (
            float(prior.get('cpu_time_s', 0.0)) if prior else 0.0
        )
        if delta > 0:
            changes.append(
                {
                    'pid': item['pid'],
                    'name': item.get('name'),
                    'cpu_delta_s': delta,
                    'priority_class': item.get('priority_class'),
                    'new_since_start': prior is None,
                }
            )
    return sorted(changes, key=lambda item: float(item['cpu_delta_s']), reverse=True)


def _measurement_stop_reason(power: Power, label: str, expected_saver: bool | None) -> str | None:
    """電源状態の変化とバッテリー残量20%以下を安全停止へ結び付ける。"""
    if label == 'AC' and power.get('source') != 'ac':
        return 'power_source_changed'
    if label == 'battery':
        battery_percent = power.get('battery_percent')
        if power.get('source') != 'battery' or battery_percent is None or battery_percent <= 20:
            return 'battery_at_or_below_20_percent_or_power_unknown'
    if power.get('power_saver') != expected_saver:
        return 'power_saver_state_changed'
    return None


def run(output: Path, repeats: int, power_label: str) -> dict[str, Any]:
    """登録済みCPU Setと優先度条件で、既存CPU probeを反復する。"""
    sets = _cpu_sets()
    classes = sorted({entry['efficiency_class'] for entry in sets})
    p_class = max(classes)
    low_class = min(classes)
    groups = {
        'automatic': None,
        f'efficiency_class_{p_class}': [
            x['set_id'] for x in sets if x['efficiency_class'] == p_class
        ],
        f'efficiency_class_{low_class}': [
            x['set_id'] for x in sets if x['efficiency_class'] == low_class
        ],
    }
    p_entries = [x for x in sets if x['efficiency_class'] == p_class]
    groups['single_high_efficiency_cpu_set'] = [min(p_entries, key=lambda x: x['set_id'])['set_id']]
    priorities = {'normal': 0x20, 'above_normal': 0x8000, 'high': 0x80}
    active = subprocess.run(
        ['powercfg', '/getactivescheme'],
        capture_output=True,
        text=True,
        errors='replace',
        check=True,
    ).stdout.strip()
    plan_match = re.search(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', active)
    if plan_match is None:
        raise RuntimeError('active_power_plan_guid_unavailable')
    power_before = read_power()
    if power_label == 'AC' and power_before.get('source') != 'ac':
        raise RuntimeError('AC_measurement_requires_confirmed_AC')
    battery_percent = power_before.get('battery_percent')
    if power_label == 'battery' and (
        power_before.get('source') != 'battery' or battery_percent is None or battery_percent <= 20
    ):
        raise RuntimeError('battery_measurement_requires_confirmed_charge_above_20_percent')
    searchers, search_hashes = _load_searchers()
    raw: dict[str, Any] = {
        'format_version': 1,
        'measurement_script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'started_utc': datetime.now(UTC).isoformat(),
        'power_label': power_label,
        'active_power_scheme': active,
        'active_power_scheme_guid': plan_match.group(0).lower(),
        'observed_power_before': power_before,
        'cpu_sets': sets,
        'efficiency_classes': classes,
        'repeats_per_condition': repeats,
        'fixed_depth_searches_per_block': 3,
        'ratio_reference': 'each_run_median_vs_same_block_automatic_normal_median',
        'warmups_per_condition': 5,
        'order_seed': 20261213,
        'order_blocks': [],
        'conditions': {},
        'search_inputs': search_hashes,
    }
    cases = [(f'affinity:{name}', set_ids, 0x20) for name, set_ids in groups.items()]
    cases.extend((f'priority:{name}', None, value) for name, value in priorities.items())
    raw_samples: dict[str, list[float]] = {name: [] for name, _, _ in cases}
    run_medians: dict[str, list[float]] = {name: [] for name, _, _ in cases}
    loads: dict[str, list[float]] = {name: [] for name, _, _ in cases}
    process_cpu_times = {name: 0.0 for name, _, _ in cases}
    searches: dict[str, list[dict[str, Any]]] = {name: [] for name, _, _ in cases}
    process_deltas: dict[str, list[list[dict[str, Any]]]] = {name: [] for name, _, _ in cases}
    safety_stop_reason = None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.GetPriorityClass.argtypes = [ctypes.c_void_p]
    kernel.GetPriorityClass.restype = ctypes.c_uint32
    initial_priority = int(kernel.GetPriorityClass(kernel.GetCurrentProcess()))
    if not initial_priority:
        raise ctypes.WinError(ctypes.get_last_error())
    raw['initial_priority_class'] = initial_priority
    try:
        for case_name, set_ids, priority in cases:
            _set_priority(priority)
            _set_default_cpu_sets(set_ids)
            for _ in range(5):
                _cpu_probe()
        _set_default_cpu_sets(None)
        _set_priority(0x20)
        block_count = math.ceil(repeats / 5)
        for block in range(block_count):
            order = list(cases)
            random.Random(20261213 + block).shuffle(order)
            raw['order_blocks'].append([case[0] for case in order])
            block_repeats = min(5, repeats - block * 5)
            for case_name, set_ids, priority in order:
                current_power = read_power()
                safety_stop_reason = _measurement_stop_reason(
                    current_power, power_label, power_before.get('power_saver')
                )
                if safety_stop_reason is not None:
                    break
                previous_priority = _set_priority(priority)
                try:
                    _set_default_cpu_sets(set_ids)
                    start_ticks = _idle_ticks()
                    process_before = _process_cpu_snapshot()
                    process_start = time.process_time_ns()
                    values = []
                    for _ in range(block_repeats):
                        current_power = read_power()
                        safety_stop_reason = _measurement_stop_reason(
                            current_power, power_label, power_before.get('power_saver')
                        )
                        if safety_stop_reason is not None:
                            break
                        probe_values = [float(value) for value in _cpu_probe()]
                        values.extend(probe_values)
                        run_medians[case_name].append(float(statistics.median(probe_values)))
                        safety_stop_reason = _measurement_stop_reason(
                            read_power(), power_label, power_before.get('power_saver')
                        )
                        if safety_stop_reason is not None:
                            break
                    process_cpu_times[case_name] += (time.process_time_ns() - process_start) / 1e9
                    process_after = _process_cpu_snapshot()
                    process_deltas[case_name].append(
                        _process_cpu_delta(process_before, process_after)
                    )
                    end_ticks = _idle_ticks()
                    if safety_stop_reason is None:
                        for search_repeat in range(3):
                            search_order = (
                                ('F', 'MT') if (block * 3 + search_repeat) % 2 == 0 else ('MT', 'F')
                            )
                            searches[case_name].append(
                                _fixed_depth_searches(searchers, search_order)
                            )
                finally:
                    _set_default_cpu_sets(None)
                    _set_priority(previous_priority)
                raw_samples[case_name].extend(values)
                if start_ticks and end_ticks and end_ticks[1] > start_ticks[1]:
                    busy = 1 - (end_ticks[0] - start_ticks[0]) / (end_ticks[1] - start_ticks[1])
                    loads[case_name].append(busy)
                if safety_stop_reason is not None:
                    break
            if safety_stop_reason is not None:
                break
        if safety_stop_reason is not None:
            raw['safety_stop_reason'] = safety_stop_reason
            raw['partial_raw_samples_ns'] = raw_samples
            raw['partial_run_medians_ns'] = run_medians
            raw['completed_conditions'] = {
                name: len(values) == repeats for name, values in run_medians.items()
            }
        else:
            raw['safety_stop_reason'] = None
            block_count = math.ceil(repeats / 5)
            automatic_block_medians = [
                float(statistics.median(run_medians['affinity:automatic'][offset : offset + 5]))
                for offset in range(0, repeats, 5)
            ]
            for case_name, _, _ in cases:
                samples = raw_samples[case_name]
                measured_runs = run_medians[case_name]
                stats: dict[str, Any] = _quantiles(samples)
                stats['measurement_run_medians_ns'] = [int(value) for value in measured_runs]
                stats['process_cpu_s'] = process_cpu_times[case_name]
                stats['system_cpu_busy_fraction'] = (
                    statistics.fmean(loads[case_name]) if loads[case_name] else None
                )
                ratios = []
                for block in range(block_count):
                    offset = block * 5
                    automatic_median = automatic_block_medians[block]
                    for value in measured_runs[offset : min(offset + 5, repeats)]:
                        ratios.append(max(value, automatic_median) / min(value, automatic_median))
                stats['matched_automatic_block_medians_ns'] = [
                    int(automatic_block_medians[index // 5]) for index in range(len(measured_runs))
                ]
                stats['matched_block_ratios'] = ratios
                stats['ratio_vs_automatic_normal'] = max(
                    statistics.median(measured_runs),
                    statistics.median(run_medians['affinity:automatic']),
                ) / min(
                    statistics.median(measured_runs),
                    statistics.median(run_medians['affinity:automatic']),
                )
                stats['over_1_20_count'] = sum(ratio > 1.20 for ratio in ratios)
                stats['over_1_20_fraction'] = stats['over_1_20_count'] / len(ratios)
                stats['fixed_depth_searches'] = searches[case_name]
                stats['process_cpu_deltas'] = process_deltas[case_name]
                stats['measurement_process_pid'] = os.getpid()
                raw['conditions'][case_name] = stats
    finally:
        _set_default_cpu_sets(None)
        _set_priority(initial_priority)
    raw['finished_utc'] = datetime.now(UTC).isoformat()
    raw['observed_power_after'] = read_power()
    raw['power_state_unchanged'] = raw['observed_power_after'].get('source') == power_before.get(
        'source'
    ) and raw['observed_power_after'].get('power_saver') == power_before.get('power_saver')
    raw['restored_process_priority_class'] = initial_priority
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return raw


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=20)
    parser.add_argument('--power-label', choices=('AC', 'battery'), required=True)
    args = parser.parse_args()
    if args.repeats < 20:
        raise ValueError('repeats_must_be_at_least_20')
    print(json.dumps(run(args.output, args.repeats, args.power_label), ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
