"""電源の境界値、対局中断と性能条件の回帰を検証する。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import evaluate
from tools import development_pairs
from tools import experiment_environment as env
from tools import ordering_3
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
    assert env.stop_reason(power, env.PowerPolicy(require_ac=True)) == 'power_status_unavailable'


def test_configurable_threshold():
    power = env._decode_power(0, 2, 21, 1)
    assert env.stop_reason(power, env.PowerPolicy(21)) == 'battery_at_or_below_threshold'
    assert env.stop_reason(power, env.PowerPolicy(19)) is None
    for value in (-1, 101, True, 20.5):
        with pytest.raises(ValueError, match='battery_stop_percent'):
            env.PowerPolicy(value)


def test_ac_requirement_rejects_battery_and_unconfirmed_power() -> None:
    """AC必須時は十分な残量やバッテリー非搭載をAC接続の代わりにしない。"""
    policy = env.PowerPolicy(require_ac=True)
    assert env.stop_reason(env._decode_power(1, 1, 80, 0), policy) is None
    assert env.stop_reason(env._decode_power(0, 1, 80, 0), policy) == 'ac_power_required'
    assert env.stop_reason(env._decode_power(0, 128, 255, 0), policy) == 'ac_power_required'
    assert env.stop_reason(env._decode_power(255, 255, 255, 0), policy) == 'power_source_unknown'


def test_ac_requirement_rejects_startup_and_records_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """起動時にAC未接続ならsleep holdを解除し、実測状態を証拠へ保存する。"""
    calls = []
    monkeypatch.setattr(
        env,
        '_KERNEL',
        SimpleNamespace(SetThreadExecutionState=lambda flags: calls.append(flags) or 1),
    )
    battery = env._decode_power(0, 1, 80, 0)
    monkeypatch.setattr(env, 'read_power', lambda: battery)
    monkeypatch.setattr(env, '_memory', lambda: None)
    monkeypatch.setattr(env, '_system', lambda _argv: {'exit_code': 0})
    guard = env.Environment(tmp_path, env.PowerPolicy(require_ac=True), stage='test')

    with pytest.raises(env.EnvironmentStop, match='ac_power_required'):
        with guard.hold():
            pytest.fail('AC未接続で実行本体へ進んだ')

    (snapshot,) = (tmp_path / 'environment').glob('test-*-machine.json')
    record = json.loads(snapshot.read_bytes())
    assert record['power'] == battery
    assert record['require_ac'] is True
    assert record['stop_reason'] == 'ac_power_required'
    assert calls == [0x80000003, 0x80000000]


def test_ac_requirement_rejects_pair_before_collection_and_saves_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ペア開始時のAC逸脱を対局前に止め、pairと取得状態を保存する。"""
    battery = env._decode_power(0, 1, 80, 0)
    monkeypatch.setattr(env, '_sample', lambda: _sample(battery, 100))

    def unexpected(_attempt, _task):
        pytest.fail('AC未接続でpair collectionを開始した')

    pairs_root = tmp_path / 'pairs'
    pairs_root.mkdir()
    with pytest.raises(env.EnvironmentStop, match='ac_power_required'):
        development_pairs._pair(
            ('01-test', None),
            root=pairs_root,
            collect=unexpected,
            verify=lambda _attempt, _task: None,
            environment=env.PowerPolicy(require_ac=True),
            workers=1,
        )

    (record_path,) = (tmp_path / 'pairs' / '01-test').glob('*/environment.json')
    record = json.loads(record_path.read_bytes())
    assert record['pair'] == '01-test'
    assert record['require_ac'] is True
    assert record['stop_reason'] == 'ac_power_required'
    assert record['stop']['point'] == 'before'
    assert record['stop']['power'] == battery
    assert list((tmp_path / 'pairs' / '01-test').glob('*/error.json'))


def test_ac_requirement_stops_during_game_boundary_and_records_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """対局中のturn境界でAC切断を検出し、局と取得時刻を保存する。"""
    ac = env._decode_power(1, 1, 80, 0)
    battery = env._decode_power(0, 1, 80, 0)
    monkeypatch.setattr(env, '_sample', lambda: _sample(ac, 100))
    monkeypatch.setattr(env, 'read_power', lambda: battery)
    attempt = tmp_path / '01-test' / 'attempt'
    attempt.mkdir(parents=True)

    with pytest.raises(env.EnvironmentStop, match='ac_power_required'):
        with env.observe_pair(attempt, env.PowerPolicy(require_ac=True)):
            checkpoint = evaluate._game_checkpoint.get()
            assert checkpoint is not None
            checkpoint(0, 'turn')

    record = json.loads((attempt / 'environment.json').read_bytes())
    assert record['stop']['reason'] == 'ac_power_required'
    assert record['stop']['leg'] == 0
    assert record['stop']['point'] == 'turn'
    assert record['stop']['at']
    assert record['stop']['power'] == battery
    assert 'ac_power_violation' in record['blockers']


def test_ac_violation_on_partial_pair_blocks_automatic_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """対局中のAC逸脱を記録した不完了pairはresumeで再実行しない。"""
    ac = env._decode_power(1, 1, 80, 0)
    battery = env._decode_power(0, 1, 80, 0)
    monkeypatch.setattr(env, '_sample', lambda: _sample(ac, 100))
    readings = iter([ac, battery])
    monkeypatch.setattr(env, 'read_power', lambda: next(readings))
    root = tmp_path / 'pairs'
    root.mkdir()
    policy = env.PowerPolicy(require_ac=True)

    def interrupted(attempt, _task):
        checkpoint = evaluate._game_checkpoint.get()
        assert checkpoint is not None
        checkpoint(0, 'start')
        checkpoint(0, 'turn')

    with pytest.raises(env.EnvironmentStop, match='ac_power_required'):
        development_pairs._pair(
            ('01-test', None),
            root=root,
            collect=interrupted,
            verify=lambda _attempt, _task: None,
            environment=policy,
            workers=1,
        )

    attempts = [path for path in (root / '01-test').iterdir() if path.is_dir()]
    assert len(attempts) == 1
    environment_record = json.loads((attempts[0] / 'environment.json').read_bytes())
    assert environment_record['stop']['point'] == 'turn'
    assert (attempts[0] / 'error.json').is_file()
    monkeypatch.setattr(env, 'read_power', lambda: ac)

    with pytest.raises(env.EnvironmentStop, match='ac_power_required') as resumed:
        development_pairs._pair(
            ('01-test', None),
            root=root,
            collect=lambda _attempt, _task: pytest.fail('AC-violating pair was replayed'),
            verify=lambda _attempt, _task: None,
            environment=policy,
            workers=1,
        )

    assert resumed.value.pair_complete is False
    assert [path for path in (root / '01-test').iterdir() if path.is_dir()] == attempts


def test_ac_requirement_is_rechecked_at_resume_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """resume時のpair境界でもバッテリー状態を適格として通さない。"""
    battery = env._decode_power(0, 1, 80, 0)
    monkeypatch.setattr(env, '_sample', lambda: _sample(battery, 100))
    guard = env.Environment(tmp_path, env.PowerPolicy(require_ac=True), stage='resume')
    guard.root.mkdir()

    with pytest.raises(env.EnvironmentStop, match='ac_power_required'):
        guard.boundary('resume:pair:01-test')

    (record_path,) = (tmp_path / 'environment').glob('resume-*.json')
    record = json.loads(record_path.read_bytes())
    assert record['boundary'] == 'resume:pair:01-test'
    assert record['require_ac'] is True
    assert record['pause'] == 'ac_power_required'


def test_completed_pair_violation_is_diagnostic_before_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終局境界で検出したAC逸脱を完了receipt前に診断分類し、再開でも停止する。"""
    ac = env._decode_power(1, 1, 80, 0)
    battery = env._decode_power(0, 1, 80, 0)
    samples = iter([_sample(ac, 100), _sample(battery, 100)])
    monkeypatch.setattr(env, '_sample', lambda: next(samples))
    readings = iter([ac, ac, ac, ac, battery])
    monkeypatch.setattr(env, 'read_power', lambda: next(readings))
    root = tmp_path / 'pairs'
    root.mkdir()

    def collect(attempt, _task):
        checkpoint = evaluate._game_checkpoint.get()
        assert checkpoint is not None
        checkpoint(0, 'start')
        checkpoint(0, 'end')
        checkpoint(1, 'start')
        checkpoint(1, 'end')
        result = {'status': 'eligible', 'faults': []}
        (attempt / 'pair-result.json').write_text(json.dumps(result), encoding='utf-8')
        return result

    with pytest.raises(env.EnvironmentStop) as failure:
        development_pairs._pair(
            ('01-test', None),
            root=root,
            collect=collect,
            verify=lambda _attempt, _task: None,
            environment=env.PowerPolicy(require_ac=True),
            workers=1,
            finalize_environment=ordering_3._finalize_pair_environment,
        )

    assert failure.value.pair_complete is True
    (attempt,) = [path for path in (root / '01-test').iterdir() if path.is_dir()]
    result = json.loads((attempt / 'pair-result.json').read_bytes())
    receipt = json.loads((attempt / 'complete.json').read_bytes())
    assert result['status'] == 'diagnostic'
    assert result['faults'] == ['ac_power_violation']
    assert receipt['pair-result.json'] == development_pairs._inventory(attempt)['pair-result.json']
    with pytest.raises(env.EnvironmentStop, match='ac_power_required') as resumed:
        development_pairs._pair(
            ('01-test', None),
            root=root,
            collect=lambda _attempt, _task: pytest.fail('completed pair was replayed'),
            verify=lambda path, _task: json.loads((path / 'pair-result.json').read_bytes()),
            environment=env.PowerPolicy(require_ac=True),
            workers=1,
        )
    assert resumed.value.pair_complete is True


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
