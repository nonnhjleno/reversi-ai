"""Game Qualityの尺度、イベントと正式評価の独立性を検証する。"""

import pytest

from harness import evaluate
from tools import game_quality as gq


def test_events_confirm_reversal_across_neutral_and_reset_at_hole():
    """互角を挟む逆転を一度だけ確定し、未観測区間の因果を推測しない。"""
    values = [0.19, 0.18, 0.001, -0.002, -0.18, -0.19, None, 0.18, 0.19]
    rows = [
        {'ply': p, 'black_value': value, 'decision_events': []} for p, value in enumerate(values, 1)
    ]
    found = [event for event in gq.events(rows) if event['kind'] == 'reversal']
    assert [(e['ply'], e['confirmed_ply'], e['color']) for e in found] == [(5, 6, 'W')]
    assert gq.band(-0.17) == -2
    assert gq.band(0.001) == gq.band(-0.001) == 0


def test_default_hook_and_gq0_do_not_change_formal_result(monkeypatch):
    """取得済み正式結果をそのまま返し、GQ-0は事後処理を省略する。"""
    report = {'status': {'decision': 'undetermined'}}
    calls = []
    monkeypatch.setattr(evaluate, '_evaluate', lambda *a: report)
    monkeypatch.setattr(evaluate, '_game_quality_after', calls.append)
    assert evaluate.evaluate('a', 'b') is report
    assert evaluate.evaluate('a', 'b', game_quality=False) is report
    assert evaluate.evaluate('a', 'b', evaluation_profile='smoke') is report
    assert calls == [report]


def test_export_refuses_protected_or_unknown(tmp_path):
    """不明な由来と正式独立集合のexportを拒否する。"""
    for role in ('unknown', 'protected'):
        gq.replace_json(tmp_path / 'state.json', {'dataset_role': role, 'status': 'complete'})
        with pytest.raises(ValueError, match='verified_development'):
            gq.export(tmp_path, tmp_path / 'out.jsonl', 2, 0, set())
    assert not (tmp_path / 'out.jsonl').exists()


def test_undefined_rates_stay_missing():
    """分母がないときに0%を作らない。"""
    assert gq.rate(0, 0)['rate'] is None
    assert gq.distribution([])['p95'] is None
