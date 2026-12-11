"""Candidate-Aの固定日程、候補進行、原証拠の取り扱いを検証する。"""

from __future__ import annotations

from collections import Counter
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
