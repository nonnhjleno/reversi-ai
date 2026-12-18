"""TT-3ベンチマーク基盤の固定設定・候補生成・worker出力を検証する。"""

from __future__ import annotations

import json

from tools import tt_1, tt_2, tt_3


def test_candidates_follow_preregistered_fixed_conditions() -> None:
    """s0〜s4のフラグ・固定TT設定・Stage E IDが事前登録と一致する。"""
    conditions, off = tt_3._stage_candidates('screening', tt_3.DEFAULT_OUTPUT)
    assert [row['label'] for row in off] == ['s0']
    assert [row['label'] for row in conditions] == ['s0', 's1', 's2', 's3', 's4']
    flags = {
        label: (row['tt_value_reuse'], row['tt_move_ordering'], row['tt_iteration_reuse'])
        for label, row in zip(('s0', 's1', 's2', 's3', 's4'), conditions)
    }
    assert flags == {
        's0': (False, False, False),
        's1': (True, False, True),
        's2': (False, True, False),
        's3': (True, True, False),
        's4': (True, True, True),
    }
    assert conditions[0]['tt_capacity'] == 0
    assert all(
        row['tt_capacity'] == tt_3.CAPACITY
        and row['tt_key_mode'] == 'packed'
        and row['tt_replacement'] == 'always'
        and row['tt_ways'] == 1
        and row['tt_min_probe_depth'] == tt_3.PROBE_DEPTH
        and row['tt_min_store_depth'] == tt_3.STORE_DEPTH
        and row['tt_profile'] is False
        for row in conditions[1:]
    )
    profile, _ = tt_3._stage_candidates('profile', tt_3.DEFAULT_OUTPUT)
    assert [row['label'] for row in profile] == ['s0', 's1', 's2', 's3', 's4']
    assert all(row['tt_profile'] is True for row in profile)

    config = tt_1._read_json(tt_3.CONFIG)
    assert list(config['candidates']) == ['s0', 's1', 's2', 's3', 's4']
    assert list(config['stage_e_position_ids']) == list(tt_3.STAGE_E_IDS)
    assert list(config['stage_e_endgame_ids']) == list(tt_3.STAGE_E_ENDGAME_IDS)
    assert list(config['stage_e_critical_ids']) == list(tt_3.STAGE_E_CRITICAL_IDS)
    assert config['preregistration']['no_post_hoc_relaxation'].startswith('目標未達時に候補')


def test_final_and_stage_e_conditions_use_screened_candidate(tmp_path) -> None:
    """後段はscreening選択からtt3_bestを作り、edge用容量2候補を派生させる。"""
    selected = tt_3._s4()
    selected['label'] = 's4'
    tt_1._write_json(
        tmp_path / 'screening' / 'selection.json',
        {'selected': selected, 'selected_label': 's4'},
    )
    final, _ = tt_3._stage_candidates('final_fixed', tmp_path)
    assert [row['label'] for row in final] == ['s0', 's1', 'tt3_best']
    assert final[2]['tt_iteration_reuse'] is True
    assert final[2]['tt_capacity'] == tt_3.CAPACITY
    edge, _ = tt_3._stage_candidates('stage_e_edge_fixed', tmp_path)
    assert [row['label'] for row in edge] == ['s0', 'tt3_best', 'edge_hmo_cap2']
    assert edge[2]['tt_capacity'] == 2
    assert edge[2]['tt_move_ordering'] is True
    hmo, _ = tt_3._stage_candidates('stage_e_hmo_unavailable', tmp_path)
    assert [row['label'] for row in hmo] == ['s0', 'tt3_best']


def test_stage_e_and_correctness_positions_are_unused_and_unique() -> None:
    """Stage Eは主集合・検証集合・Criticalから独立し、correctnessは7局面。"""
    excluded = set(tt_2.MAIN_IDS) | set(tt_2.HOLDOUT_IDS) | set(tt_2.CRITICAL_IDS)
    assert len(tt_3.STAGE_E_IDS) == 12
    assert len(set(tt_3.STAGE_E_IDS)) == 12
    assert not set(tt_3.STAGE_E_IDS) & excluded
    assert set(tt_3.STAGE_E_ENDGAME_IDS) <= set(tt_3.STAGE_E_IDS)
    assert len(set(tt_3.EDGE_FIXED_IDS)) == 3
    assert not set(tt_3.EDGE_FIXED_IDS) & excluded
    assert set(tt_3.HMO_UNAVAILABLE_IDS) <= set(tt_3.STAGE_E_IDS)
    assert not set(tt_3.STAGE_E_CRITICAL_IDS) & (set(tt_2.MAIN_IDS) | set(tt_2.HOLDOUT_IDS))
    correctness = tt_3._correctness_positions()
    assert len(correctness) == 7
    assert len({str(row['id']) for row in correctness}) == 7


def test_worker_outputs_tt3_config_and_hash_move_diagnostics(tmp_path, capsys) -> None:
    """TT-3 workerは再利用フラグとHash Move診断をJSONへ含める。"""
    fixture = tt_1._endgame_fixtures()[0]
    candidate = tt_3._s4()
    request = tt_3._request(
        'test-stage',
        candidate,
        str(fixture['id']),
        list(fixture['board']),
        str(fixture['to_move']),
        'fixed6.5',
    )
    path = tmp_path / 'request.json'
    tt_1._write_json(path, request)
    assert tt_3._worker(path) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['tt_config']['tt_value_reuse'] is True
    assert payload['tt_config']['tt_move_ordering'] is True
    assert payload['tt_config']['tt_iteration_reuse'] is True
    assert set(payload['hash_move_diagnostics']) == {
        'lookups',
        'hits',
        'legal',
        'illegal',
        'first_explored',
        'first_cutoffs',
        'same_iteration_hits',
        'cross_iteration_hits',
        'duplicate_moves_avoided',
        'lookup_ns',
    }
    assert payload['result']['completed_depth'] == 6
    assert payload['hash_move_diagnostics']['illegal'] == 0


def test_aggregate_condition_computes_hash_move_rates() -> None:
    """Hash Move取得・合法・先頭探索・初手枝刈り・反復間率を分母付きで返す。"""
    worker: dict[str, object] = {
        'result': {
            'nodes': 10,
            'leaves': 4,
            'stop_reason': 'max_depth_completed',
            'completed_depth': 6,
        },
        'search_elapsed_ns': 1000,
        'peak_working_set_bytes': 100,
        'tt_diagnostics': {'capacity': 262144, 'peak_entries': 2, 'probes': 4},
        'ordering': {'ordering_ns': 20, 'first_cutoffs': 1},
        'hash_move_diagnostics': {
            'lookups': 8,
            'hits': 4,
            'legal': 4,
            'illegal': 0,
            'first_explored': 4,
            'first_cutoffs': 2,
            'same_iteration_hits': 3,
            'cross_iteration_hits': 1,
            'duplicate_moves_avoided': 4,
            'lookup_ns': 30,
        },
    }
    row = {
        'request': {'condition': 's4', 'tt_capacity': 262144},
        'process_wall_ns': 2000,
        'worker': worker,
    }
    aggregate = tt_3._aggregate_condition([row])
    hm = aggregate['hash_move']
    assert hm['lookups'] == 8 and hm['illegal'] == 0
    rates = hm['rates']
    assert rates['acquisition_rate'] == 0.5
    assert rates['legal_rate'] == 1.0
    assert rates['first_explored_rate'] == 1.0
    assert rates['first_cutoff_rate'] == 0.5
    assert rates['cross_iteration_hit_rate'] == 0.25
    assert aggregate['ordering']['ordering_ns'] == 20
    assert aggregate['tt_management_ns'] == 0


def test_source_manifest_includes_tt3_and_config() -> None:
    """原証拠用マニフェストはTT-3本体と設定の実bytesハッシュを含む。"""
    manifest = tt_3._source_manifest()
    assert manifest['tools/tt_3.py'] == tt_1._file_sha(tt_3.ROOT / 'tools/tt_3.py')
    assert manifest['configs/tt_3/20261219-01.json'] == tt_1._file_sha(tt_3.CONFIG)
    assert manifest['tools/tt_2.py'] == tt_1._file_sha(tt_3.ROOT / 'tools/tt_2.py')
