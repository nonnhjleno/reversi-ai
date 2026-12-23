"""候補手の親視点、強制パスと終局を独立refereeで検証する。"""

import random

import pytest

from harness import referee
from reversi_player.bitboard import BitPosition
from reversi_player.eval_2_features import FeatureSpec
from reversi_player.eval_2_patterns import INITIAL_PATTERNS
from tools.eval_2_actions import encode_actions


def test_normal_pass_and_terminal_children_against_independent_referee():
    randomizer = random.Random(20261118)
    spec = FeatureSpec(INITIAL_PATTERNS, (4, 60), 'linear')
    covered = set()
    for _ in range(8):
        rows = referee.INITIAL_ROWS
        turn = 'B'
        while True:
            other = 'W' if turn == 'B' else 'B'
            moves = referee.legal_moves(rows, turn)
            if not moves:
                if not referee.legal_moves(rows, other):
                    break
                turn = other
                continue
            board = BitPosition.from_rows(rows)
            actions = None
            for move in moves:
                child = referee.apply_move(rows, turn, move)
                other_moves = referee.legal_moves(child, other)
                own_moves = referee.legal_moves(child, turn)
                kind = 'normal' if other_moves else 'opponent_pass' if own_moves else 'terminal'
                if kind in covered:
                    continue
                if actions is None:
                    actions = {action.move: action for action in encode_actions(board, turn, spec)}
                    assert set(actions) == set(moves)
                action = actions[move]
                assert action.kind == kind
                child_board = BitPosition.from_rows(child)
                if kind == 'normal':
                    assert action.row == tuple(
                        (column, -value) for column, value in spec.row(child_board, other)
                    )
                    assert action.offset == 0
                elif kind == 'opponent_pass':
                    assert action.row == spec.row(child_board, turn)
                    assert action.offset == 0
                else:
                    margin = ''.join(child).count(turn) - ''.join(child).count(other)
                    assert action.row == () and action.offset == margin
                covered.add(kind)
            if covered == {'normal', 'opponent_pass', 'terminal'}:
                break
            rows = referee.apply_move(rows, turn, randomizer.choice(moves))
            turn = other
        if covered == {'normal', 'opponent_pass', 'terminal'}:
            break
    assert covered == {'normal', 'opponent_pass', 'terminal'}


def test_root_pass_and_terminal_return_no_actions():
    passing = (
        'BBBBWBBB',
        'BBWWWWBB',
        'BBWBWWWB',
        'BWBBBBWB',
        'WWWWBWBB',
        'BWBBBBWB',
        'BBBBBBBB',
        'BWWBEWWE',
    )
    spec = FeatureSpec(INITIAL_PATTERNS, (4,), 'step')
    assert not referee.legal_moves(passing, 'B') and referee.legal_moves(passing, 'W')
    assert encode_actions(BitPosition.from_rows(passing), 'B', spec) == ()
    assert encode_actions(BitPosition.from_rows(('B' * 8,) * 8), 'B', spec) == ()


def test_action_input_boundaries():
    spec = FeatureSpec(INITIAL_PATTERNS, (4,), 'step')
    board = BitPosition.from_rows(referee.INITIAL_ROWS)
    with pytest.raises(ValueError, match='invalid_turn'):
        encode_actions(board, 'E', spec)
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        encode_actions(None, 'B', spec)
    with pytest.raises(ValueError, match='invalid_feature_spec'):
        encode_actions(board, 'B', None)
