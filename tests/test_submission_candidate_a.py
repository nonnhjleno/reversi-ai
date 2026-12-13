"""Candidate-Aの固定日程、候補進行、原証拠の取り扱いを検証する。"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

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
