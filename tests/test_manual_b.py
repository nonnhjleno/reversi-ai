"""Manual-Bの候補・選定・キャッシュ・再開の契約を小規模に検証する。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.manual_b import DEFAULT_CONFIG, Study, registered
from tools.manual_b_report import write_report
from tools.manual_b_state import (
    BASELINE,
    BOUNDS,
    LIMITS,
    ORDER,
    STEPS,
    Event,
    Request,
    Result,
    digest,
    distance,
    neighbors,
    reconstruct,
    weights_id,
)
from tools.phase7_longrun_os import replace_json


def _event(request: Request, *, double_points: int, margin: int = 24) -> Event:
    result: Result = {
        'games': 24,
        'points_twice': double_points,
        'margin_sum': margin,
        'safe': True,
        'metrics': {'win': 12, 'loss': 12, 'draw': 0, 'point_ci': [0.4, 0.6], 'margin_ci': [-1, 2]},
        'evidence_sha256': '5' * 64,
    }
    return {
        'request': request.data(),
        'key': digest(request.data()),
        'result': result,
        'cache_hit': False,
        'seconds': 1.0,
        'saved_seconds': 0.0,
    }


def _campaign(*, advance: bool, b4_wins: bool = True, design=None) -> list[Event]:
    from tools.manual_b_state import FIXED_DESIGN

    design = design or FIXED_DESIGN
    first, second, third, final = design.stages
    events: list[Event] = []
    while request := reconstruct(events, design=design).next:
        points = 24
        if (
            advance
            and request.stage == first
            and request.coordinate == design.order[0]
            and request.direction == -1
        ):
            points = 26
        elif request.stage in (second, third) or (request.stage == final and b4_wins):
            points = 28
        events.append(_event(request, double_points=points))
    return events


def _study(tmp_path: Path) -> Study:
    study = Study(DEFAULT_CONFIG, tmp_path / 'assets')
    study.output.mkdir(parents=True)
    replace_json(study.runner_path, {'test': 'configuration'})
    replace_json(study.output / 'preregister.json', {'test': 'legacy configuration'})
    return study


def test_bounds_corner_and_order() -> None:
    minus, plus = neighbors(BASELINE, 1, STEPS[1])
    assert minus == (-1, (100, 24, 5, -6, 25, -35, -12, 0))
    assert plus == (1, (100, 40, 5, -6, 25, -35, -12, 0))
    assert distance(minus[1]) == distance(plus[1])
    assert weights_id(minus[1]) != weights_id(plus[1])
    edge = (*BASELINE[:1], BOUNDS[1][0], *BASELINE[2:])
    assert [direction for direction, _ in neighbors(edge, 1, 8)] == [1]
    with pytest.raises(ValueError, match='coordinate'):
        neighbors(BASELINE, 0, 1)


def test_first_update_sets_next_coordinate_incumbent() -> None:
    left = reconstruct([]).next
    assert left is not None and left.direction == -1
    one = [_event(left, double_points=26)]
    right = reconstruct(one).next
    assert right is not None and right.direction == 1 and right.opponent == BASELINE
    two = [*one, _event(right, double_points=26)]
    got = reconstruct(two)
    assert got.weights == left.candidate
    assert got.next is not None and got.next.opponent == left.candidate and got.next.coordinate == 7
    assert got.route[0]['after'] == list(left.candidate)


def test_rank_points_then_margin_and_suppress_nonpositive_margin() -> None:
    left = reconstruct([]).next
    assert left is not None
    one = [_event(left, double_points=28, margin=0)]
    right = reconstruct(one).next
    assert right is not None
    assert reconstruct([*one, _event(right, double_points=26)]).weights == right.candidate
    one = [_event(left, double_points=26)]
    assert (
        reconstruct([*one, _event(right, double_points=26, margin=48)]).weights == right.candidate
    )


def test_shrink_and_skip_without_improvement() -> None:
    events = _campaign(advance=False)
    complete = reconstruct(events)
    assert len(events) == 42
    assert complete.rounds == [BASELINE] * 3
    assert complete.weights == complete.recommendation == BASELINE
    assert complete.phase == 'complete' and complete.finalist is None
    assert events[14]['request']['step'] == 4
    assert events[28]['request']['step'] == 2
    assert all(event['request']['stage'] == 'b1' for event in events)
    assert [e['request']['coordinate'] for e in events[:14:2]] == list(ORDER)


def test_production_upper_budget_and_stage_transition() -> None:
    events = _campaign(advance=True)
    size = {
        stage: sum(
            event['result']['games'] for event in events if event['request']['stage'] == stage
        )
        for stage in LIMITS
    }
    assert size == LIMITS and sum(size.values()) == 1152
    assert all(
        event['request']['opponent'] == list(BASELINE)
        for event in events
        if event['request']['stage'] != 'b1'
    )
    outcome = reconstruct(events)
    assert outcome.finalist is not None and outcome.recommendation == outcome.finalist
    assert reconstruct(_campaign(advance=True, b4_wins=False)).recommendation == BASELINE


def test_fresh_stage_requires_fifty_five_percent() -> None:
    full = _campaign(advance=True)
    index = next(i for i, e in enumerate(full) if e['request']['stage'] == 'b2')
    events = full[:index]
    for _ in range(3):
        request = reconstruct(events).next
        assert request is not None and request.stage == 'b2'
        events.append(_event(request, double_points=26))
    result = reconstruct(events)
    assert result.next is None and result.phase == 'complete'
    assert result.finalist is None and 'b3' in result.rankings and result.rankings['b3'] == []


@pytest.mark.parametrize('after', [0, 1, 2, 13, 14, 41, 42, 43, 45, 47, 48])
def test_atomic_history_resume_at_coordinate_and_stage_boundaries(
    tmp_path: Path, after: int
) -> None:
    full = _campaign(advance=True)
    study = _study(tmp_path)
    study.save(full[:after])
    old = study.journal()
    assert old == full[:after]
    current = reconstruct(old)
    if after == len(full):
        assert current == reconstruct(full)
    else:
        assert current.next is not None and current.next.data() == full[after]['request']
        study.save([*old, *full[after:]])
        assert reconstruct(study.journal()) == reconstruct(full)


def test_tampered_history_stops(tmp_path: Path) -> None:
    study = _study(tmp_path)
    full = _campaign(advance=True)
    study.save(full[:1])
    state = json.loads(study.history_path.read_text(encoding='utf-8'))
    state['evaluations'][0]['result']['safe'] = False
    replace_json(study.history_path, state)
    with pytest.raises(ValueError, match='journal'):
        study.journal()


def test_cache_isolates_coefficients_opponent_depth_pool_source_and_seed(tmp_path: Path) -> None:
    study = _study(tmp_path)
    candidate = (100, 24, 5, -6, 25, -35, -12, 0)
    request = Request('b1', candidate, BASELINE)
    key, _, _ = study._tasks(request, 'b1')
    assert study._tasks(Request('b1', candidate, BASELINE, round=2), 'b1')[0] == key
    assert study._tasks(Request('b1', BASELINE, candidate), 'b1')[0] != key
    assert study._tasks(Request('b1', candidate, (*BASELINE[:-1], 1)), 'b1')[0] != key
    assert study._tasks(Request('b3', candidate, BASELINE), 'b1')[0] != key
    assert study._tasks(Request('b4', candidate, BASELINE), 'b1')[0] != key
    assert study._tasks(Request('b1', candidate, BASELINE), 'b2')[0] != key
    study.config['seeds']['match'] += 1
    assert study._tasks(request, 'b1')[0] != key
    study.config['seeds']['match'] -= 1
    replace_json(study.runner_path, {'test': 'different source'})
    assert study._tasks(request, 'b1')[0] != key


def test_incomplete_and_corrupt_pair_do_not_hit_cache(tmp_path: Path) -> None:
    study = _study(tmp_path)
    request = Request('b1', (*BASELINE[:-1], 1), BASELINE)
    key, tasks, _ = study._tasks(request, 'b1')
    with pytest.raises(ValueError, match='no completed evaluation'):
        study.evaluate(request, 'b1', execute=False)
    task = tasks['01-pair']
    folder = study.output / 'cache' / key[:24] / '01'
    attempt = folder / '01-pair' / 'ab'
    attempt.mkdir(parents=True)
    (attempt / 'stage.txt').write_text('changed', encoding='utf-8')
    replace_json(attempt / 'complete.json', {'stage.txt': '0' * 64})
    with pytest.raises(ValueError, match='evidence damaged'):
        study._pair(folder, task)


def test_registrations_and_report_without_late_stages(tmp_path: Path) -> None:
    cfg = registered(DEFAULT_CONFIG)
    assert cfg['caps'] == LIMITS
    study = _study(tmp_path)
    events = _campaign(advance=False)
    state = reconstruct(events)
    write_report(study.output, study.status(events, state), events, state)
    out = json.loads((study.output / 'summary.json').read_bytes())
    assert out['status'] == 'complete' and out['stages']['b4'] == []
    assert out['stage_skip_reasons']['b3'] == 'B2通過候補なし'
    assert 'B3通過候補なし' in (study.output / 'report.md').read_text(encoding='utf-8')
    handoff = json.loads((study.output / 'manual-c-handoff.json').read_bytes())
    assert handoff['provisional_weights'] == list(BASELINE)
    assert handoff['phase_features'] is None


@pytest.mark.parametrize('campaign', ['b', 'c'])
@pytest.mark.parametrize('checkpoint', ['after_pair', 'after_update'])
def test_runner_resume_applies_completed_evidence_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checkpoint: str,
    campaign: str,
) -> None:
    """対局だけを置き換えて、実際の中断・再開と再集計を通す。"""
    import sys
    from contextlib import nullcontext
    from tools import manual_b
    from tools.manual_b_backend import read

    assets = tmp_path / 'assets'
    source_config = (
        DEFAULT_CONFIG
        if campaign == 'b'
        else (DEFAULT_CONFIG.parents[1] / 'manual_c/20261211-01.json')
    )
    config = read(source_config)
    # 実験当時の登録は変更せず、この回帰用の実行ソースを登録する。
    config['source_files'] = manual_b._current_sources()
    local_config = tmp_path / 'registration-fixture.json'
    replace_json(local_config, config)
    study = Study(local_config, assets)
    cli = ['manual_b', '--config', str(local_config), '--assets', str(assets)]
    reference = _campaign(advance=True, design=study.design)
    indexed = {digest(event['request']): event['result'] for event in reference}
    launches: list[str] = []
    interrupted = False

    class Quiet:
        def __init__(self, *args: object) -> None:
            pass

        def hold(self):
            return nullcontext()

        def boundary(self, label: str) -> float:
            return 0.0

    def fake_evaluate(self: Study, req: Request, pool: str, *, execute: bool = True):
        nonlocal interrupted
        key, _, _ = self._tasks(req, pool)
        expected = indexed[digest(req.data())]
        folder = self.output / 'cache' / key[:24]
        path = folder / 'evaluation.json'
        if path.exists():
            return key, read(path)['result'], True, 0.1, 0.9
        assert execute
        folder.mkdir(parents=True)
        replace_json(path, {'result': expected, 'seconds': 1.0, 'key': key})
        launches.append(key)
        if len(launches) == 2 and checkpoint == 'after_pair' and not interrupted:
            interrupted = True
            raise manual_b.SafeStop('stop after pair receipt')
        return key, expected, False, 1.0, 0.0

    original_save = Study.save

    def fake_save(self: Study, events: list[Event]) -> None:
        nonlocal interrupted
        original_save(self, events)
        if len(events) == 2 and checkpoint == 'after_update' and not interrupted:
            interrupted = True
            raise manual_b.SafeStop('stop after committing the coordinate')

    monkeypatch.setattr(manual_b, 'Environment', Quiet)
    monkeypatch.setattr(Study, 'verify_assets', lambda self, *, protection: None)
    monkeypatch.setattr(Study, 'evaluate', fake_evaluate)
    monkeypatch.setattr(Study, 'save', fake_save)
    with pytest.raises(manual_b.SafeStop):
        study.run(resume=False)
    monkeypatch.setattr(sys, 'argv', [*cli, 'pause'])
    assert manual_b.main() == 0 and study.stop_path.exists()
    monkeypatch.setattr(sys, 'argv', [*cli, 'status'])
    assert manual_b.main() == 0
    monkeypatch.setattr(sys, 'argv', [*cli, 'run', '--resume'])
    assert manual_b.main() == 0 and not study.stop_path.exists()
    actual = study.journal()
    assert len(actual) == len(reference) == len(set(launches))
    assert len(launches) == len(reference)
    assert reconstruct(actual, design=study.design) == reconstruct(reference, design=study.design)
    assert not any(event['cache_hit'] for event in actual)
    assert read(study.output / 'summary.json')['status'] == 'complete'
    summary = (study.output / 'summary.json').read_bytes()
    monkeypatch.setattr(sys, 'argv', [*cli, 'analyze'])
    assert manual_b.main() == 0
    assert (study.output / 'summary.json').read_bytes() == summary
    assert len(launches) == len(reference)


def test_committed_cache_with_missing_pair_never_relaunches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools import manual_b

    study = _study(tmp_path)
    request = Request('b1', (*BASELINE[:-1], 1), BASELINE)
    key, _, _ = study._tasks(request, 'b1')
    cache = study.output / 'cache' / key[:24]
    cache.mkdir(parents=True)
    replace_json(cache / 'evaluation.json', {'key': key, 'result': {}, 'seconds': 1})
    replace_json(cache / 'workers.json', {'initial': 2})
    replace_json(cache / '01-workers.json', {'workers': 2})

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError('a committed cache record must never start new games')

    monkeypatch.setattr(manual_b.development_pairs, 'run_pairs', forbidden)
    with pytest.raises(ValueError, match='missing completed evidence'):
        study.evaluate(request, 'b1')


def test_status_recovers_wait_and_retry_costs_from_previous_sessions(tmp_path: Path) -> None:
    study = _study(tmp_path)
    timing = study.output / 'batch-time'
    timing.mkdir()
    replace_json(
        timing / 'interrupted.json',
        {
            'active_s': 10,
            'wait_and_check_s': 15,
            'retry': False,
            'retained_at_boundary': False,
        },
    )
    replace_json(
        timing / 'recovered.json',
        {
            'active_s': 4,
            'wait_and_check_s': 6,
            'retry': True,
            'retained_at_boundary': True,
        },
    )
    from_fresh_process = Study(DEFAULT_CONFIG, study.assets)
    status = from_fresh_process.status([], reconstruct([]))
    assert status['recorded_pair_runner_s'] == 14
    assert status['recorded_boundary_wait_and_check_s'] == 21
    assert status['recorded_startup_retry_s'] == 4
    assert status['interrupted_batches_with_timing'] == 1
