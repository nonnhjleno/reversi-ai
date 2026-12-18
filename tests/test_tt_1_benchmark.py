"""TT-1ベンチマーク基盤の固定設定と軽量な実行経路を検証する。"""

from __future__ import annotations

import json

from harness import referee
from tools import tt_1


def test_main_positions_are_fixed_development_24() -> None:
    """開発用主集合は空き数層ごとに4局面ずつ、固定ID順の24件である。"""
    positions = tt_1._main_positions()
    assert tuple(str(row['id']) for row in positions) == tt_1.DEV_MAIN_IDS
    assert len(positions) == 24
    counts: dict[int, int] = {}
    for row in positions:
        counts[int(row['empties'])] = counts.get(int(row['empties']), 0) + 1
    assert counts == {2: 4, 6: 4, 20: 4, 28: 4, 36: 4, 44: 4}


def test_policy_budgets_match_registered_conditions() -> None:
    """固定深度・6.5秒・9秒の停止余裕と深さ設定が登録値と一致する。"""
    fixed = tt_1._policy_for('fixed6.5')
    assert (fixed.target_ns, fixed.stop_margin_ns, fixed.max_depth, fixed.research_depth) == (
        7_000_000_000,
        500_000_000,
        6,
        6,
    )
    timed = tt_1._policy_for('time6.5')
    assert (timed.target_ns, timed.stop_margin_ns, timed.research_depth) == (
        7_000_000_000,
        500_000_000,
        'time',
    )
    long = tt_1._policy_for('time9.0')
    assert (long.target_ns, long.stop_margin_ns, long.research_depth) == (
        9_500_000_000,
        510_000_000,
        'time',
    )
    endgame = tt_1._policy_for('endgame')
    assert endgame.target_ns - endgame.stop_margin_ns == 9_800_000_000


def test_terminal_value_contract() -> None:
    """終局石差からW0終局評価値への変換が勝敗・引き分けで一致する。"""
    assert tt_1._terminal_value(5) == 1005.0
    assert tt_1._terminal_value(-4) == -1004.0
    assert tt_1._terminal_value(0) == 0.0


def test_endgame_fixtures_cover_two_to_twelve_and_pass() -> None:
    """Stage C局面は2・6・8・10・12空きを含み、パス局面は子で相手が打てない。"""
    fixtures = tt_1._endgame_fixtures()
    assert {int(item['empties']) for item in fixtures} == {2, 6, 8, 10, 12}
    assert len(fixtures) >= 6
    assert fixtures[0]['id'] == 'E2-pass'
    rows = tuple(tt_1.PASS_ROWS)
    assert tuple(referee.legal_moves(rows, 'W'))
    after = referee.apply_move(rows, 'W', (7, 7))
    assert not tuple(referee.legal_moves(after, 'B'))
    assert tuple(referee.legal_moves(after, 'W'))


def test_worker_outputs_one_json_for_pass_position(tmp_path, capsys) -> None:
    """workerはパス局面でも1行のJSONだけを返し、原値と診断を保持する。"""
    fixture = tt_1._endgame_fixtures()[0]
    request = tt_1._request(
        'test',
        'tt_on',
        str(fixture['id']),
        list(fixture['board']),
        str(fixture['to_move']),
        'endgame',
    )
    path = tmp_path / 'request.json'
    path.write_text(json.dumps(request), encoding='utf-8')
    assert tt_1._worker(path) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload['result']['stop_reason'] == 'terminal_depth_completed'
    assert payload['tt_diagnostics']['probes'] > 0
    assert payload['peak_working_set_bytes'] is None or payload['peak_working_set_bytes'] > 0
