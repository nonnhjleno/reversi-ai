"""Speed-2単独候補の盤面・評価・探索木と対の実行順を検証する。"""

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search
from tools import speed_1, speed_2

_OPTIONS = sorted(timed_search._SPEED_OPTIONS - {'baseline'})


def _positions() -> Iterator[tuple[tuple[str, ...], str]]:
    """開発局面から両色と合法手0を含む盤面を得る。"""
    _, positions = speed_1._load()
    for case in positions.values():
        for turn in ('B', 'W'):
            yield tuple(case['board']), turn


def test_board_candidates_against_referee() -> None:
    """合法手・着手後の盤面と反転を独立refereeと照合する。"""
    for rows, turn in _positions():
        state = bitboard.BitPosition.from_rows(rows)
        legal = tuple(referee.legal_moves(rows, turn))
        mask = state.legal_mask(turn)
        assert bitboard.legal_moves_from_mask(mask) == legal
        for move in legal:
            after = state._play_known_coordinate(turn, move).to_rows()
            assert after == state.play(turn, move).to_rows() == referee.apply_move(rows, turn, move)
            other = 'W' if turn == 'B' else 'B'
            flips = sum(
                1 << (8 * y + x)
                for y in range(8)
                for x in range(8)
                if rows[y][x] == other and after[y][x] == turn
            )
            assert state.flips(turn, move) == flips
        assert state.to_rows() == rows


def test_w0_with_mask_and_unrolled_sum() -> None:
    """空マスクと両色に対して、W0の特徴量と値が既存経路に一致する。"""
    for rows, turn in _positions():
        state = bitboard.BitPosition.from_rows(rows)
        mask = state.legal_mask(turn)
        black = mask if turn == 'B' else state.legal_mask('B')
        white = mask if turn == 'W' else state.legal_mask('W')
        difference = black.bit_count() - white.bit_count()
        assert manual_evaluation._features(state, difference) == manual_evaluation._features(state)
        expected = manual_evaluation._mobility_value(state, turn)
        assert manual_evaluation._mobility_value_from_mask(state, turn, mask) == expected
        assert manual_evaluation._mobility_value_unrolled(state, turn) == expected


@pytest.mark.parametrize('option', _OPTIONS)
@pytest.mark.parametrize('capacity', [0, 262144])
def test_fixed_search_tree_and_before_deadline(option: str, capacity: int) -> None:
    """TT有無、通常完走・中断、パス・終局における探索木を照合する。"""
    cases = speed_1._load()[1]

    def play(case: str, selected: str, step: int) -> tuple[object, ...]:
        """仮想時計で時刻判定と途中中断を再現する。"""
        data = cases[case]
        rows, turn = tuple(data['board']), data['to_move']
        legal = tuple(referee.legal_moves(rows, turn))
        clock = itertools.count(0, step)
        trace: list[timed_search.Iteration] = []
        result = timed_search.search_iterative(
            rows,
            turn,
            legal,
            lambda p, c: tuple(referee.legal_moves(p, c)),
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: next(clock),
            policy=timed_search.ResponsePolicy(max_depth=4),
            iterations=trace,
            board_backend='bitboard',
            move_ordering='adap-d3-ekh-m1',
            bitboard_evaluator=manual_evaluation._mobility_value,
            tt_capacity=capacity,
            tt_move_ordering=bool(capacity),
            tt_key_mode='packed',
            tt_replacement='always',
            tt_min_probe_depth=2,
            tt_min_store_depth=2,
            speed_option=selected,
        )
        assert (result.move in legal) if legal else result.move is None
        return (
            result.move,
            result.value,
            result.nodes,
            result.leaves,
            result.cutoffs,
            result.passes,
            result.completed_depth,
            result.stop_reason,
            [(it.move, it.value, it.nodes, it.completed) for it in trace],
        )

    for case in ('SQ-075', 'SQ-081', 'SQ-065', 'SQ-035'):
        assert play(case, option, 17) == play(case, 'baseline', 17)
    assert play('SQ-035', option, 10_000_000) == play('SQ-035', 'baseline', 10_000_000)


def test_balanced_pair_per_position() -> None:
    """局面ごとに基準先行・候補先行を同数に割り当てる。"""
    ids = ['one', 'two', 'three', 'four', 'five']
    schedule = list(speed_2._ordered(ids, 6))
    for key in ids:
        assert [order[0] for case, _, order in schedule if case == key].count('ref') == 3
