"""研究用パターンindexを配列参照とD4・手番交換で照合する。"""

from collections import Counter
import random

import pytest

from reversi_player import eval_2_patterns as patterns
from reversi_player.bitboard import BitPosition


def _images(grid):
    """行列の転置と逆順から独立にD4像を列挙する。"""
    for rows in (grid, tuple(zip(*grid))):
        for reverse_rows in (False, True):
            for reverse_columns in (False, True):
                selected = rows[::-1] if reverse_rows else rows
                yield tuple(tuple(row[::-1] if reverse_columns else row) for row in selected)


def _reference(rows, turn, coordinates):
    """座標ラベル盤を変換し、重複する順序付き座標列を除く。"""
    labels = tuple(tuple((x, y) for x in range(8)) for y in range(8))
    variants = {tuple(image[y][x] for x, y in coordinates) for image in _images(labels)}
    other = 'W' if turn == 'B' else 'B'
    values = []
    for variant in variants:
        digits = [0 if rows[y][x] == 'E' else 1 if rows[y][x] == turn else 2 for x, y in variant]
        assert all(rows[y][x] in ('E', turn, other) for x, y in variant)
        values.append(sum(digit * 3**power for power, digit in enumerate(reversed(digits))))
    return sorted(values), Counter(frozenset(v) for v in variants)


def test_pattern_capacity_and_geometric_multiplicity():
    expected = {'line4': 81, 'edge8': 6561, 'diagonal8': 6561, 'corner3x3': 19683}
    assert {p.name: p.table_size for p in patterns.INITIAL_PATTERNS} == expected
    assert sum(expected.values()) == 32886
    for pattern in patterns.INITIAL_PATTERNS:
        _, counts = _reference(('E' * 8,) * 8, 'B', pattern.coordinates)
        assert set(counts.values()) == {pattern.multiplicity}
        assert len(pattern.masks) == sum(counts.values())


@pytest.mark.parametrize('seed', range(16))
def test_indexes_match_independent_reference_and_color_exchange(seed):
    randomizer = random.Random(seed)
    rows = tuple(''.join(randomizer.choice('EBW') for _ in range(8)) for _ in range(8))
    position = BitPosition.from_rows(rows)
    swapped = BitPosition(position.white, position.black)
    for pattern in patterns.INITIAL_PATTERNS:
        for turn in ('B', 'W'):
            expected, _ = _reference(rows, turn, pattern.coordinates)
            actual = patterns.indexes(position, turn, pattern)
            assert sorted(actual) == expected
            assert patterns.indexes(swapped, 'W' if turn == 'B' else 'B', pattern) == actual
            assert all(0 <= index < pattern.table_size for index in actual)
            for image in _images(tuple(tuple(row) for row in rows)):
                transformed = BitPosition.from_rows(tuple(''.join(row) for row in image))
                assert sorted(patterns.indexes(transformed, turn, pattern)) == expected


def test_leading_ternary_digit_and_side_to_move():
    pattern = patterns.compile_patterns((('sample', ((0, 0), (1, 0), (2, 0), (3, 0))),))[0]
    board = BitPosition.from_rows(('BWE' + 'E' * 5,) + ('E' * 8,) * 7)
    # 変換前の座標列はコンパイル後の一つの像に必ず含まれる。
    coordinates = tuple(1 << x for x in range(4))
    offset = pattern.masks.index(coordinates)
    assert patterns.indexes(board, 'B', pattern)[offset] == 1 * 27 + 2 * 9
    assert patterns.indexes(board, 'W', pattern)[offset] == 2 * 27 + 1 * 9


@pytest.mark.parametrize(
    'coordinates',
    [(), ((0, 0),), ((0, 0), (0, 0)), ((8, 0), (0, 0)), ((True, 0), (0, 0)), ((0,), (0, 0))],
)
def test_invalid_coordinates_are_rejected(coordinates):
    with pytest.raises(ValueError, match='invalid_pattern_coordinates'):
        patterns.compile_patterns((('bad', coordinates),))


def test_duplicate_names_and_invalid_inputs_are_rejected():
    coords = ((0, 0), (1, 0))
    with pytest.raises(ValueError, match='invalid_pattern_name'):
        patterns.compile_patterns((('x', coords), ('x', coords)))
    with pytest.raises(ValueError, match='empty_patterns'):
        patterns.compile_patterns(())
    pattern = patterns.INITIAL_PATTERNS[0]
    board = BitPosition(0, 0)
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        patterns.indexes(None, 'B', pattern)
    with pytest.raises(ValueError, match='invalid_turn'):
        patterns.indexes(board, 'E', pattern)
    with pytest.raises(ValueError, match='invalid_pattern'):
        patterns.indexes(board, 'B', None)


def test_pass_and_terminal_positions_are_encoded_without_changing_board():
    from harness import referee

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
    terminal = ('B' * 8,) * 8
    assert not referee.legal_moves(passing, 'B')
    assert referee.legal_moves(passing, 'W')
    assert not referee.legal_moves(terminal, 'B')
    assert not referee.legal_moves(terminal, 'W')
    for rows in (passing, terminal):
        board = BitPosition.from_rows(rows)
        before = board.black, board.white
        for turn in ('B', 'W'):
            for pattern in patterns.INITIAL_PATTERNS:
                expected, _ = _reference(rows, turn, pattern.coordinates)
                assert sorted(patterns.indexes(board, turn, pattern)) == expected
        assert (board.black, board.white) == before


def test_direct_pattern_construction_validates_coordinates():
    with pytest.raises(ValueError, match='invalid_pattern_coordinates'):
        patterns.Pattern('invalid', ((0, 0), (0, 0)))
    with pytest.raises(TypeError):
        patterns.Pattern('invalid', ((0, 0), (1, 0)), masks=())
