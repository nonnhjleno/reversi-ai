"""TT-2Bベンチマーク基盤の固定設定とZobrist補助計測を検証する。"""

from __future__ import annotations

from reversi_player import bitboard
from tools import tt_1, tt_2, tt_2b


def test_stage_candidates_follow_preregistered_plan(tmp_path) -> None:
    """プロファイル・本測定・最終検証の候補が事前登録の集合と一致する。"""
    profile, off = tt_2b._stage_candidates('profile', tt_2b.DEFAULT_OUTPUT)
    assert [row['label'] for row in off] == ['tt_off']
    assert [row['label'] for row in profile] == [
        'tt_off',
        'pf_tt2_best',
        *[f'pf_{mode}' for mode in tt_2b.TT2B_MODES],
    ]
    assert all(row['tt_profile'] is True for row in profile[1:])
    assert all(
        row['tt_min_probe_depth'] == 0 and row['tt_min_store_depth'] == 0 for row in profile[1:]
    )

    screening, _ = tt_2b._stage_candidates('screening', tt_2b.DEFAULT_OUTPUT)
    assert [row['label'] for row in screening] == [
        'tt_off',
        'tt2_best',
        *[f'{mode}_p2s2' for mode in tt_2b.TT2B_MODES],
    ]
    assert all(
        row['tt_capacity'] == tt_2b.CAPACITY
        and row['tt_replacement'] == 'always'
        and row['tt_ways'] == 1
        and row['tt_min_probe_depth'] == 2
        and row['tt_min_store_depth'] == 2
        for row in screening[1:]
    )

    selection = {
        'selected': {
            'label': 'light_p2s2',
            'tt_capacity': tt_2b.CAPACITY,
            'tt_key_mode': 'light',
            'tt_replacement': 'always',
            'tt_ways': 1,
            'tt_min_probe_depth': 2,
            'tt_min_store_depth': 2,
            'tt_profile': False,
        }
    }
    tt_1._write_json(tmp_path / 'screening' / 'selection.json', selection)
    final, _ = tt_2b._stage_candidates('final_fixed', tmp_path)
    assert [row['label'] for row in final] == list(tt_2b.FINAL_CONDITIONS)
    assert final[2]['tt_key_mode'] == 'light'
    assert final[2]['label'] == 'tt2b_best'


def test_correctness_positions_include_pass_fixture() -> None:
    """Stage BはPASS盤面と開発局面を含み、重複IDを持たない。"""
    positions = tt_2b._correctness_positions()
    assert positions[0]['id'] == 'E2-pass'
    assert len({str(row['id']) for row in positions}) == len(positions)
    assert len(positions) == 5


def test_zobrist_incremental_matches_recompute_on_moves_and_pass() -> None:
    """着手とpassの差分更新は毎回再計算したZobristと一致する。"""
    fixtures = tt_1._endgame_fixtures()[:2]
    checks = 0
    for fixture in fixtures:
        pos = bitboard.BitPosition.from_rows(tuple(fixture['board']))
        turn = str(fixture['to_move'])
        old_hash = tt_2b._zobrist_recompute(pos.black, pos.white, turn)
        other = 'W' if turn == 'B' else 'B'
        assert tt_2b._zobrist_incremental(
            pos.black, pos.white, turn, pos.black, pos.white, other, old_hash
        ) == tt_2b._zobrist_recompute(pos.black, pos.white, other)
        checks += 1
        for move in pos.legal_moves(turn):
            child = pos.play(turn, move)
            updated = tt_2b._zobrist_incremental(
                pos.black, pos.white, turn, child.black, child.white, other, old_hash
            )
            assert updated == tt_2b._zobrist_recompute(child.black, child.white, other)
            checks += 1
    assert checks > 2


def test_profile_benchmark_records_key_costs_distribution_and_zobrist() -> None:
    """Stage A補助計測は費用・分布・Zobrist一致を記録し、探索比較から外す理由を持つ。"""
    result = tt_2b._profile_benchmark()
    assert result['samples'] > 0
    assert result['zobrist']['mismatches'] == 0
    assert result['zobrist']['checks'] > 0
    assert result['zobrist']['recompute_ns'] > 0
    assert result['zobrist']['incremental_step_ns'] > 0
    assert set(result['index_distribution']) == {
        'tt2_best_packed',
        'intkey',
        'mixed',
        'parallel',
        'compact',
    }
    for item in result['index_distribution'].values():
        assert item['samples'] == result['samples']
        assert item['distinct_slots'] > 0
    assert 'zobrist' in result['omitted_from_search']
    assert tt_2b._candidate('x', key_mode='mixed')['tt_profile'] is False
    assert tt_2._candidate('y', key_mode='mixed')['tt_ways'] == 1
