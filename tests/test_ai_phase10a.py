"""手作業評価の座標参照と実プロセスの接続を独立に検証する。"""

from itertools import product
from random import Random

import pytest

from harness import openings, referee
from reversi_player import bitboard, manual_evaluation, reversi, search_trace, timed_search

_CORNERS = ((0, 0), (0, 7), (7, 0), (7, 7))
_NAMES = ('manual-cornell', 'manual-mobility', 'manual-staged')
_ADJACENT = tuple((dx, dy) for dx, dy in product((-1, 0, 1), repeat=2) if (dx, dy) != (0, 0))


def _other(turn):
    """反対色を返す。"""
    return 'W' if turn == 'B' else 'B'


def _neighbors(x, y):
    """盤内の8近傍を座標で列挙する。"""
    return {(x + dx, y + dy) for dx, dy in _ADJACENT if 0 <= x + dx < 8 and 0 <= y + dy < 8}


def _counts(rows, side):
    """盤面の1色を走査して特徴量を得る。ビット計算は使わない。"""
    stones = {(x, y) for x, y in product(range(8), repeat=2) if rows[y][x] == side}
    enemies = {(x, y) for x, y in product(range(8), repeat=2) if rows[y][x] == _other(side)}
    empty = {(x, y) for x, y in product(range(8), repeat=2) if rows[y][x] == 'E'}
    stable = set()
    risk_x = set()
    risk_c = set()
    for x, y in _CORNERS:
        dx, dy = (1 if x == 0 else -1), (1 if y == 0 else -1)
        if (x, y) in empty:
            risk_x.add((x + dx, y + dy))
            risk_c.update(((x + dx, y), (x, y + dy)))
        if (x, y) in stones:
            for step_x, step_y in ((dx, 0), (0, dy)):
                for i in range(1, 7):
                    tile = (x + i * step_x, y + i * step_y)
                    if tile not in stones:
                        break
                    stable.add(tile)
    return (
        len(stones.intersection(_CORNERS)),
        len(referee.legal_moves(rows, side)),
        sum(bool(_neighbors(x, y) & enemies) for x, y in empty),
        sum(bool(_neighbors(x, y) & empty) for x, y in stones),
        len(stable),
        len(stones & risk_x),
        len(stones & risk_c),
        len(stones),
    )


def _reference(rows, name):
    """事前登録の式を座標の計数へ適用する。"""
    c, m, p, f, s, x, a, d = (b - w for b, w in zip(_counts(rows, 'B'), _counts(rows, 'W')))
    if name == 'manual-cornell':
        return (10 * c + m + d / 100) / 104.64
    empty = sum(row.count('E') for row in rows)
    if name == 'manual-staged' and empty >= 41:
        return (100 * c + 36 * m + 8 * p - 8 * f + 23 * s - 42 * x - 14 * a) / 5000
    if name == 'manual-staged' and empty <= 15:
        return (100 * c + 30 * m + 2 * p - 3 * f + 35 * s - 24 * x - 8 * a + 4 * d) / 5000
    return (100 * c + 32 * m + 5 * p - 6 * f + 25 * s - 35 * x - 12 * a) / 5000


def _legal_positions(seed):
    """独立refereeで完全棋譜を生成し、パスを含む状態を列挙する。"""
    rng = Random(seed)
    rows, turn = referee.INITIAL_ROWS, 'B'
    while True:
        moves = referee.legal_moves(rows, turn)
        yield rows, turn, moves
        if moves:
            rows = referee.apply_move(rows, turn, rng.choice(moves))
        elif not referee.legal_moves(rows, _other(turn)):
            return
        turn = _other(turn)


@pytest.mark.parametrize('seed', [10, 71, 701, 998])
def test_independent_features_symmetries_and_phase_thresholds(seed):
    """実到達盤面の特徴ごとに照合し、手番や対称性の誤りを検出する。"""
    counts = set()
    for index, (rows, turn, _) in enumerate(_legal_positions(seed)):
        counts.add(sum(row.count('E') for row in rows))
        position = bitboard.BitPosition.from_rows(rows)
        expected = tuple(b - w for b, w in zip(_counts(rows, 'B'), _counts(rows, 'W')))
        assert manual_evaluation._features(position) == expected[:7]
        for name in _NAMES:
            value = manual_evaluation.evaluator(name)
            score = value(position, turn)
            assert -1 <= score <= 1
            assert score == pytest.approx(_reference(rows, name), abs=1e-15)
            assert value(position, _other(turn)) == score
            assert value(bitboard.BitPosition(position.white, position.black), turn) == -score
            if index % 9 == 0:
                assert all(
                    value(bitboard.BitPosition.from_rows(sym), turn) == score
                    for sym in openings._transforms(rows)
                )
    assert counts.issuperset({15, 16, 40, 41})


def test_edge_bound_and_empty_corner_penalties():
    """両端から到達する石を一度数え、空き角だけ隣接リスクを数える。"""
    rows = ('BBBBBBBB', 'WBEEEEEE', 'WEEEEEEE') + ('EEEEEEEE',) * 5
    p = bitboard.BitPosition.from_rows(rows)
    assert manual_evaluation._stable_edges(p.black) == 6
    assert manual_evaluation._stable_edges(p.white) == 0
    assert manual_evaluation._features(p)[5:] == (0, 0)
    opened = ('EBBBBBBB',) + rows[1:]
    assert manual_evaluation._features(bitboard.BitPosition.from_rows(opened))[5:] == (1, 0)
    for edge in range(256):
        rows = (''.join('B' if edge & (1 << x) else 'E' for x in range(8)),) + ('EEEEEEEE',) * 7
        assert (
            manual_evaluation._stable_edges(bitboard.BitPosition.from_rows(rows).black)
            == (_counts(rows, 'B')[4])
        )


def _oracle(rows, turn, root, depth, name):
    """独立refereeで全幅Minimaxを終局・パス込みで解く。"""
    moves = referee.legal_moves(rows, turn)
    if not moves and not referee.legal_moves(rows, _other(turn)):
        difference = sum(row.count(root) - row.count(_other(root)) for row in rows)
        return 1000 + difference if difference > 0 else -1000 + difference if difference else 0
    if depth == 0:
        return _reference(rows, name) * (1 if root == 'B' else -1)
    if not moves:
        return _oracle(rows, _other(turn), root, depth, name)
    values = (
        _oracle(referee.apply_move(rows, turn, move), _other(turn), root, depth - 1, name)
        for move in moves
    )
    return (max if root == turn else min)(values)


@pytest.mark.parametrize('name', _NAMES)
def test_iterative_alpha_beta_matches_full_width_oracle(name):
    """白黒とパスを含む合法な終盤を同じ評価の全幅探索と照合する。"""
    states = list(_legal_positions(2))
    assert any(not moves for _, _, moves in states[:-1])
    indexes = {10, 11, len(states) - 2}
    indexes.update(i - 1 for i, (_, _, moves) in enumerate(states[:-1]) if not moves and i > 0)
    for index in sorted(indexes):
        rows, turn, choices = states[index]
        assert choices
        moves = sorted(choices, key=lambda p: (p[1], p[0]))
        scores = [
            _oracle(referee.apply_move(rows, turn, move), _other(turn), turn, 1, name)
            for move in moves
        ]
        expected = max(scores)
        actual = timed_search.search_iterative(
            rows,
            turn,
            tuple(moves),
            reversi.legal_moves_for,
            reversi.apply_move,
            command_received_ns=0,
            policy=timed_search.ResponsePolicy(max_depth=2),
            clock=lambda: 0,
            board_backend='bitboard',
            bitboard_evaluator=manual_evaluation.evaluator(name),
        )
        assert actual.completed_depth == 2
        assert actual.value == pytest.approx(expected, abs=1e-15)
        assert actual.move == moves[scores.index(expected)]


@pytest.mark.parametrize(
    ('value', 'backend', 'manual', 'error'),
    [
        ('rows', 'array', 'manual-staged', 'requires_bitboard'),
        ('bitboard', 'bitboard', 'manual-staged', 'requires_bitboard'),
        ('rows', 'bitboard', 'bad', 'invalid_manual'),
        ('rows', 'bitboard', None, 'invalid_manual'),
    ],
)
def test_reject_ambiguous_settings(value, backend, manual, error):
    """未対応または競合する設定を拒否する。"""
    with pytest.raises(ValueError, match=error):
        search_trace.direct_evaluator(value, backend, None, manual=manual)
