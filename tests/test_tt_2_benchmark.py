"""TT-2ベンチマーク基盤の固定設定と軽量な経路を検証する。"""

from __future__ import annotations

import json

from tools import tt_1, tt_2


def test_stage_candidates_follow_preregistered_plan() -> None:
    """容量・構造・置換・深度の各候補が事前登録の集合と一致する。"""
    base = tt_2.DEFAULT_OUTPUT
    capacity, off = tt_2._stage_candidates('capacity', base)
    assert [row['label'] for row in off] == ['tt_off']
    assert [row['label'] for row in capacity] == [
        'tt_off',
        *[f'cap_{value}' for value in tt_2.CAPACITIES],
    ]
    assert [row['tt_capacity'] for row in capacity[1:]] == list(tt_2.CAPACITIES)
    assert all(row['tt_key_mode'] == 'object' for row in capacity[1:])

    profile, _ = tt_2._stage_candidates('profile', base)
    assert [row['label'] for row in profile] == [
        'tt_off',
        'tt1_object_profile',
        'tt1_packed_profile',
    ]
    assert profile[1]['tt_profile'] is True and profile[2]['tt_profile'] is True


def test_holdout_positions_are_distinct_and_stratified() -> None:
    """最終検証用24局面は主集合と重ならず、空き数層ごとに4件ずつである。"""
    main = tt_2._main_positions()
    holdout = tt_2._holdout_positions()
    assert tuple(str(row['id']) for row in main) == tt_2.MAIN_IDS
    assert tuple(str(row['id']) for row in holdout) == tt_2.HOLDOUT_IDS
    assert not set(tt_2.MAIN_IDS) & set(tt_2.HOLDOUT_IDS)
    counts: dict[int, int] = {}
    for row in holdout:
        empties = int(row['empties'])
        counts[empties] = counts.get(empties, 0) + 1
    assert counts == {2: 4, 6: 4, 20: 4, 28: 4, 36: 4, 44: 4}


def test_worker_outputs_tt2_options(tmp_path, capsys) -> None:
    """workerはTT-2オプションを固定深度探索へ渡し、1行のJSONを返す。"""
    fixture = tt_1._endgame_fixtures()[0]
    candidate = tt_2._candidate(
        'test_packed',
        capacity=64,
        key_mode='packed',
        replacement='depth_newest',
        ways=2,
        min_probe_depth=2,
        min_store_depth=2,
    )
    request = tt_2._request(
        'test',
        candidate,
        str(fixture['id']),
        list(fixture['board']),
        str(fixture['to_move']),
        'endgame',
    )
    path = tmp_path / 'request.json'
    path.write_text(json.dumps(request), encoding='utf-8')
    assert tt_2._worker(path) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload['result']['stop_reason'] == 'terminal_depth_completed'
    assert payload['tt_config']['tt_key_mode'] == 'packed'
    assert payload['tt_config']['tt_ways'] == 2
    assert payload['tt_diagnostics']['capacity'] == 64


def test_request_carries_independent_condition_label() -> None:
    """requestは候補の全TT設定と条件名を保持する。"""
    candidate = tt_2._candidate(
        'rep_depth_2way',
        capacity=4096,
        key_mode='packed',
        replacement='depth',
        ways=2,
        min_probe_depth=3,
        min_store_depth=4,
    )
    request = tt_2._request(
        'replacement',
        candidate,
        'SQ-001',
        ['BBBBBBBB'] * 8,
        'B',
        'fixed6.5',
    )
    assert request['condition'] == 'rep_depth_2way'
    assert request['run_id'] == 'SQ-001-rep_depth_2way'
    assert request['tt_ways'] == 2
    assert request['tt_min_probe_depth'] == 3
    assert request['tt_min_store_depth'] == 4
