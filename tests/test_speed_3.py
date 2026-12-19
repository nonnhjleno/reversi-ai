"""Speed-3の複数候補指定、組み合わせ同値性、拒否条件を検証する。"""

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest

from harness import referee
from reversi_player import bitboard, manual_evaluation, timed_search
from tools import speed_1

_PAIRS = (
    ('share_leaf_mask', 'unroll_w0_sum'),
    ('share_leaf_mask', 'skip_leaf_coordinates'),
    ('share_leaf_mask', 'unroll_w0_sum', 'skip_leaf_coordinates'),
    ('share_leaf_mask', 'unroll_w0_sum', 'skip_leaf_coordinates', 'known_coordinate'),
    ('share_leaf_mask', 'known_coordinate'),
    ('unroll_w0_sum', 'known_coordinate'),
)


def _positions() -> Iterator[tuple[tuple[str, ...], str]]:
    """開発局面から両色と合法手0を含む盤面を得る。"""
    _, positions = speed_1._load()
    for case in positions.values():
        for turn in ('B', 'W'):
            yield tuple(case['board']), turn


def test_w0_from_mask_unrolled_matches_existing() -> None:
    """共有マスクと直接和の組み合わせでも特徴量とW0値が一致する。"""
    for rows, turn in _positions():
        state = bitboard.BitPosition.from_rows(rows)
        mask = state.legal_mask(turn)
        expected = manual_evaluation._mobility_value(state, turn)
        assert manual_evaluation._mobility_value_from_mask_unrolled(state, turn, mask) == expected
        assert manual_evaluation._mobility_value_from_mask(state, turn, mask) == expected
        assert manual_evaluation._mobility_value_unrolled(state, turn) == expected


@pytest.mark.parametrize('options', _PAIRS)
@pytest.mark.parametrize('capacity', [0, 262144])
def test_combined_options_same_tree_and_before_deadline(
    options: tuple[str, ...], capacity: int
) -> None:
    """TT有無、通常完走・中断、パス・終局で複数候補の探索木が基準に一致する。"""
    cases = speed_1._load()[1]

    def play(case: str, selected: str | tuple[str, ...], step: int) -> tuple[object, ...]:
        """仮想時計で時刻判定と途中中断を再現する。"""
        data = cases[case]
        rows, turn = tuple(data['board']), data['to_move']
        legal = tuple(referee.legal_moves(rows, turn))
        clock = itertools.count(0, step)
        trace: list[timed_search.Iteration] = []
        arguments: dict[str, object] = (
            {'speed_option': selected} if isinstance(selected, str) else {'speed_options': selected}
        )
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
            **arguments,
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
        assert play(case, options, 17) == play(case, 'baseline', 17)
    assert play('SQ-035', options, 10_000_000) == play('SQ-035', 'baseline', 10_000_000)


def test_speed_option_validation() -> None:
    """単独指定の後方互換性を保ち、不明・重複・矛盾した組み合わせを拒否する。"""
    assert timed_search._resolve_speed_options('baseline', None) == ()
    assert timed_search._resolve_speed_options('share_leaf_mask', None) == ('share_leaf_mask',)
    assert timed_search._resolve_speed_options(
        'baseline', ['unroll_w0_sum', 'share_leaf_mask']
    ) == ('share_leaf_mask', 'unroll_w0_sum')
    assert timed_search._resolve_speed_options('share_leaf_mask', ['share_leaf_mask']) == (
        'share_leaf_mask',
    )
    assert timed_search._resolve_speed_options('baseline', ['baseline']) == ()
    bad: list[tuple[object, object]] = [
        ('unknown', None),
        ('share_leaf_mask', ['unknown']),
        ('share_leaf_mask', ['unroll_w0_sum']),
        ('baseline', ['baseline', 'share_leaf_mask']),
        ('baseline', ['share_leaf_mask', 'baseline']),
        ('baseline', ['share_leaf_mask', 'share_leaf_mask']),
        ('baseline', ['share_leaf_mask', 'reuse_pass_moves']),
        ('baseline', 'share_leaf_mask'),
        ('baseline', [1]),
    ]
    for option, options in bad:
        with pytest.raises(ValueError):
            timed_search._resolve_speed_options(option, options)


def test_combined_options_reject_wrong_backend_and_evaluator() -> None:
    """候補の組み合わせも手作業mobilityとBitboard以外では有効にしない。"""
    rows = speed_1._load()[1]['SQ-001']['board']
    turn = speed_1._load()[1]['SQ-001']['to_move']
    legal = tuple(referee.legal_moves(tuple(rows), turn))
    for options, backend, evaluator in (
        (['share_leaf_mask', 'unroll_w0_sum'], 'array', None),
        (['share_leaf_mask', 'skip_leaf_coordinates'], 'bitboard', manual_evaluation._staged),
    ):
        with pytest.raises(ValueError, match='speed_option_requires_manual_mobility_bitboard'):
            timed_search.search_iterative(
                tuple(rows),
                turn,
                legal,
                lambda p, c: tuple(referee.legal_moves(p, c)),
                referee.apply_move,
                command_received_ns=0,
                policy=timed_search.ResponsePolicy(max_depth=2),
                board_backend=backend,
                move_ordering='adap-d3-ekh-m1',
                bitboard_evaluator=evaluator,
                speed_options=options,
            )


def _terminal_value(rows: tuple[str, ...], turn: str) -> float:
    """終局盤面を手番視点の終局評価値へ変換する。"""
    other = 'W' if turn == 'B' else 'B'
    margin = ''.join(rows).count(turn) - ''.join(rows).count(other)
    if margin > 0:
        return float(1000 + margin)
    if margin < 0:
        return float(-1000 + margin)
    return 0.0


def _exact(rows: tuple[str, ...], turn: str) -> tuple[float, set[tuple[int, int]]]:
    """refereeだけで完全読みし、最善値と最善手集合を返す。"""
    moves = tuple(referee.legal_moves(rows, turn))
    other = 'W' if turn == 'B' else 'B'
    if moves:
        children = [(referee.apply_move(rows, turn, move), move) for move in moves]
        scores = [(-_exact(child, other)[0], move) for child, move in children]
        best = max(score for score, _ in scores)
        return best, {move for score, move in scores if score == best}
    if referee.legal_moves(rows, other):
        value, _ = _exact(rows, other)
        return -value, set()
    return _terminal_value(rows, turn), set()


@pytest.mark.parametrize('options', _PAIRS)
@pytest.mark.parametrize('capacity', [0, 262144])
def test_combined_options_agree_with_independent_endgame_oracle(
    options: tuple[str, ...], capacity: int
) -> None:
    """複数候補でも独立refereeの完全読みと着手・評価値が一致する。"""
    cases = speed_1._load()[1]
    for case in ('SQ-081', 'SQ-065'):
        data = cases[case]
        rows, turn = tuple(data['board']), data['to_move']
        legal = tuple(referee.legal_moves(rows, turn))
        expected_value, expected_moves = _exact(rows, turn)
        if legal:
            result = timed_search.search_iterative(
                rows,
                turn,
                legal,
                lambda p, c: tuple(referee.legal_moves(p, c)),
                referee.apply_move,
                command_received_ns=0,
                clock=lambda: 0,
                policy=timed_search.ResponsePolicy(max_depth=6),
                board_backend='bitboard',
                move_ordering='adap-d3-ekh-m1',
                bitboard_evaluator=manual_evaluation._mobility_value,
                tt_capacity=capacity,
                tt_move_ordering=bool(capacity),
                tt_key_mode='packed',
                tt_replacement='always',
                tt_min_probe_depth=2,
                tt_min_store_depth=2,
                speed_options=options,
            )
            assert result.move in expected_moves
            assert result.value == expected_value
            assert result.stop_reason in ('terminal_depth_completed', 'max_depth_completed')
