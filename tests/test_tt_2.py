"""TT-2のキー方式・置換方針・way数・適用深度の契約を検証する。"""

from __future__ import annotations

import pytest

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tests.test_ai_phase3 import CASES
from tests.test_ordering_1 import position

EVALUATOR = manual_evaluation.evaluator('manual-mobility')


def _legal(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """独立refereeの合法手列挙を返す。"""
    return tuple(referee.legal_moves(rows, color))


def _search(
    rows: ai_engine.BoardRows,
    color: str,
    depth: int,
    *,
    tt_capacity: int = 0,
    tt_key_mode: str = 'object',
    tt_replacement: str = 'tt1',
    tt_ways: int = 1,
    tt_min_probe_depth: int = 0,
    tt_min_store_depth: int = 0,
) -> tuple[timed_search.TimedResult, ai_engine.TTDiagnostics]:
    """Bitboard・W0評価・固定深度で探索し、TT診断と結果を返す。"""
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    stats = ai_engine.TTDiagnostics()
    result = timed_search.search_iterative(
        rows,
        color,
        legal,
        _legal,
        referee.apply_move,
        command_received_ns=0,
        policy=timed_search.ResponsePolicy(max_depth=depth),
        clock=lambda: 0,
        tt_capacity=tt_capacity,
        tt_stats=stats,
        move_ordering='adap-d3-ekh-m1',
        board_backend='bitboard',
        bitboard_evaluator=EVALUATOR,
        tt_key_mode=tt_key_mode,
        tt_replacement=tt_replacement,
        tt_ways=tt_ways,
        tt_min_probe_depth=tt_min_probe_depth,
        tt_min_store_depth=tt_min_store_depth,
    )
    return result, stats


def test_capacity_accepts_large_power_of_two() -> None:
    """TT-2の容量は2の20乗まで受け付け、2の21乗は拒否する。"""
    assert ai_engine.validate_tt_capacity(1_048_576) == 1_048_576
    with pytest.raises(ValueError, match='invalid_tt_capacity'):
        ai_engine.validate_tt_capacity(2_097_152)


def test_tt_options_validation() -> None:
    """未知のキー方式・置換方針・way数・深度・計測フラグを拒否する。"""
    with pytest.raises(ValueError, match='invalid_tt_key_mode'):
        ai_engine.validate_tt_options('hash', 'tt1', 1, 0, 0, False)
    with pytest.raises(ValueError, match='invalid_tt_replacement'):
        ai_engine.validate_tt_options('packed', 'oldest', 1, 0, 0, False)
    with pytest.raises(ValueError, match='invalid_tt_ways'):
        ai_engine.validate_tt_options('packed', 'tt1', 3, 0, 0, False)
    with pytest.raises(ValueError, match='invalid_tt_depth_threshold'):
        ai_engine.validate_tt_options('packed', 'tt1', 1, -1, 0, False)
    with pytest.raises(ValueError, match='invalid_tt_profile'):
        ai_engine.validate_tt_options('packed', 'tt1', 1, 0, 0, 1)


def test_packed_tt_key_matches_array_backend_forbidden() -> None:
    """packed/dictキーはBitboard以外の盤面表現では拒否する。"""
    with pytest.raises(ValueError, match='packed_tt_key_requires_bitboard'):
        timed_search.search_iterative(
            referee.INITIAL_ROWS,
            'B',
            _legal(referee.INITIAL_ROWS, 'B'),
            _legal,
            referee.apply_move,
            command_received_ns=0,
            policy=timed_search.ResponsePolicy(max_depth=2),
            clock=lambda: 0,
            tt_capacity=8,
            tt_key_mode='packed',
        )


def test_dict_mode_evicts_oldest_at_capacity() -> None:
    """辞書方式は容量超過で最古のキーを退避し、異なるキーを混同しない。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(2, stats, key_mode='dict')
    for key in (10, 20, 30):
        table.store(table.index(key), key, 2, float(key), None)
    assert stats.peak_entries == 2
    assert stats.replacements == 1
    assert stats.collisions == 0
    assert table.probe(table.index(10), 10, 2, -100, 100) is None
    assert table.probe(table.index(20), 20, 2, -100, 100) == 20.0
    assert table.probe(table.index(30), 30, 2, -100, 100) == 30.0


def test_depth_replacement_skips_shallow_store() -> None:
    """depth方針は浅い保存を拒否し、深い保存だけを置換する。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(1, stats, replacement='depth')
    table.store(0, 'A', 2, 1.0, None)
    table.store(0, 'B', 1, 2.0, None)
    assert stats.store_skips == 1 and stats.stores == 1 and stats.replacements == 0
    assert table.probe(0, 'B', 1, -10, 10) is None
    table.store(0, 'B', 3, 3.0, None)
    assert stats.stores == 2 and stats.replacements == 1
    assert table.probe(0, 'B', 3, -10, 10) == 3.0
    assert table.probe(0, 'A', 2, -10, 10) is None


def test_always_and_newest_replacement() -> None:
    """alwaysは深さに関係なく置換し、2wayのnewestは最古の世代を選ぶ。"""
    always_stats = ai_engine.TTDiagnostics()
    always = ai_engine._TranspositionTable(1, always_stats, replacement='always')
    always.store(0, 'A', 3, 1.0, None)
    always.store(0, 'B', 1, 2.0, None)
    assert always.probe(0, 'B', 1, -10, 10) == 2.0
    assert always_stats.replacements == 1

    newest_stats = ai_engine.TTDiagnostics()
    newest = ai_engine._TranspositionTable(2, newest_stats, replacement='newest', ways=2)
    for key in ('A', 'B'):
        newest.store(0, key, 2, float(ord(key)), None)
    newest.store(0, 'C', 1, 3.0, None)
    assert newest.probe(0, 'A', 2, -100, 100) is None
    assert newest.probe(0, 'B', 2, -100, 100) is not None
    assert newest.probe(0, 'C', 1, -100, 100) == 3.0


def test_two_way_bucket_holds_two_keys_then_replaces_shallower(monkeypatch) -> None:
    """2wayバケットは2キーを保持し、depth方針は最小深度のスロットを置換する。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(2, stats, replacement='depth', ways=2)
    assert table.index('A') == table.index('B') == 0
    table.store(0, 'A', 2, 1.0, None)
    table.store(0, 'B', 1, 2.0, None)
    assert table.probe(0, 'A', 2, -10, 10) == 1.0
    assert table.probe(0, 'B', 1, -10, 10) == 2.0
    table.store(0, 'C', 0, 3.0, None)
    assert stats.store_skips == 1
    table.store(0, 'C', 1, 3.0, None)
    assert stats.replacements == 1
    assert table.probe(0, 'A', 2, -10, 10) == 1.0
    assert table.probe(0, 'B', 1, -10, 10) is None
    assert table.probe(0, 'C', 1, -10, 10) == 3.0


def test_depth_newest_ages_out_old_entry(monkeypatch) -> None:
    """depth_newestは浅い保存を拒否するが、古いエントリは世代経過後に置換する。"""
    monkeypatch.setattr(ai_engine, '_TT_AGE_LIMIT', 2)
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(1, stats, replacement='depth_newest')
    table.store(0, 'A', 3, 1.0, None)
    table.store(0, 'B', 1, 2.0, None)
    assert stats.store_skips == 1
    table.store(0, 'B', 1, 2.0, None)
    table.store(0, 'B', 1, 2.0, None)
    assert table.probe(0, 'B', 1, -10, 10) == 2.0
    assert table.probe(0, 'A', 3, -10, 10) is None


def test_depth_thresholds_skip_probe_and_store() -> None:
    """参照・保存の最小残り深度を下回る照会と保存を拒否する。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(4, stats, min_probe_depth=2, min_store_depth=2)
    table.store(0, 'A', 1, 1.0, None)
    assert stats.store_skips == 1 and stats.stores == 0
    table.store(0, 'A', 2, 2.0, None)
    assert stats.stores == 1
    assert table.probe(0, 'A', 1, -10, 10) is None
    assert stats.probe_skips == 1
    assert table.probe(0, 'A', 2, -10, 10) == 2.0


@pytest.mark.parametrize(
    'options',
    [
        {'tt_key_mode': 'packed', 'tt_replacement': 'tt1', 'tt_ways': 1},
        {'tt_key_mode': 'packed', 'tt_replacement': 'depth', 'tt_ways': 2},
        {'tt_key_mode': 'packed', 'tt_replacement': 'depth_newest', 'tt_ways': 2},
        {'tt_key_mode': 'dict', 'tt_replacement': 'tt1', 'tt_ways': 1},
        {
            'tt_key_mode': 'packed',
            'tt_replacement': 'tt1',
            'tt_ways': 1,
            'tt_min_probe_depth': 2,
            'tt_min_store_depth': 2,
        },
    ],
)
def test_tt2_options_preserve_fixed_depth_values(options: dict[str, object]) -> None:
    """追加オプションは固定深度の着手・値・完了深度をTT無効と一致させる。"""
    rows, color = position(955, 12)
    expected, _ = _search(rows, color, 3, tt_capacity=0)
    actual, stats = _search(rows, color, 3, tt_capacity=256, **options)  # type: ignore[arg-type]
    assert (actual.move, actual.value, actual.completed_depth) == (
        expected.move,
        expected.value,
        expected.completed_depth,
    )
    assert stats.probes > 0 or int(options.get('tt_min_probe_depth', 0)) > 3


def test_case_late_packed_and_dict_match_reference() -> None:
    """Bitboard終盤ケースでpacked・dictとTT無効のD3値が一致する。"""
    rows = tuple(CASES['late']['rows'])
    color = CASES['late']['color']
    expected, _ = _search(rows, color, 3, tt_capacity=0)
    for key_mode in ('object', 'packed', 'dict'):
        actual, stats = _search(
            rows,
            color,
            3,
            tt_capacity=1024,
            tt_key_mode=key_mode,
            tt_replacement='depth_newest',
            tt_ways=2 if key_mode != 'dict' else 1,
        )
        assert (actual.move, actual.value) == (expected.move, expected.value)
        assert stats.probes > 0
