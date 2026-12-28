"""Eval-3 Stage D2 の候補選択・証拠再利用・拡張判定の契約検証。"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

import pytest

from tools import development_pairs
from tools import eval_3_common as common
from tools import eval_3_stage_d as stage_d
from tools import eval_3_stage_d2 as d2


def _contract_payload() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """拡張判定の合格最小構成を返す。"""
    challenger = {
        'candidate_id': 'cand',
        'tt_mode': 'off',
        'selection_reason': 'fixture',
    }
    stage_d_data: dict[str, Any] = {
        'candidate_e_preparation': {
            'preparation_candidate': 'cand',
            'fallback_to_unchanged_l4': False,
            'verdicts': [{'candidate_id': 'cand', 'passes': True}],
        }
    }
    searches: dict[str, Any] = {
        'cand': {
            'timed_6_5s': {'positions': 144, 'regret': 0.2},
            'timed_9_0s': {'positions': 144, 'regret': 0.3},
        },
        'eval1b_l4': {
            'timed_6_5s': {'positions': 144, 'regret': 0.2},
            'timed_9_0s': {'positions': 144, 'regret': 0.3},
        },
    }
    zero_safety = {
        'illegal_moves': 0,
        'abnormal_exits': 0,
        'nonzero_exits': 0,
        'timeouts_over_target_a': 0,
        'timeouts_over_target_b': 0,
        'timeouts_over_external_a': 0,
        'timeouts_over_external_b': 0,
    }
    extended: dict[str, Any] = {
        'cand__65': {
            'completed_pairs': 20,
            'games': 40,
            'point_rate': 0.50,
            'safety': dict(zero_safety),
        },
        'cand__90': {
            'completed_pairs': 20,
            'games': 40,
            'point_rate': 0.525,
            'safety': dict(zero_safety),
        },
    }
    return challenger, stage_d_data, searches, extended


def test_extension_rule_requires_stage_d_and_all_extended_conditions() -> None:
    challenger, stage_d_data, searches, extended = _contract_payload()
    verdict = d2._extension_rule(challenger, stage_d_data, searches, extended)
    assert verdict['passes_extension'] is True
    assert verdict['final_preparation_candidate'] == 'cand'
    assert verdict['fallback_to_unchanged_l4'] is False

    bad_cases: list[tuple[str, Any]] = []
    direct_low = deepcopy(extended)
    direct_low['cand__90']['point_rate'] = 0.475
    bad_cases.append(('direct_rate', direct_low))

    direct_short = deepcopy(extended)
    direct_short['cand__65']['completed_pairs'] = 19
    bad_cases.append(('direct_pairs', direct_short))

    regret_worse = deepcopy(searches)
    regret_worse['cand']['timed_9_0s']['regret'] = 0.31
    bad_cases.append(('regret', regret_worse))

    search_short = deepcopy(searches)
    search_short['eval1b_l4']['timed_6_5s']['positions'] = 48
    bad_cases.append(('search_positions', search_short))

    search_timeout = deepcopy(searches)
    search_timeout['cand']['timed_6_5s']['timeouts_over_target'] = 1
    bad_cases.append(('search_timeout', search_timeout))

    match_timeout = deepcopy(extended)
    match_timeout['cand__65']['safety']['timeouts_over_external_a'] = 1
    bad_cases.append(('match_timeout', match_timeout))

    main_failed = deepcopy(stage_d_data)
    main_failed['candidate_e_preparation']['verdicts'][0]['passes'] = False
    bad_cases.append(('stage_d', main_failed))

    for name, changed in bad_cases:
        if name in ('direct_rate', 'direct_pairs', 'match_timeout'):
            value = d2._extension_rule(challenger, stage_d_data, searches, changed)
        elif name == 'stage_d':
            value = d2._extension_rule(challenger, changed, searches, extended)
        else:
            value = d2._extension_rule(challenger, stage_d_data, changed, extended)
        assert value['passes_extension'] is False, name
        assert value['final_preparation_candidate'] == 'eval1b_l4', name
        assert value['fallback_to_unchanged_l4'] is True, name


def _challenger_data(
    matches: dict[str, Any], searches: dict[str, Any], passing: set[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    challengers = ['beta', 'alpha']
    plan = {
        'baseline': {'candidate_id': 'eval1b_l4', 'tt_mode': 'off'},
        'challengers': [{'candidate_id': cid, 'tt_mode': 'off'} for cid in challengers],
    }
    preparation = {
        'preparation_candidate': 'beta' if 'beta' in passing else 'eval1b_l4',
        'fallback_to_unchanged_l4': not bool(passing),
        'verdicts': [{'candidate_id': cid, 'passes': cid in passing} for cid in challengers],
    }
    data = {
        'matches': matches,
        'search': searches,
        'candidate_e_preparation': preparation,
    }
    return data, plan


def test_select_top_challenger_uses_direct_rate_then_regret_then_id() -> None:
    base_searches = {
        cid: {
            'timed_6_5s': {'regret': 0.2},
            'timed_9_0s': {'regret': 0.2},
        }
        for cid in ('alpha', 'beta')
    }
    matches = {
        'alpha__65': {'point_rate': 0.625},
        'alpha__90': {'point_rate': 0.625},
        'beta__65': {'point_rate': 0.50},
        'beta__90': {'point_rate': 0.50},
    }
    data, plan = _challenger_data(matches, base_searches, {'alpha', 'beta'})
    selected, reason = d2._select_top_challenger(data, plan)
    assert selected['candidate_id'] == 'alpha'
    assert reason == 'stage_d_passing_challenger_best_direct_rate'

    equal_rate = deepcopy(matches)
    equal_rate['beta__65']['point_rate'] = 0.625
    equal_rate['beta__90']['point_rate'] = 0.625
    lower_regret = deepcopy(base_searches)
    lower_regret['beta']['timed_9_0s']['regret'] = 0.1
    data, plan = _challenger_data(equal_rate, lower_regret, {'alpha', 'beta'})
    selected, _reason = d2._select_top_challenger(data, plan)
    assert selected['candidate_id'] == 'beta'

    data, plan = _challenger_data(equal_rate, base_searches, {'alpha', 'beta'})
    selected, _reason = d2._select_top_challenger(data, plan)
    assert selected['candidate_id'] == 'alpha'

    data, plan = _challenger_data(matches, base_searches, set())
    selected, reason = d2._select_top_challenger(data, plan)
    assert selected['candidate_id'] == 'alpha'
    assert reason == 'stage_d_best_failed_challenger_exploratory'


def test_load_search_checkpoint_rejects_condition_mismatch(tmp_path: Path) -> None:
    path = tmp_path / 'checkpoint.json'
    payload = {
        'stage_id': d2._STAGE_ID,
        'candidate_id': 'cand',
        'tt_mode': 'tt_s4',
        'suite': 'timed_6_5s',
        'positions': 144,
        'result': {'positions': 144, 'regret': 0.1},
    }
    path.write_text(json.dumps(payload), encoding='utf-8')
    loaded = d2._load_search_checkpoint(path, 'cand', 'tt_s4', 'timed_6_5s')
    assert loaded['positions'] == 144

    payload['candidate_id'] = 'other'
    path.write_text(json.dumps(payload), encoding='utf-8')
    with pytest.raises(ValueError, match='stage_d2_checkpoint_invalid'):
        d2._load_search_checkpoint(path, 'cand', 'tt_s4', 'timed_6_5s')


def test_verify_root_inventory_roundtrip_excludes_runtime_files(
    tmp_path: Path,
) -> None:
    (tmp_path / 'sub').mkdir()
    (tmp_path / 'sub' / 'evidence.json').write_text('{}', encoding='utf-8')
    for name in ('state.json', 'events.jsonl', 'pending.json', 'worker.log'):
        (tmp_path / name).write_text('runtime', encoding='utf-8')
    (tmp_path / 'run.lock').write_text('lock', encoding='utf-8')
    common.write_inventory(tmp_path)
    assert d2._verify_root_inventory(tmp_path) is True

    (tmp_path / 'sub' / 'evidence.json').write_text('{"changed": true}', encoding='utf-8')
    assert d2._verify_root_inventory(tmp_path) is False


def _write_stage_d_condition(
    stage_d_root: Path,
    entries: list[dict[str, Any]],
    selection_hash: str,
    cid: str,
    time_name: str,
    time_cfg: dict[str, Any],
) -> Path:
    """再利用検証用の最小 Stage D 証拠（4ペア）を作る。"""
    tag = str(time_cfg['tag'])
    cond_name = f'{cid}__{tag}'
    cond_dir = stage_d_root / 'matches' / cond_name
    cond_dir.mkdir(parents=True)
    keys = [f'{idx:02d}-p{idx:02d}' for idx in range(4)]
    inputs: dict[str, object] = {
        'stage_id': d2._STAGE_D_ID,
        'condition': cond_name,
        'selection_hash': selection_hash,
        'openings_sha256': common.OPENINGS_SHA256,
        'candidate_a': cid,
        'time_a': time_name,
        'tt_a': 'off',
        'candidate_b': 'eval1b_l4',
        'time_b': time_name,
        'tt_b': 'off',
    }
    schedule = development_pairs.schedule_record(1, keys, inputs, d2._POWER_POLICY)
    (cond_dir / 'schedule.json').write_text(json.dumps(schedule), encoding='utf-8')
    for idx, key in enumerate(keys):
        attempt = cond_dir / key / f'{idx:012x}'
        attempt.mkdir(parents=True)
        games = []
        for leg in (0, 1):
            base_seed = d2._OPENING_SEED * 100 + idx * 4 + leg * 2
            games.append(
                {
                    'index': leg,
                    'leg': leg,
                    'pair_id': key,
                    'case_id': entries[idx]['case_id'],
                    'seeds': {'A': base_seed, 'B': base_seed + 1},
                    'game_status': 'complete',
                    'protocol_status': 'verified',
                }
            )
        record = {
            'pair_index': idx,
            'pair_id': key,
            'condition': cond_name,
            'case_id': entries[idx]['case_id'],
            'games': games,
        }
        (attempt / 'pair.json').write_text(json.dumps(record), encoding='utf-8')
        (attempt / 'complete.json').write_text(
            json.dumps(development_pairs._inventory(attempt)), encoding='utf-8'
        )
    return cond_dir


def test_stage_d_condition_reuse_requires_schedule_and_pair_metadata(
    tmp_path: Path,
) -> None:
    entries = [{'case_id': f'case-{idx:02d}'} for idx in range(20)]
    selection_hash = 'sel-fixture'
    time_name = '6.5s'
    time_cfg = d2._TIME_CONDITIONS[time_name]
    cid = 'cand'
    cond_dir = _write_stage_d_condition(tmp_path, entries, selection_hash, cid, time_name, time_cfg)
    data = {'openings_selection_hash': selection_hash}
    reuse, reason, records = d2._stage_d_condition_reuse(
        tmp_path, data, entries, selection_hash, cid, 'off', time_name, time_cfg
    )
    assert reuse is True
    assert reason == 'verified_stage_d_4_pairs'
    assert len(records) == 4

    # 選択ハッシュ不一致は再利用しない。
    reuse, reason, records = d2._stage_d_condition_reuse(
        tmp_path,
        {'openings_selection_hash': 'other'},
        entries,
        selection_hash,
        cid,
        'off',
        time_name,
        time_cfg,
    )
    assert reuse is False
    assert 'openings_selection_hash_mismatch' in reason
    assert records == []

    # pair.json の改変は complete.json の inventory 照合で検出する。
    pair_path = next(cond_dir.glob('**/pair.json'))
    pair_data = json.loads(pair_path.read_bytes())
    pair_data['games'][0]['seeds']['A'] += 1
    pair_path.write_text(json.dumps(pair_data), encoding='utf-8')
    reuse, reason, _records = d2._stage_d_condition_reuse(
        tmp_path, data, entries, selection_hash, cid, 'off', time_name, time_cfg
    )
    assert reuse is False
    assert 'stage_d_pair_validation_failed' in reason

    # schedule の条件不一致も再利用を拒否する。
    schedule_path = cond_dir / 'schedule.json'
    schedule = json.loads(schedule_path.read_bytes())
    schedule['inputs']['tt_a'] = 'tt_s4'
    schedule_path.write_text(json.dumps(schedule), encoding='utf-8')
    reuse, reason, _records = d2._stage_d_condition_reuse(
        tmp_path, data, entries, selection_hash, cid, 'off', time_name, time_cfg
    )
    assert reuse is False
    assert reason == 'stage_d_schedule_mismatch'


def test_time_conditions_and_extended_constants_are_fixed() -> None:
    assert d2._EXTENDED_POSITIONS == 144
    assert d2._EXTENDED_PAIR_COUNT == 20
    assert d2._OPENING_SEED == 20261224
    assert d2._TIME_CONDITIONS['6.5s']['tag'] == '65'
    assert d2._TIME_CONDITIONS['9.0s']['tag'] == '90'
    assert stage_d._timed_suite_name('65') == 'timed_6_5s'
