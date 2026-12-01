"""局面段階の係数と探索への接続を、座標の参照計算と照合する。"""

from fractions import Fraction

import pytest

from harness import openings, referee
from reversi_player import bitboard, manual_evaluation, reversi, search_trace, timed_search
from test_ai_phase10a import _counts, _legal_positions, _other

_EARLY = (100, 36, 8, -8, 23, -42, -14, 0)
_MIDDLE = (100, 32, 5, -6, 25, -35, -12, 0)
_LATE = (100, 30, 2, -3, 35, -24, -8, 4)
_BOUNDARIES = dict(
    zip(
        ('manual-staged-s%02d' % n for n in range(1, 10)),
        ((16, 40), (16, 49), (16, 56), (24, 40), (24, 49), (24, 56), (32, 40), (32, 49), (32, 56)),
    )
)
_ANCHORS = {
    'manual-linear-l01': (4, 32, 64),
    'manual-linear-l02': (12, 32, 56),
    'manual-linear-l03': (20, 36, 52),
}
_NAMES = (*_BOUNDARIES, *_ANCHORS)


def _reference_weights(name, occupied):
    """分数で宣言どおりの重みを計算し、実装の分子表を使わない。"""
    if name in _BOUNDARIES:
        start, end = _BOUNDARIES[name]
        result = (_EARLY, _MIDDLE, _LATE)[int(occupied >= start) + int(occupied >= end)]
        return tuple(map(Fraction, result))
    start, middle, end = _ANCHORS[name]
    if occupied <= start:
        return tuple(map(Fraction, _EARLY))
    if occupied >= end:
        return tuple(map(Fraction, _LATE))
    if occupied < middle:
        weights = _EARLY, _MIDDLE
        t = Fraction(occupied - start, middle - start)
    else:
        weights = _MIDDLE, _LATE
        t = Fraction(occupied - middle, end - middle)
    return tuple(a + t * (b - a) for a, b in zip(*weights))


def _reference_score(rows, name):
    """座標で得た特徴量と正確な重みから、黒視点で実数へ一度変換する。"""
    counts = tuple(b - w for b, w in zip(_counts(rows, 'B'), _counts(rows, 'W')))
    occupied = 64 - sum(row.count('E') for row in rows)
    return float(sum(c * w for c, w in zip(counts, _reference_weights(name, occupied))) / 5000)


@pytest.mark.parametrize('name', _NAMES)
def test_coefficients_for_every_occupied_count(name):
    """範囲外、全境界と基準点を含め、係数が近似されていないことを検査する。"""
    table = manual_evaluation._COEFFICIENT_TABLES[name]
    assert len(table) == 65
    for n, (weights, divisor) in enumerate(table):
        assert len(weights) == 8 and divisor > 0
        assert tuple(Fraction(w * 5000, divisor) for w in weights) == _reference_weights(name, n)


def test_s05_uses_the_existing_staged_evaluator():
    """S05と既存の段階設定が同じ実行経路であることまで確認する。"""
    assert manual_evaluation.evaluator('manual-staged-s05') is manual_evaluation.evaluator(
        'manual-staged'
    )


def test_phase_evaluation_oracle_and_invariances():
    """実到達局面を座標オラクル、反転、D4、両色の手番と照合する。"""
    for i, (rows, turn, _) in enumerate(_legal_positions(2)):
        position = bitboard.BitPosition.from_rows(rows)
        expected_features = tuple(b - w for b, w in zip(_counts(rows, 'B'), _counts(rows, 'W')))
        n = 64 - sum(r.count('E') for r in rows)
        for name in _NAMES:
            evaluate = manual_evaluation.evaluator(name)
            expected = float(
                sum(x * y for x, y in zip(expected_features, _reference_weights(name, n))) / 5000
            )
            score = evaluate(position, turn)
            assert score == expected
            assert -1 <= score <= 1
            assert evaluate(position, _other(turn)) == score
            assert evaluate(bitboard.BitPosition(position.white, position.black), turn) == -score
            if i % 11 == 0:
                for symmetric in openings._transforms(rows):
                    assert evaluate(bitboard.BitPosition.from_rows(symmetric), turn) == score


def _oracle(rows, turn, root, remaining, name):
    """パスを手数に数えない全幅Minimaxを独立refereeで計算する。"""
    choices = referee.legal_moves(rows, turn)
    if not choices and not referee.legal_moves(rows, _other(turn)):
        delta = sum(line.count(root) - line.count(_other(root)) for line in rows)
        return 1000 + delta if delta > 0 else -1000 + delta if delta else 0
    if not remaining:
        value = _reference_score(rows, name)
        return value if root == 'B' else -value
    if not choices:
        return _oracle(rows, _other(turn), root, remaining, name)
    scores = [
        _oracle(referee.apply_move(rows, turn, m), _other(turn), root, remaining - 1, name)
        for m in choices
    ]
    return (max if turn == root else min)(scores)


@pytest.mark.parametrize('name', _NAMES)
def test_fixed_depth_matches_oracle_with_pass_and_terminal(name):
    """白黒の根、強制パスを作る手、終局に向かう手を固定D2で照合する。"""
    states = tuple(_legal_positions(2))
    passes = [i for i, (_, _, choices) in enumerate(states[:-1]) if not choices]
    assert passes
    for i in {10, 11, len(states) - 2, *(j - 1 for j in passes)}:
        rows, turn, choices = states[i]
        moves = sorted(choices, key=lambda p: (p[1], p[0]))
        scores = [
            _oracle(referee.apply_move(rows, turn, m), _other(turn), turn, 1, name) for m in moves
        ]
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
            bitboard_evaluator=search_trace.direct_evaluator('rows', 'bitboard', None, manual=name),
        )
        expected = max(scores)
        assert actual.completed_depth == 2
        assert actual.value == expected
        assert actual.move == moves[scores.index(expected)]
