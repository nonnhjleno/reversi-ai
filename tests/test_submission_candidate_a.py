"""Candidate-Aの固定日程、候補進行、原証拠の取り扱いを検証する。"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

import pytest

from tools import submission_candidate_a as candidate
from tools.manual_b_backend import read
from tools.submission_candidate_a_report import _conditions, select_candidate


def test_registered_schedule_uses_twelve_development_openings_and_one_separate_smoke():
    spec = read(candidate.CONFIG)
    planned = candidate._schedule('production', spec['pools']['production'])
    smoke = candidate._schedule('smoke', spec['pools']['smoke'])
    assert len(planned) == 36
    assert list(Counter(j['comparison'] for j in planned.values()).values()) == [12] * 3
    assert list(Counter(j['case_id'] for j in planned.values()).values()) == [3] * 12
    assert not {j['orbit_id'] for j in planned.values()} & {j['orbit_id'] for j in smoke.values()}
    assert [j['comparison'] for j in list(planned.values())[:6]] == [
        'S1',
        'S2',
        'S3',
        'S2',
        'S3',
        'S1',
    ]
    assert len(smoke) * 2 == 6
    assert spec['schedule']['production_games'] == len(planned) * 2


def test_a2_configuration_can_register_only_the_mt_f_pair(tmp_path: Path):
    spec = read(candidate.CONFIG)
    spec['experiment'] = '20261213-01'
    spec['matchups'] = ['S1']
    spec['max_environment_retries_per_pair'] = 1
    config = tmp_path / 'candidate-a2.json'
    config.write_text(json.dumps(spec), encoding='utf-8')

    study = candidate.Study(config, tmp_path, 'production')

    assert len(study.jobs) == 12
    assert {job['comparison'] for job in study.jobs.values()} == {'S1'}
    assert {job['a'] for job in study.jobs.values()} == {'MT'}
    assert {job['b'] for job in study.jobs.values()} == {'F'}
    assert study.max_environment_retries == 1


def test_a2_registration_uses_new_openings_and_one_mt_f_series():
    config_path = candidate.ROOT / 'benchmark_sets/submission_candidate_a2/20261213-01.json'
    spec = read(config_path)
    study = candidate.Study(config_path, candidate.ROOT / 'evaluation_results', 'production')
    a1 = read(candidate.CONFIG)
    a1_orbits = {
        entry['orbit_id']
        for group in ('production', 'smoke')
        for population in a1['pools'][group]
        for entry in population['entries']
    }
    a2_orbits = {
        entry['orbit_id']
        for population in spec['pools']['production']
        for entry in population['entries']
    }

    assert len(study.jobs) == 12
    assert len(a2_orbits) == 12
    assert not a1_orbits & a2_orbits
    assert spec['matchups'] == ['S1']
    assert spec['max_environment_retries_per_pair'] == 1
    assert spec['seeds']['match'] != a1['seeds']['match']
    assert spec['seeds']['bootstrap'] != a1['seeds']['bootstrap']


def test_new_pair_has_no_attempts_until_first_collection(tmp_path: Path):
    pair = tmp_path / 'g' / '01-s1'
    assert candidate._existing_attempts(pair) == []
    pair.mkdir(parents=True)
    attempt = pair / 'attempt-1'
    attempt.mkdir()
    (pair / 'ignored-file.txt').write_text('x', encoding='utf-8')

    assert candidate._existing_attempts(pair) == [attempt]


def test_confirmed_standby_retry_requires_a_new_event_inside_pair_window():
    started = datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
    ended = started + timedelta(minutes=1)
    before = [{'id': 507, 'record': 10, 'utc': (started - timedelta(minutes=2)).isoformat()}]
    after = [
        *before,
        {'id': 506, 'record': 11, 'utc': (started + timedelta(seconds=20)).isoformat()},
        {'id': 507, 'record': 12, 'utc': (ended + timedelta(seconds=1)).isoformat()},
    ]

    assert candidate._standby_during(before, after, started, ended) == [after[1]]
    assert candidate._standby_during(before, None, started, ended) == []


def test_completed_cpu_blocker_is_retryable_only_without_ai_failure():
    row = {
        'faults': [],
        'over7': 0,
        'environment': {'blockers': ['cpu_unstable'], 'cpu_ratio': 1.21},
    }
    assert candidate._confirmed_environment_retry_reason(row) == (
        'cpu_ratio_exceeded_registered_limit'
    )
    assert (
        candidate._confirmed_environment_retry_reason({**row, 'faults': ['genmove_timeout']})
        is None
    )
    assert candidate._confirmed_environment_retry_reason({**row, 'over7': 1}) is None


def test_power_change_retry_requires_known_distinct_pair_states():
    ac = {'source': 'ac', 'power_saver': False}
    battery = {'source': 'battery', 'power_saver': False}
    row = {
        'faults': [],
        'over7': 0,
        'environment': {
            'blockers': ['mixed_or_unknown_power'],
            'before': {'power': ac},
            'observations': [],
            'after': {'power': battery},
        },
    }
    assert candidate._confirmed_environment_retry_reason(row) == ('power_state_changed_during_pair')
    row['environment']['after']['power'] = {'source': 'unknown', 'power_saver': False}
    assert candidate._confirmed_environment_retry_reason(row) is None


def test_pair_resolution_keeps_invalid_attempts_unselected_until_final(tmp_path: Path):
    study = object.__new__(candidate.Study)
    study.pairs = tmp_path
    study.max_environment_retries = 1
    pair = tmp_path / '01-s1'
    attempt = pair / 'attempt-a'
    attempt.mkdir(parents=True)
    (attempt / 'complete.json').write_text('{}', encoding='utf-8')
    candidate._write_pair_resolution(
        pair,
        pair_key='01-s1',
        status='retry_pending',
        retry_limit=1,
        retry_count=1,
        attempts=[{'attempt': 'attempt-a', 'status': 'environment_ineligible_retrying'}],
        selected_attempt=None,
        reason='cpu_ratio_exceeded_registered_limit',
    )

    assert study._sealed({'key': '01-s1'}, verify=False) is None
    state = candidate.read(pair / 'pair_resolution.json')
    state['status'] = 'eligible_final'
    state['attempts'][0]['status'] = 'eligible'
    state['selected_attempt'] = 'attempt-a'
    candidate.replace_json(pair / 'pair_resolution.json', state)
    assert study._sealed({'key': '01-s1'}, verify=False) == {'attempt': 'attempt-a'}


def test_pair_resolution_rejects_selection_of_environment_ineligible_attempt(tmp_path: Path):
    study = object.__new__(candidate.Study)
    study.pairs = tmp_path
    study.max_environment_retries = 1
    pair = tmp_path / '01-s1'
    attempt = pair / 'attempt-a'
    attempt.mkdir(parents=True)
    (attempt / 'complete.json').write_text('{}', encoding='utf-8')
    candidate._write_pair_resolution(
        pair,
        pair_key='01-s1',
        status='eligible_final',
        retry_limit=1,
        retry_count=0,
        attempts=[{'attempt': 'attempt-a', 'status': 'environment_ineligible'}],
        selected_attempt='attempt-a',
        reason='cpu_ratio_exceeded_registered_limit',
    )

    with pytest.raises(ValueError, match='invalid selected attempt'):
        study._sealed({'key': '01-s1'}, verify=False)


def test_selected_attempt_is_rechecked_against_sealed_environment_facts(tmp_path: Path):
    study = object.__new__(candidate.Study)
    study.pairs = tmp_path
    study.max_environment_retries = 1
    pair = tmp_path / '01-s1'
    attempt = pair / 'attempt-a'
    attempt.mkdir(parents=True)
    row = {'environment': {'blockers': ['cpu_unstable']}}
    (attempt / 'result.json').write_text(json.dumps(row), encoding='utf-8')
    candidate.replace_json(
        attempt / 'complete.json', candidate.development_pairs._inventory(attempt)
    )
    candidate._write_pair_resolution(
        pair,
        pair_key='01-s1',
        status='eligible_final',
        retry_limit=1,
        retry_count=0,
        attempts=[{'attempt': 'attempt-a', 'status': 'eligible'}],
        selected_attempt='attempt-a',
        reason=None,
    )
    study._read_pair = lambda _attempt, _job: row

    with pytest.raises(ValueError, match='environment-ineligible attempt was selected'):
        study._sealed({'key': '01-s1'}, verify=True)


def test_start_retries_a_completed_environment_invalid_pair_once(tmp_path: Path, monkeypatch):
    class Guard:
        def __init__(self, root, *_args, **_kwargs):
            self.root = root
            (root / 'environment').mkdir(parents=True, exist_ok=True)

        def hold(self):
            from contextlib import nullcontext

            return nullcontext()

        def boundary(self, *_args, **_kwargs):
            return 0.0

    monkeypatch.setattr(candidate.environment, 'Environment', Guard)
    study = object.__new__(candidate.Study)
    study.registration = tmp_path / 'registration.json'
    study.output = tmp_path / 'campaign'
    study.pairs = study.output / 'p'
    study.stop = study.output / 'stop-request.json'
    study.mode = 'production'
    study.max_environment_retries = 1
    study.jobs = {'01-s1': {'key': '01-s1'}}
    study._prepare = lambda: None

    pair = study.pairs / '01-s1'
    original = pair / 'attempt-original'
    original.mkdir(parents=True)
    invalid_row = {
        'attempt': original.name,
        'faults': [],
        'over7': 0,
        'environment': {'blockers': ['cpu_unstable'], 'cpu_ratio': 1.3},
    }
    (original / 'result.json').write_text(json.dumps(invalid_row), encoding='utf-8')
    candidate.replace_json(
        original / 'complete.json', candidate.development_pairs._inventory(original)
    )
    attempts = []

    def read_pair(attempt: Path, _job):
        return json.loads((attempt / 'result.json').read_text(encoding='utf-8'))

    def collect(attempt: Path, _job):
        row = {
            'attempt': attempt.name,
            'faults': [],
            'over7': 0,
            'environment': {'blockers': [], 'cpu_ratio': 1.05},
        }
        (attempt / 'result.json').write_text(json.dumps(row), encoding='utf-8')
        attempts.append(attempt.name)
        return row

    study._read_pair = read_pair
    study._collect = collect
    study._sealed = lambda _job, verify: invalid_row

    study._start(resume=False)

    assert len(attempts) == 1
    resolution = candidate.read(pair / 'pair_resolution.json')
    assert resolution['status'] == 'eligible_final'
    assert resolution['retry_count'] == 1
    assert [item['attempt'] for item in resolution['attempts']] == ['attempt-original', attempts[0]]
    assert resolution['selected_attempt'] == attempts[0]
    assert (original / 'complete.json').is_file()


def test_only_genmove_timeout_with_confirmed_standby_can_be_retried():
    standby = [{'id': 506, 'record': 11, 'utc': '2026-12-13T00:00:20+00:00'}]
    timeout = {
        'games': [
            {'leg': 0, 'error': {'kind': 'timeout', 'command': 'genmove B'}},
            {'leg': 1, 'error': None},
        ]
    }
    ai_error = {'games': [{'leg': 0, 'error': {'kind': 'illegal_move', 'command': 'genmove B'}}]}

    assert candidate._standby_timeout_evidence(timeout, standby) == [
        {'leg': 0, 'error': timeout['games'][0]['error']}
    ]
    assert candidate._standby_timeout_evidence(timeout, []) == []
    assert candidate._standby_timeout_evidence(ai_error, standby) == []


def test_advance_threshold_and_invalid_pair_do_not_advance():
    series = {
        'S1': {'point_rate': 26 / 48, 'mean_margin': 1, 'advance_eligible': True},
        'S2': {'point_rate': 27 / 48, 'mean_margin': 1, 'advance_eligible': True},
        'S3': {'point_rate': 0.5, 'mean_margin': 0, 'advance_eligible': True},
    }
    assert select_candidate(series, False)['status'] == 'pending'
    assert select_candidate(series, True)['first'] == 'R6'
    series['S2']['advance_eligible'] = False
    assert select_candidate(series, True)['first'] == 'F'
    series['S1'].update(point_rate=27 / 48, mean_margin=0)
    assert select_candidate(series, True)['first'] == 'F'


def test_two_advancers_rank_vs_f_then_direct_then_both_margins():
    series = {
        'S1': {'point_rate': 0.75, 'mean_margin': 1, 'advance_eligible': True},
        'S2': {'point_rate': 0.625, 'mean_margin': 2, 'advance_eligible': True},
        'S3': {'point_rate': 0.375, 'mean_margin': -8, 'advance_eligible': True},
    }
    result = select_candidate(series, True)
    assert result['advancers'] == ['MT', 'R6']
    assert result['first'] == 'MT'
    assert result['head_to_head_conflict']
    series['S1']['point_rate'] = 0.625
    assert select_candidate(series, True)['first'] == 'R6'
    series['S3']['point_rate'] = 0.5
    assert select_candidate(series, True)['first'] == 'R6'
    series['S1']['mean_margin'] = 2
    assert select_candidate(series, True)['first'] == 'R6'
    series['S3']['mean_margin'] = 0
    assert select_candidate(series, True)['status'] == 'tie_for_review'
    series['S3']['advance_eligible'] = False
    assert select_candidate(series, True)['status'] == 'review_direct_comparison'


def test_conditions_preserve_invalid_for_primary_counts_but_mask_performance():
    ac = {'environment': {'stratum': 'ac:saver_off', 'blockers': []}}
    battery = {'environment': {'stratum': 'battery:saver_on', 'blockers': []}}
    mixed = {'environment': {'stratum': None, 'blockers': ['mixed_or_unknown_power']}}
    strata, blockers = _conditions([ac, battery, mixed])
    assert strata == {'ac:saver_off': [ac], 'battery:saver_on': [battery]}
    assert blockers == {'mixed_or_unknown_power': 1}


def test_status_existing_marker_and_no_attempt_creation(tmp_path: Path):
    study = candidate.Study(candidate.CONFIG, tmp_path, 'smoke')
    assert study.status()['next_pair'] == '01-s1'
    assert not study.output.exists()
    sealed = study.pairs / '01-s1' / 'test'
    sealed.mkdir(parents=True)
    (sealed / 'complete.json').write_text('{}', encoding='utf-8')
    status = study.status()
    assert status['complete_markers'] == ['01-s1']
    assert status['next_pair'] == '02-s2'
