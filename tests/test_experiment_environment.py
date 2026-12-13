"""電源の境界値、対局中断と性能条件の回帰を検証する。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import evaluate
from tools import development_pairs
from tools import experiment_environment as env
from tools.manual_b_backend import _performance_metrics, eligible

PLAYER = Path(__file__).resolve().parents[1] / 'baselines/random_v0/reversi.py'


@pytest.mark.parametrize(
    ('ac', 'flag', 'percent', 'saver', 'reason'),
    [
        (1, 1, 100, 0, None),
        (1, 2, 10, 0, None),
        (1, 255, 255, 0, None),
        (0, 1, 80, 0, None),
        (0, 2, 21, 0, None),
        (0, 2, 20, 0, 'battery_at_or_below_threshold'),
        (0, 2, 19, 0, 'battery_at_or_below_threshold'),
        (0, 2, 80, 1, None),
        (0, 255, 255, 0, 'battery_percent_unknown'),
        (255, 255, 255, 255, 'power_source_unknown'),
        (255, 128, 255, 0, None),
    ],
)
def test_power_policy(ac, flag, percent, saver, reason):
    """20%ちょうど、節約モードと取得済み非搭載を個別に確認する。"""
    assert env.stop_reason(env._decode_power(ac, flag, percent, saver), env.PowerPolicy()) == reason


def test_power_read_failure_is_not_no_battery(monkeypatch):
    monkeypatch.setattr(env, '_KERNEL', SimpleNamespace(GetSystemPowerStatus=lambda ptr: 0))
    monkeypatch.setattr(env.ctypes, 'get_last_error', lambda: 123, raising=False)
    power = env.read_power()
    assert power['read_status'] == 'failed'
    assert power['error'] == 123
    assert power['source'] == 'unknown'
    assert env.stop_reason(power, env.PowerPolicy()) == 'power_status_unavailable'


def test_configurable_threshold():
    power = env._decode_power(0, 2, 21, 1)
    assert env.stop_reason(power, env.PowerPolicy(21)) == 'battery_at_or_below_threshold'
    assert env.stop_reason(power, env.PowerPolicy(19)) is None
    for value in (-1, 101, True, 20.5):
        with pytest.raises(ValueError, match='battery_stop_percent'):
            env.PowerPolicy(value)


def test_environment_sample_keeps_process_cpu_snapshot(monkeypatch):
    power = env._decode_power(1, 1, 75, 0)
    processes = {
        'status': 'ok',
        'processes': [{'pid': 42, 'name': 'python.exe', 'cpu_time_s': 1.25}],
    }
    monkeypatch.setattr(env, '_sleep_events', lambda: ([], None))
    monkeypatch.setattr(env, 'read_power', lambda: power)
    monkeypatch.setattr(env, '_cpu_probe', lambda: [10, 11, 12, 13, 14])
    monkeypatch.setattr(env, '_idle_ticks', lambda: (10, 20))
    monkeypatch.setattr(env, '_memory', lambda: None)
    monkeypatch.setattr(env, '_process_cpu_snapshot', lambda: processes)

    sample = env._sample()

    assert sample['process_cpu'] is processes


def test_power_hold_is_process_scoped_and_released_after_exception(tmp_path, monkeypatch):
    calls = []
    kernel = SimpleNamespace(
        SetThreadExecutionState=lambda flags: calls.append(flags) or 1,
    )
    monkeypatch.setattr(env, '_KERNEL', kernel)
    monkeypatch.setattr(env, '_system', lambda argv: {'argv': argv, 'exit_code': 0})
    monkeypatch.setattr(env, 'read_power', lambda: env._decode_power(1, 1, 80, 0))
    monkeypatch.setattr(env, '_memory', lambda: None)
    guard = env.Environment(tmp_path, env.PowerPolicy(), stage='test')

    with pytest.raises(RuntimeError, match='interrupted'):
        with guard.hold():
            raise RuntimeError('interrupted')

    assert calls == [0x80000003, 0x80000000]


def _sample(power: env.Power, median: float, idle: tuple[int, int] = (10, 100)) -> env._Sample:
    """OSや壁時計に依存しない境界サンプルを組み立てる。"""
    return {
        'time': '2026-12-11T00:00:00+00:00',
        'power': power,
        'power_before_cpu': power,
        'cpu_samples_ns': [int(median)] * 5,
        'cpu_median_ns': median,
        'idle_ticks': idle,
        'memory': None,
        'events': [],
        'event_error': None,
    }


def test_battery_cpu_epoch_does_not_wait_for_ac(tmp_path, monkeypatch):
    ac = env._decode_power(1, 1, 80, 0)
    battery = env._decode_power(0, 1, 80, 0)
    saver = env._decode_power(0, 1, 80, 1)
    fake = iter(
        [
            _sample(ac, 100),
            _sample(ac, 105),
            _sample(battery, 220),
            _sample(battery, 225),
            _sample(battery, 230),
            _sample(saver, 400),
            _sample(saver, 405),
            _sample(ac, 100),
            _sample(ac, 105),
        ]
    )
    monkeypatch.setattr(env, '_sample', lambda: next(fake))
    waited = []
    monkeypatch.setattr(env, 'sleep', waited.append)
    monitor = env.Environment(tmp_path, env.PowerPolicy(), stage='test')
    monitor.root.mkdir()
    for label in ('start', 'unplug', 'battery', 'saver', 'plug'):
        monitor.boundary(label)
    logs = [json.loads(path.read_bytes()) for path in sorted(monitor.root.glob('*.json'))]
    final = {}
    for row in logs:
        if row['pause'] is None:
            final[row['boundary']] = row
    assert [final[name]['epoch'] for name in ('start', 'unplug', 'battery', 'saver', 'plug')] == [
        0,
        1,
        1,
        2,
        3,
    ]
    assert [
        final[name]['power']['source'] for name in ('start', 'unplug', 'battery', 'saver', 'plug')
    ] == [
        'ac',
        'battery',
        'battery',
        'battery',
        'ac',
    ]
    assert len(waited) == 4


def test_power_switch_during_probe_does_not_seed_next_cpu_epoch(tmp_path, monkeypatch):
    ac = env._decode_power(1, 1, 80, 0)
    battery = env._decode_power(0, 1, 80, 0)
    transition = _sample(battery, 100)
    transition['power_before_cpu'] = ac
    records = iter(
        [
            _sample(ac, 100),
            _sample(ac, 105),
            transition,
            _sample(battery, 230),
            _sample(battery, 235),
            _sample(battery, 240),
            _sample(battery, 245),
        ]
    )
    monkeypatch.setattr(env, '_sample', lambda: next(records))
    monkeypatch.setattr(env, 'sleep', lambda _seconds: None)
    monitor = env.Environment(tmp_path, env.PowerPolicy(), stage='test')
    monitor.root.mkdir()
    for label in ('ac', 'unplug-during-probe', 'battery'):
        monitor.boundary(label)
    assert monitor.epoch == 1


def test_cpu_instability_waits_for_two_battery_samples(tmp_path, monkeypatch):
    power = env._decode_power(0, 1, 80, 0)
    fake = iter([_sample(power, value) for value in (100, 110, 200, 210, 220)])
    monkeypatch.setattr(env, '_sample', lambda: next(fake))
    waited = []
    monkeypatch.setattr(env, 'sleep', waited.append)
    monitor = env.Environment(tmp_path, env.PowerPolicy(), stage='test')
    monitor.root.mkdir()
    monitor.boundary('first')
    monitor.boundary('recovered')
    assert waited == [15, 15]
    assert monitor.epoch == 1


def test_first_boundary_confirms_two_cpu_samples_before_start(tmp_path, monkeypatch):
    power = env._decode_power(0, 1, 80, 0)
    fake = iter([_sample(power, value) for value in (100, 110, 115)])
    monkeypatch.setattr(env, '_sample', lambda: next(fake))
    waited = []
    monkeypatch.setattr(env, 'sleep', waited.append)
    monitor = env.Environment(tmp_path, env.PowerPolicy(), stage='test')
    monitor.root.mkdir()

    monitor.boundary('first')

    assert waited == [15]
    assert monitor._range == (100, 110)


def _play_pair(attempt, _task):
    """実際の子プロセスと既存の取得チェックポイントを通す。"""
    result = evaluate.evaluate(PLAYER, PLAYER, games=2, evidence_dir=attempt / 'r')
    assert len(result['games']) == 2
    assert all(game['protocol_status'] == 'verified' for game in result['games'])
    (attempt / 'result.json').write_text('2', encoding='utf-8')
    return 2


def _verified_pair(attempt, _task):
    """適格マーカーから再利用した局数を読む。"""
    return int((attempt / 'result.json').read_text(encoding='utf-8'))


def test_low_battery_before_pair_does_not_launch(tmp_path, monkeypatch):
    low = env._decode_power(0, 2, 20, 0)
    monkeypatch.setattr(env, '_sample', lambda: _sample(low, 100))

    def unexpected(*args):
        pytest.fail('a new pair was started below the battery threshold')

    root = tmp_path / 'pairs'
    with pytest.raises(env.EnvironmentStop, match='battery_at_or_below_threshold'):
        development_pairs.run_pairs(
            root,
            {'01-test': None},
            {},
            unexpected,
            _verified_pair,
            workers=1,
            environment=env.PowerPolicy(),
        )
    assert not list(root.rglob('complete.json'))
    (observation,) = root.rglob('environment.json')
    assert json.loads(observation.read_bytes())['before']['power']['battery_percent'] == 20


def test_stop_during_game_and_resume_from_partial_checkpoint(tmp_path, monkeypatch):
    high = env._decode_power(0, 1, 80, 0)
    low = env._decode_power(0, 2, 20, 0)
    samples = iter([high, high, low])
    monkeypatch.setattr(env, 'read_power', lambda: next(samples))
    monkeypatch.setattr(env, '_sample', lambda: _sample(high, 100))
    root = tmp_path / 'pairs'
    tasks = {'01-test': None}
    policy = env.PowerPolicy()
    with pytest.raises(env.EnvironmentStop, match='battery_at_or_below_threshold'):
        development_pairs.run_pairs(
            root,
            tasks,
            {},
            _play_pair,
            _verified_pair,
            workers=1,
            environment=policy,
        )
    assert not list(root.rglob('complete.json'))
    (partial,) = root.rglob('run-state.json')
    original = partial.read_bytes()
    interrupted = json.loads(original)
    assert interrupted['report_state'] == 'partial'
    assert interrupted['games'] == []
    assert interrupted['progress']['completed_games'] == 0
    assert len(interrupted['progress']['interrupted_legs']) == 1
    (error,) = root.rglob('error.json')
    assert 'battery_at_or_below_threshold' in error.read_text(encoding='utf-8')

    with pytest.raises(ValueError, match='pair_schedule_changed'):
        development_pairs.run_pairs(
            root,
            tasks,
            {},
            _play_pair,
            _verified_pair,
            workers=1,
            resume=True,
            environment=env.PowerPolicy(25),
        )
    monkeypatch.setattr(env, 'read_power', lambda: high)
    assert development_pairs.run_pairs(
        root,
        tasks,
        {},
        _play_pair,
        _verified_pair,
        workers=1,
        resume=True,
        environment=policy,
    ) == [2]
    assert partial.read_bytes() == original
    (complete,) = root.rglob('complete.json')
    assert 'environment.json' in json.loads(complete.read_bytes())


@pytest.mark.parametrize('plugged_first', [True, False])
def test_pair_records_power_change_without_chess_ineligibility(
    tmp_path, monkeypatch, plugged_first
):
    ac = env._decode_power(1, 1, 80, 0)
    battery = env._decode_power(0, 1, 80, 0)
    first, second = (ac, battery) if plugged_first else (battery, ac)
    readings = iter([_sample(first, 100, (10, 100)), _sample(second, 100, (20, 200))])
    monkeypatch.setattr(env, '_sample', lambda: next(readings))
    powers = iter([first, second, second, second, second, second])
    monkeypatch.setattr(env, 'read_power', lambda: next(powers))
    with env.observe_pair(tmp_path, env.PowerPolicy()):
        monitor = evaluate._game_checkpoint.get()
        assert monitor is not None
        for leg in (0, 1):
            for point in ('start', 'turn', 'end'):
                monitor(leg, point)
    recorded = json.loads((tmp_path / 'environment.json').read_bytes())
    assert recorded['stratum'] is None
    assert recorded['blockers'] == ['mixed_or_unknown_power']
    assert recorded['observations'][1]['power'] == second
    assert eligible(
        {
            'status': 'eligible',
            'over7': 0,
            'faults': [],
            'fixed_incomplete': 0,
            'legs': [{}, {}],
            'environment': recorded,
        }
    )


def test_low_battery_after_completed_pair_preserves_receipt(tmp_path, monkeypatch):
    high = env._decode_power(0, 1, 80, 0)
    low = env._decode_power(0, 2, 20, 0)
    fake = iter([_sample(high, 100), _sample(low, 100)])
    monkeypatch.setattr(env, '_sample', lambda: next(fake))

    def complete(attempt, task):
        (attempt / 'result.json').write_text('2', encoding='utf-8')
        return 2

    root = tmp_path / 'pairs'
    with pytest.raises(env.EnvironmentStop, match='battery_at_or_below_threshold'):
        development_pairs.run_pairs(
            root,
            {'01-first': None, '02-second': None},
            {},
            complete,
            _verified_pair,
            workers=1,
            environment=env.PowerPolicy(),
        )
    (marker,) = root.rglob('complete.json')
    assert marker.parent.parent.name == '01-first'
    assert not list(root.rglob('error.json'))
    assert not (root / '02-second').exists()


def test_stratified_performance_comparison():
    """別電源の安定ペアをそれぞれ集計し、混在を同条件として採用しない。"""
    depth = SimpleNamespace(group_stats=lambda pairs: {'pairs': len(pairs)})

    def record(stratum, speed):
        return {
            'environment': {
                'stratum': stratum,
                'blockers': [],
                'cpu_load': 0.1,
                'before': {'cpu_median_ns': speed},
                'after': {'cpu_median_ns': speed},
            }
        }

    plugged = record('ac:saver_off', 100)
    battery = record('battery:saver_off', 210)
    blocked = {'environment': {'blockers': ['mixed_or_unknown_power']}}
    assert _performance_metrics(depth, [battery, battery])['status'] == 'comparable'
    separate = _performance_metrics(depth, [plugged, battery, blocked])
    assert separate['status'] == 'diagnostic_only'
    assert separate['excluded_by_reason'] == {'mixed_or_unknown_power': 1}
    assert set(separate['strata']) == {'ac:saver_off', 'battery:saver_off'}
    drifted = _performance_metrics(depth, [battery, record('battery:saver_off', 300)])
    assert drifted['status'] == 'diagnostic_only'
    assert drifted['strata']['battery:saver_off']['status'] == 'cpu_drift'
