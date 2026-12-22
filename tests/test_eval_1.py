"""外部棋譜の復元と学習済み評価器の探索接続を検証する。"""

from __future__ import annotations

from itertools import count

from harness import referee
from reversi_player import timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.candidate_d import SPEED_OPTIONS
from reversi_player.eval_1_model import Model
from tools.eval_1_data import _board, _game


def test_wthor_replay_preserves_turn_across_implicit_pass() -> None:
    """独立refereeで作ったパスあり棋譜の手番・合法手・石差を照合する。"""
    rows = referee.INITIAL_ROWS
    turn = 'B'
    moves = []
    expected = []
    passes = 0
    while True:
        other = 'W' if turn == 'B' else 'B'
        legal = referee.legal_moves(rows, turn)
        if not legal:
            if not referee.legal_moves(rows, other):
                break
            passes += 1
        else:
            x, y = min(legal)
            moves.append(10 * (y + 1) + x + 1)
            expected.append((rows, turn))
            rows = referee.apply_move(rows, turn, (x, y))
        turn = other
    assert passes > 0
    raw = bytes([0] * 8 + moves + [0] * (60 - len(moves)))
    _, positions, margin = _game(raw)
    assert margin == sum(row.count('B') - row.count('W') for row in rows)
    for (player, opponent, sign), (prior, color) in zip(positions, expected, strict=True):
        board, legal_moves = _board(f'{player:016x}', f'{opponent:016x}')
        assert board.count('X') == sum(row.count(color) for row in prior)
        assert sign == (1 if color == 'B' else -1)
        assert legal_moves == {
            f'{chr(x + 97)}{y + 1}' for x, y in referee.legal_moves(prior, color)
        }


def test_masked_model_matches_reference_search() -> None:
    """計算済みマスクを使う候補が同じ葉値と探索結果を返す。"""
    rows = referee.INITIAL_ROWS
    model = Model(
        tuple(tuple(stones * 3 - index * 17 for index in range(12)) for stones in range(65))
    )

    def legal(board: tuple[str, ...], turn: str) -> tuple[tuple[int, int], ...]:
        """独立refereeから合法手を取得する。"""
        return tuple(referee.legal_moves(board, turn))

    for turn in ('B', 'W'):
        board = BitPosition.from_rows(rows)
        assert model(board, turn) == model.unrolled(board, turn, board.legal_mask(turn))

    def run(fast: bool) -> timed_search.TimedResult:
        """十分な予算を与え、探索木を比較できるようにする。"""
        clock = count(step=1_000)
        return timed_search.search_iterative(
            rows,
            'B',
            legal(rows, 'B'),
            legal,
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: next(clock),
            policy=timed_search.ResponsePolicy(max_depth=4),
            board_backend='bitboard',
            move_ordering='adap-d3-ekh-m1',
            bitboard_evaluator=model,
            speed_options=SPEED_OPTIONS[:-1] if fast else (),
            masked_bitboard_evaluator=model.unrolled if fast else None,
        )

    baseline, accelerated = run(False), run(True)
    assert baseline.completed_depth == accelerated.completed_depth == 4
    assert (baseline.move, baseline.value, baseline.nodes) == (
        accelerated.move,
        accelerated.value,
        accelerated.nodes,
    )
