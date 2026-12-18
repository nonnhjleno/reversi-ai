"""TT-2Bの軽量置換表のキー・エントリ・正確性契約を検証する。"""

from __future__ import annotations

import pytest

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tests.test_ai_phase3 import CASES

EVALUATOR = manual_evaluation.evaluator('manual-mobility')
NEW_MODES = ('dict', 'light', 'intkey', 'mixed', 'parallel', 'compact')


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
        tt_replacement='always',
        tt_ways=1,
        tt_min_probe_depth=2,
        tt_min_store_depth=2,
    )
    return result, stats


def test_tt2b_options_are_accepted_and_restricted_to_always_one_way() -> None:
    """TT-2B方式はalways・1wayだけを受け付ける。"""
    for mode in NEW_MODES:
        assert ai_engine.validate_tt_options(mode, 'always', 1, 2, 2, False)[0] == mode
    with pytest.raises(ValueError, match='tt2b_mode_requires_always_1way'):
        ai_engine._TranspositionTable(8, None, key_mode='light', replacement='tt1', ways=1)
    with pytest.raises(ValueError, match='tt2b_mode_requires_always_1way'):
        ai_engine._TranspositionTable(8, None, key_mode='parallel', replacement='always', ways=2)


def _exact_key(black: int, white: int, turn: str) -> int:
    """黒白Bitboardと手番をTT-2Bの整数キーへ可逆に符号化する。"""
    return black | (white << 64) | ((1 if turn == 'W' else 0) << 128)


def _key_for(mode: str, black: int, white: int, turn: str) -> ai_engine._TTKey:
    """方式に応じた検証用キーを返す。"""
    if mode in ('dict', 'light'):
        return (black, white, turn)
    return _exact_key(black, white, turn)


@pytest.mark.parametrize('mode', NEW_MODES)
def test_tt2b_table_probe_store_move_and_collision(mode: str) -> None:
    """各方式は同一キーを照合し、別キーを衝突として扱い、最善手を返す。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(
        8, stats, key_mode=mode, replacement='always', ways=1, min_probe_depth=2, min_store_depth=2
    )
    key_a = _key_for(mode, 0x00FF00FF, 0xFF00FF00, 'B')
    key_b = _key_for(mode, 0x00FF00FF, 0xFF00FF00, 'W')
    index_a = table.index(key_a)
    index_b = table.index(key_b)
    table.store(index_a, key_a, 2, 1.5, None, (2, 3))
    assert table.probe(index_a, key_a, 2, -10.0, 10.0) == 1.5
    assert table.move_for(index_a, key_a) == (2, 3)
    if mode == 'dict':
        # 辞書は容量内で別キーを退避しない。
        assert table.probe(index_b, key_b, 2, -10.0, 10.0) is None
        table.store(index_b, key_b, 2, -2.5, None, None)
        assert table.probe(index_a, key_a, 2, -10.0, 10.0) == 1.5
        assert table.probe(index_b, key_b, 2, -10.0, 10.0) == -2.5
        assert stats.replacements == 0
        return
    if index_a == index_b:
        # 同じ添字でも手番を含むキー全体が異なるため、別局面として扱う。
        assert table.probe(index_b, key_b, 2, -10.0, 10.0) is None
        assert table.move_for(index_b, key_b) is None
        assert stats.collisions == 1
        table.store(index_b, key_b, 2, -2.5, None, None)
        assert table.probe(index_b, key_b, 2, -10.0, 10.0) == -2.5
        assert stats.replacements == 1
        assert table.probe(index_a, key_a, 2, -10.0, 10.0) is None
    else:
        table.store(index_b, key_b, 2, -2.5, None, None)
        assert table.probe(index_a, key_a, 2, -10.0, 10.0) == 1.5
        assert table.probe(index_b, key_b, 2, -10.0, 10.0) == -2.5
        assert stats.replacements == 0


@pytest.mark.parametrize('mode', NEW_MODES)
def test_tt2b_table_depth_threshold_and_bounds(mode: str) -> None:
    """深度閾値・深さ不一致・境界種別を既存契約どおり扱う。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(
        8, stats, key_mode=mode, replacement='always', ways=1, min_probe_depth=2, min_store_depth=2
    )
    key = _key_for(mode, 0x0F0F0F0F, 0xF0F0F0F0, 'B')
    index = table.index(key)
    table.store(index, key, 1, 1.0, None)
    assert stats.store_skips == 1
    assert table.probe(index, key, 1, -10.0, 10.0) is None
    assert stats.probe_skips == 1
    table.store(index, key, 2, 3.0, (-1.0, 1.0))
    assert table.probe(index, key, 3, -10.0, 10.0) is None
    assert stats.depth_misses == 1
    assert table.probe(index, key, 2, -10.0, 10.0) is None
    assert table.probe(index, key, 2, -10.0, 3.0) == 3.0
    assert stats.lower == 1
    table.store(index, key, 2, -3.0, (-1.0, 1.0), (1, 1))
    assert table.probe(index, key, 2, -3.0, 10.0) == -3.0
    assert stats.upper == 1
    table.store(index, key, 2, 0.5, None)
    assert table.probe(index, key, 2, -10.0, 10.0) == 0.5
    assert stats.exact == 1


def test_light_entry_is_reused_on_replacement() -> None:
    """lightは置換時にスロットのエントリを生成し直さない。"""
    stats = ai_engine.TTDiagnostics()
    table = ai_engine._TranspositionTable(1, stats, key_mode='light', replacement='always', ways=1)
    key_a = (1, 2, 'B')
    key_b = (3, 4, 'W')
    table.store(0, key_a, 2, 1.0, None)
    slots = table._light_slots
    assert slots is not None
    first = slots[0]
    table.store(0, key_b, 2, 2.0, None)
    assert slots[0] is first
    assert stats.peak_entries == 1
    assert stats.replacements == 1
    assert table.probe(0, key_b, 2, -10.0, 10.0) == 2.0


def test_mixed_key_keeps_black_white_configuration_distinct() -> None:
    """混合関数は黒白の配置が異なる局面を同じ値へ畳み込まない。"""
    key_a = _exact_key(0b01, 0b10, 'B')
    key_b = _exact_key(0b10, 0b01, 'B')
    assert key_a != key_b
    assert ai_engine._mix_tt_key(key_a) != ai_engine._mix_tt_key(key_b)


def test_mixed_parallel_compact_reject_tuple_keys() -> None:
    """整数キー方式はタプルキーを拒否する。"""
    for mode in ('intkey', 'mixed', 'parallel', 'compact'):
        table = ai_engine._TranspositionTable(8, None, key_mode=mode, replacement='always', ways=1)
        with pytest.raises(ValueError, match='invalid_tt2b_key'):
            table.index((1, 2, 'B'))


@pytest.mark.parametrize('mode', NEW_MODES)
def test_tt2b_modes_match_tt_off_on_endgame_case(mode: str) -> None:
    """Bitboard終盤ケースでTT-2B各方式とTT無効のD3値が一致する。"""
    rows = tuple(CASES['late']['rows'])
    color = CASES['late']['color']
    expected, _ = _search(rows, color, 3, tt_capacity=0)
    actual, stats = _search(rows, color, 3, tt_capacity=1024, tt_key_mode=mode)
    assert (actual.move, actual.value, actual.completed_depth) == (
        expected.move,
        expected.value,
        expected.completed_depth,
    )
    assert stats.probes > 0 or stats.probe_skips > 0


@pytest.mark.parametrize('mode', NEW_MODES)
def test_integer_key_modes_require_bitboard(mode: str) -> None:
    """TT-2Bのキー方式はBitboard以外の盤面表現では拒否する。"""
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
            tt_key_mode=mode,
            tt_replacement='always',
            tt_ways=1,
        )
