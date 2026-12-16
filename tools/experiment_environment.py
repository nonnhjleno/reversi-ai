"""研究試行の電源、CPU、スタンバイを観測し、安全な境界で進行を制御する。"""

from __future__ import annotations

import ctypes
import platform
import statistics
import subprocess
import sys
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter, perf_counter_ns, sleep
from typing import TYPE_CHECKING, Literal, TypedDict
from uuid import uuid4
from xml.etree import ElementTree

from harness import evaluate
from tools.phase7_longrun_os import replace_json

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

_KERNEL = ctypes.WinDLL('kernel32', use_last_error=True) if sys.platform == 'win32' else None
_EVENT_NS = '{http://schemas.microsoft.com/win/2004/08/events/event}'
CPU_RATIO = 1.20


class EnvironmentStop(evaluate.ResearchInterrupted):
    """安全な境界で停止し、再開できる原証拠を残す。"""

    def __init__(self, reason: str, *, pair_complete: bool = False) -> None:
        """停止理由と、停止時点で完了receiptがあるかを保持する。"""
        super().__init__(reason)
        self.pair_complete = pair_complete


@dataclass(frozen=True)
class PowerPolicy:
    """研究試行に固定するAC必須条件とバッテリー駆動時の停止閾値。"""

    battery_stop_percent: int = 20
    require_ac: bool = False

    def __post_init__(self) -> None:
        """閾値とAC条件の型・値域を制限する。"""
        if type(self.battery_stop_percent) is not int or not 0 <= self.battery_stop_percent <= 100:
            raise ValueError('battery_stop_percent must be an integer from 0 to 100')
        if type(self.require_ac) is not bool:
            raise ValueError('require_ac must be a boolean')


class Power(TypedDict):
    """Windowsの生のフラグを残し、取得できた項目だけを解釈する。"""

    read_status: Literal['ok', 'failed', 'unsupported']
    source: Literal['ac', 'battery', 'no_battery', 'unknown']
    ac: int | None
    battery_flag: int | None
    battery_percent: int | None
    power_saver: bool | None
    error: int | None


def _decode_power(ac: int, flag: int, percent: int, saver: int) -> Power:
    """APIの不明値255と、バッテリー非搭載フラグ128を区別する。"""
    source: Literal['ac', 'battery', 'no_battery', 'unknown']
    if flag != 255 and flag & 128:
        source = 'no_battery'
    elif ac == 1:
        source = 'ac'
    elif ac == 0:
        source = 'battery'
    else:
        source = 'unknown'
    return {
        'read_status': 'ok',
        'source': source,
        'ac': ac,
        'battery_flag': flag,
        'battery_percent': percent if 0 <= percent <= 100 else None,
        'power_saver': bool(saver) if saver in (0, 1) else None,
        'error': None,
    }


def read_power() -> Power:
    """導入先の電源状態を読み取り、取得失敗も記録可能な値にする。"""
    data = (ctypes.c_ubyte * 12)()
    if _KERNEL is not None and _KERNEL.GetSystemPowerStatus(ctypes.byref(data)):
        return _decode_power(data[0], data[1], data[2], data[3])
    return {
        'read_status': 'unsupported' if _KERNEL is None else 'failed',
        'source': 'unknown',
        'ac': None,
        'battery_flag': None,
        'battery_percent': None,
        'power_saver': None,
        'error': ctypes.get_last_error() if _KERNEL is not None else None,
    }


def stop_reason(power: Power, policy: PowerPolicy) -> str | None:
    """次の着手または対局に進めない電源条件を返す。"""
    if power['read_status'] != 'ok':
        return 'power_status_unavailable'
    if policy.require_ac and power['source'] != 'ac':
        if power['source'] in ('battery', 'no_battery'):
            return 'ac_power_required'
        return 'power_source_unknown'
    if power['source'] in ('ac', 'no_battery'):
        return None
    if power['source'] != 'battery':
        return 'power_source_unknown'
    percent = power['battery_percent']
    if percent is None:
        return 'battery_percent_unknown'
    if percent <= policy.battery_stop_percent:
        return 'battery_at_or_below_threshold'
    return None


def _mode(power: Power) -> tuple[str, bool | None]:
    """残量の小さな変化を除き、CPU条件に関係する状態を返す。"""
    return power['source'], power['power_saver']


def _stratum(power: Power) -> str | None:
    """電源と節約状態が両方判明した場合に比較用の層を返す。"""
    saver = power['power_saver']
    if power['source'] == 'unknown' or saver is None:
        return None
    return f'{power["source"]}:saver_{"on" if saver else "off"}'


def _cpu_probe() -> list[int]:
    """Depthで使った整数処理を同じ範囲で5回計測する。"""
    samples = []
    for _ in range(5):
        started = perf_counter_ns()
        value = 7
        for index in range(90_000):
            value = (value ^ (index * 1327217885)) * 4294967357 & ((1 << 64) - 1)
        assert value
        samples.append(perf_counter_ns() - started)
    return samples


def _idle_ticks() -> tuple[int, int] | None:
    """累積idleと全CPU時間を読み、後でサンプル間の負荷を求める。"""
    times = [wintypes.FILETIME() for _ in range(3)]
    if _KERNEL is None or not _KERNEL.GetSystemTimes(*(ctypes.byref(t) for t in times)):
        return None
    idle, kernel, user = [(t.dwHighDateTime << 32) | t.dwLowDateTime for t in times]
    return idle, kernel + user


def _load(previous: tuple[int, int] | None, current: tuple[int, int] | None) -> float | None:
    """測定区間のidleと全CPU時間の差からCPU負荷を計算する。"""
    if previous is None or current is None or current[1] <= previous[1]:
        return None
    load = 1 - (current[0] - previous[0]) / (current[1] - previous[1])
    return load if 0 <= load <= 1 else None


def _memory() -> dict[str, int] | None:
    """Windowsが報告する物理メモリの全量と空きを取得する。"""
    data = (ctypes.c_ulonglong * 8)()
    ctypes.cast(data, ctypes.POINTER(wintypes.DWORD))[0] = ctypes.sizeof(data)
    if _KERNEL is None or not _KERNEL.GlobalMemoryStatusEx(ctypes.byref(data)):
        return None
    return {'total_bytes': data[1], 'available_bytes': data[2]}


def _process_cpu_snapshot() -> dict[str, object]:
    """PID・名前・累積CPU時間だけを読み、コマンドラインは取得しない。"""
    if _KERNEL is None:
        return {'status': 'unsupported', 'processes': []}
    try:
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        enum_processes = psapi.EnumProcesses
        enum_processes.argtypes = [
            ctypes.POINTER(wintypes.DWORD),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        enum_processes.restype = wintypes.BOOL
        capacity = 1024
        while True:
            pids = (wintypes.DWORD * capacity)()
            needed = wintypes.DWORD()
            if not enum_processes(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
                raise ctypes.WinError(ctypes.get_last_error())
            if needed.value < ctypes.sizeof(pids):
                break
            capacity *= 2
            if capacity > 32768:
                raise ValueError('process_list_exceeds_limit')

        class _FileTimes(ctypes.Structure):
            _fields_ = [
                ('creation', wintypes.FILETIME),
                ('exit', wintypes.FILETIME),
                ('kernel', wintypes.FILETIME),
                ('user', wintypes.FILETIME),
            ]

        _KERNEL.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        _KERNEL.OpenProcess.restype = ctypes.c_void_p
        _KERNEL.GetProcessTimes.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        _KERNEL.GetProcessTimes.restype = wintypes.BOOL
        _KERNEL.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        _KERNEL.QueryFullProcessImageNameW.restype = wintypes.BOOL
        _KERNEL.GetPriorityClass.argtypes = [ctypes.c_void_p]
        _KERNEL.GetPriorityClass.restype = wintypes.DWORD
        _KERNEL.CloseHandle.argtypes = [ctypes.c_void_p]
        _KERNEL.CloseHandle.restype = wintypes.BOOL

        def _ticks(value: wintypes.FILETIME) -> int:
            return (value.dwHighDateTime << 32) | value.dwLowDateTime

        processes: list[dict[str, object]] = []
        inaccessible = 0
        for pid in pids[: needed.value // ctypes.sizeof(wintypes.DWORD)]:
            handle = _KERNEL.OpenProcess(0x1000, False, pid)
            if not handle:
                inaccessible += 1
                continue
            try:
                created = wintypes.FILETIME()
                exited = wintypes.FILETIME()
                kernel_time = wintypes.FILETIME()
                user_time = wintypes.FILETIME()
                if not _KERNEL.GetProcessTimes(
                    handle,
                    ctypes.byref(created),
                    ctypes.byref(exited),
                    ctypes.byref(kernel_time),
                    ctypes.byref(user_time),
                ):
                    inaccessible += 1
                    continue
                path = ctypes.create_unicode_buffer(1024)
                length = wintypes.DWORD(len(path))
                name = None
                if _KERNEL.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
                    name = path.value.rsplit('\\', 1)[-1]
                processes.append(
                    {
                        'pid': int(pid),
                        'name': name,
                        'cpu_time_s': (_ticks(kernel_time) + _ticks(user_time)) / 10_000_000,
                        'priority_class': int(_KERNEL.GetPriorityClass(handle)) or None,
                    }
                )
            finally:
                _KERNEL.CloseHandle(handle)

        def _cpu_time_seconds(item: dict[str, object]) -> float:
            value = item.get('cpu_time_s')
            return float(value) if isinstance(value, (int, float)) else 0.0

        processes.sort(key=_cpu_time_seconds, reverse=True)
        return {
            'status': 'ok',
            'process_count': len(processes),
            'inaccessible_process_count': inaccessible,
            'processes': processes,
        }
    except (OSError, ValueError) as error:
        return {'status': 'failed', 'processes': [], 'error': str(error)}


def _system(argv: tuple[str, ...]) -> dict[str, object]:
    """環境観測コマンドと応答を保存する。失敗時も待ち続けない。"""
    try:
        result = subprocess.run(argv, capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'argv': argv, 'error': str(error)}
    return {
        'argv': argv,
        'exit_code': result.returncode,
        'out': result.stdout.decode('utf-8', 'replace'),
        'err': result.stderr.decode('utf-8', 'replace'),
    }


class _StandbyEvent(TypedDict):
    """Kernel-Powerのスタンバイ・復帰を表すイベント。"""

    id: int
    record: int
    utc: str | None


def _sleep_events() -> tuple[list[_StandbyEvent] | None, dict[str, object] | None]:
    """従来と同じイベントIDを読み、観測不能の理由も残す。"""
    observation = _system(
        (
            'wevtutil.exe',
            'qe',
            'System',
            "/q:*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and "
            '(EventID=42 or EventID=107 or EventID=506 or EventID=507)]]',
            '/rd:true',
            '/c:16',
            '/f:xml',
            '/e:Events',
            '/uni:false',
        )
    )
    raw = observation.get('out')
    if observation.get('exit_code') != 0 or not isinstance(raw, str):
        return None, observation
    try:
        events: list[_StandbyEvent] = []
        for item in ElementTree.fromstring(raw.strip()):
            system = item.find(f'{_EVENT_NS}System')
            if system is None:
                raise ValueError('standby event lacks System')
            created = system.find(f'{_EVENT_NS}TimeCreated')
            events.append(
                {
                    'id': int(system.findtext(f'{_EVENT_NS}EventID', '')),
                    'record': int(system.findtext(f'{_EVENT_NS}EventRecordID', '')),
                    'utc': None if created is None else created.get('SystemTime'),
                }
            )
    except (ElementTree.ParseError, ValueError):
        return None, observation
    return events, None


class _Sample(TypedDict):
    """境界で取得した生の電源・性能・スタンバイ情報。"""

    time: str
    power: Power
    power_before_cpu: Power
    cpu_samples_ns: list[int]
    cpu_median_ns: float
    idle_ticks: tuple[int, int] | None
    memory: dict[str, int] | None
    process_cpu: dict[str, object]
    events: list[_StandbyEvent] | None
    event_error: dict[str, object] | None


def _sample() -> _Sample:
    """電源はCPU計測の後に読み、次の処理直前の状態を記録する。"""
    events, error = _sleep_events()
    initial_power = read_power()
    samples = _cpu_probe()
    return {
        'time': datetime.now(UTC).isoformat(),
        'power': read_power(),
        'power_before_cpu': initial_power,
        'cpu_samples_ns': samples,
        'cpu_median_ns': float(statistics.median(samples)),
        'idle_ticks': _idle_ticks(),
        'memory': _memory(),
        'process_cpu': _process_cpu_snapshot(),
        'events': events,
        'event_error': error,
    }


def _event_id(sample: _Sample) -> int | None:
    """最新イベントの番号を返し、ログ欠測はNoneのまま扱う。"""
    events = sample['events']
    return None if events is None else max((item['record'] for item in events), default=0)


def _ratio(numbers: list[float]) -> float:
    """CPU計測の区間内変動比を求める。"""
    return max(numbers) / min(numbers)


class _Point(TypedDict):
    """局の境界または電源の変化と、その発生時刻。"""

    leg: int
    point: str
    time: str
    power: Power


@dataclass
class PairObservation:
    """完了ペアを保存した後に止める場合も、最初の停止理由を保持する。"""

    stop: str | None = None
    stop_at: str | None = None
    stop_leg: int | None = None
    stop_point: str | None = None
    stop_power: Power | None = None


@contextmanager
def observe_pair(
    attempt: Path, policy: PowerPolicy, *, workers: int = 1
) -> Iterator[PairObservation]:
    """先後ペアの電源変化と性能条件を試行内に保存する。"""
    before = _sample()
    points: list[_Point] = []
    after = None
    observation = PairObservation()

    def record_stop(reason: str | None, power: Power, *, leg: int | None, point: str) -> None:
        """最初の環境違反時刻・対局境界・実測値を保持する。"""
        if reason is not None and observation.stop is None:
            observation.stop = reason
            observation.stop_at = datetime.now(UTC).isoformat()
            observation.stop_leg = leg
            observation.stop_point = point
            observation.stop_power = power

    def checkpoint(leg: int, point: str) -> None:
        """着手前に安全性を再確認し、状態変化と開局・終局を記録する。"""
        power = read_power()
        if not points or point != 'turn' or power != points[-1]['power']:
            points.append(
                {
                    'leg': leg,
                    'point': point,
                    'time': datetime.now(UTC).isoformat(),
                    'power': power,
                }
            )
        record_stop(stop_reason(power, policy), power, leg=leg, point=point)
        if point != 'end' and observation.stop:
            raise EnvironmentStop(observation.stop)

    try:
        record_stop(stop_reason(before['power'], policy), before['power'], leg=None, point='before')
        if observation.stop:
            raise EnvironmentStop(observation.stop)
        with evaluate.observe_game_boundaries(checkpoint):
            yield observation
        after = _sample()
        record_stop(stop_reason(after['power'], policy), after['power'], leg=None, point='after')
    finally:
        powers = [
            before['power_before_cpu'],
            before['power'],
            *(point['power'] for point in points),
        ]
        blockers = []
        ratio = None
        load = None
        if after is None:
            blockers.append('interrupted')
        else:
            powers.extend((after['power_before_cpu'], after['power']))
            ratio = _ratio([before['cpu_median_ns'], after['cpu_median_ns']])
            load = _load(before['idle_ticks'], after['idle_ticks'])
            start_event, end_event = _event_id(before), _event_id(after)
            if start_event is None or end_event is None:
                blockers.append('standby_log_unavailable')
            elif start_event != end_event:
                blockers.append('standby_event')
            if ratio > CPU_RATIO:
                blockers.append('cpu_unstable')
            if load is None:
                blockers.append('cpu_load_unavailable')
        strata = {_stratum(power) for power in powers}
        if len(strata) != 1 or None in strata:
            blockers.append('mixed_or_unknown_power')
        if any(stop_reason(power, policy) for power in powers):
            blockers.append('unsafe_or_unknown_power')
        if observation.stop == 'ac_power_required':
            blockers.append('ac_power_violation')
        if workers != 1:
            blockers.append('parallel_execution')
        if [point['leg'] for point in points if point['point'] == 'end'] != [0, 1]:
            blockers.append('incomplete_pair')
        replace_json(
            attempt / 'environment.json',
            {
                'version': 1,
                'pair': attempt.parent.name,
                'attempt': attempt.name,
                'battery_stop_percent': policy.battery_stop_percent,
                'require_ac': policy.require_ac,
                'workers': workers,
                'before': before,
                'observations': points,
                'after': after,
                'cpu_ratio': ratio,
                'cpu_load': load,
                'stratum': next(iter(strata)) if len(strata) == 1 else None,
                'blockers': blockers,
                'stop_reason': observation.stop,
                'stop': (
                    None
                    if observation.stop is None
                    else {
                        'reason': observation.stop,
                        'at': observation.stop_at,
                        'leg': observation.stop_leg,
                        'point': observation.stop_point,
                        'power': observation.stop_power,
                    }
                ),
            },
        )


class Environment:
    """共通のペア境界監視。CPUの基準を同一電源条件の区間に限る。"""

    def __init__(self, output: Path, policy: PowerPolicy, *, stage: str) -> None:
        self.root = output / 'environment'
        self.policy = policy
        self.stage = stage
        self.session = uuid4().hex[:10]
        self.sequence = 0
        self.epoch = 0
        self._mode: tuple[str, bool | None] | None = None
        self._range: tuple[float, float] | None = None
        self._last: _Sample | None = None

    @contextmanager
    def hold(self) -> Iterator[None]:
        """Windowsの一時的なスリープ抑止を設定し、終了時に解除する。"""
        self.root.mkdir(parents=True, exist_ok=True)
        if _KERNEL is None or not _KERNEL.SetThreadExecutionState(0x80000003):
            raise EnvironmentStop('process_scoped_power_hold_failed')
        try:
            power = read_power()
            reason = stop_reason(power, self.policy)
            replace_json(
                self.root / f'{self.stage}-{self.session}-machine.json',
                {
                    'platform': platform.platform(),
                    'power': power,
                    'battery_stop_percent': self.policy.battery_stop_percent,
                    'require_ac': self.policy.require_ac,
                    'memory': _memory(),
                    'current_plan': _system(('powercfg.exe', '/getactivescheme')),
                    'stop_reason': reason,
                },
            )
            if reason:
                raise EnvironmentStop(reason)
            yield
        finally:
            _KERNEL.SetThreadExecutionState(0x80000000)

    def boundary(self, label: str, *, stop_requested: Callable[[], bool] | None = None) -> float:
        """低残量では待たずに停止し、CPU・スタンバイの回復待ちだけに上限を設ける。"""
        started = perf_counter()
        recovery: tuple[tuple[str, bool | None], float] | None = None
        for wait_count in range(41):
            if stop_requested is not None and stop_requested():
                raise EnvironmentStop('user requested a stop during environmental recovery')
            data = _sample()
            mode = _mode(data['power'])
            transition = _mode(data['power_before_cpu']) != mode
            value = data['cpu_median_ns']
            last = self._last
            old_event = None if last is None else _event_id(last)
            event = _event_id(data)
            standby_changed = old_event is not None and event is not None and event != old_event
            load = _load(last['idle_ticks'] if last is not None else None, data['idle_ticks'])
            self._last = data

            # 区間内のCPU比を使う。ACとバッテリー間の速度差は再開条件に入れない。
            prior = self._range if self._mode == mode and not transition else None
            numbers = [value] if prior is None else [*prior, value]
            if wait_count:
                numbers = (
                    [recovery[1], value]
                    if recovery and recovery[0] == mode and not transition
                    else [value]
                )
            ratio = _ratio(numbers)
            power_failure = stop_reason(data['power'], self.policy)
            pause = power_failure
            if not pause:
                if data['event_error'] is not None:
                    pause = 'standby_log_unavailable'
                elif standby_changed:
                    pause = 'standby_event'
                elif ratio > CPU_RATIO:
                    pause = 'cpu_ratio_above_1_20'
                elif prior is None and len(numbers) == 1:
                    pause = 'confirm_recovery_sample'
                elif wait_count and len(numbers) == 1:
                    pause = 'confirm_recovery_sample'
            if not pause:
                if self._range is not None and (self._mode != mode or wait_count):
                    self.epoch += 1
                self._mode = mode
                self._range = None if transition else (min(numbers), max(numbers))
            self.sequence += 1
            replace_json(
                self.root / f'{self.stage}-{self.session}-{self.sequence:04}.json',
                {
                    **data,
                    'stage': self.stage,
                    'boundary': label,
                    'session': self.session,
                    'sequence': self.sequence,
                    'epoch': self.epoch,
                    'require_ac': self.policy.require_ac,
                    'power_stratum': _stratum(data['power']),
                    'cpu_load_since_boundary': load,
                    'epoch_ratio_if_included': ratio,
                    'standby_changed': standby_changed,
                    'pause': pause,
                },
            )
            if power_failure:
                raise EnvironmentStop(power_failure)
            if pause is None:
                return perf_counter() - started
            recovery = (
                (mode, value)
                if event is not None and not standby_changed and not transition
                else None
            )
            if wait_count < 40:
                sleep(15)
        raise EnvironmentStop('environment_unstable_for_ten_minutes')
