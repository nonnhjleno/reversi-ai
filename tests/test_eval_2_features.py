"""段階別疎特徴の列配置、幾何学的重複、視点と入力境界を検証する。"""

import pytest

from reversi_player.bitboard import BitPosition
from reversi_player.eval_2_patterns import INITIAL_PATTERNS
from reversi_player.eval_2_features import FeatureSpec


def _images(rows):
    """行列の転置・反転から盤面のD4像を得る。"""
    for image in (rows, tuple(zip(*rows))):
        for flip_rows in (False, True):
            for flip_columns in (False, True):
                selected = image[::-1] if flip_rows else image
                yield tuple(''.join(row[::-1] if flip_columns else row) for row in selected)


def test_empty_and_full_board_hand_calculated_features():
    spec = FeatureSpec(INITIAL_PATTERNS, (0,), 'step')
    assert spec.offsets == (0, 81, 6642, 13203)
    assert spec.phase_width == spec.width == 32886
    empty = BitPosition(0, 0)
    assert spec.row(empty, 'B') == ((0, 8.0), (81, 4.0), (6642, 2.0), (13203, 4.0))
    black = BitPosition((1 << 64) - 1, 0)
    expected = (
        (40, 8.0),
        (81 + 3280, 4.0),
        (6642 + 3280, 2.0),
        (13203 + 9841, 4.0),
    )
    assert spec.row(black, 'B') == expected
    assert spec.row(BitPosition(0, (1 << 64) - 1), 'W') == expected


def test_interpolation_creates_separate_phase_columns():
    board = BitPosition.from_rows(('E' * 8,) * 3 + ('EEEBWEEE', 'EEEWBEEE') + ('E' * 8,) * 3)
    single = FeatureSpec(INITIAL_PATTERNS, (0,), 'linear')
    linear = FeatureSpec(INITIAL_PATTERNS, (0, 64), 'linear')
    assert linear.width == 2 * single.width
    assert linear.phase_weights(4) == ((0, 0.9375), (1, 0.0625))
    reference = single.row(board, 'B')
    actual = dict(linear.row(board, 'B'))
    assert len(actual) == 2 * len(reference)
    for column, value in reference:
        assert actual[column] == pytest.approx(value * 0.9375)
        assert actual[column + single.width] == pytest.approx(value * 0.0625)


def test_phase_boundaries_and_middle_tie():
    linear = FeatureSpec(INITIAL_PATTERNS, (10, 20, 40), 'linear')
    step = FeatureSpec(INITIAL_PATTERNS, (10, 20, 40), 'step')
    assert linear.phase_weights(0) == ((0, 1.0),)
    assert linear.phase_weights(10) == ((0, 1.0),)
    assert linear.phase_weights(15) == ((0, 0.5), (1, 0.5))
    assert linear.phase_weights(20) == ((1, 1.0),)
    assert linear.phase_weights(64) == ((2, 1.0),)
    assert step.phase_weights(14) == ((0, 1.0),)
    assert step.phase_weights(15) == ((1, 1.0),)
    assert step.phase_weights(30) == ((2, 1.0),)


def test_d4_and_color_exchange_preserve_features():
    rows = (
        'BEEWEEEE',
        'EBWEEEEE',
        'EEEWBEEE',
        'EBBWWEEE',
        'EEWBWEEE',
        'EEEEEWEE',
        'EEEEEEBE',
        'WEEEEEEE',
    )
    board = BitPosition.from_rows(rows)
    spec = FeatureSpec(INITIAL_PATTERNS, (4, 32, 60), 'linear')
    expected = spec.row(board, 'B')
    assert spec.row(BitPosition(board.white, board.black), 'W') == expected
    for image in _images(tuple(tuple(row) for row in rows)):
        assert spec.row(BitPosition.from_rows(image), 'B') == expected
    assert len({index for index, _ in expected}) == len(expected)
    assert all(0 <= index < spec.width and value > 0 for index, value in expected)


@pytest.mark.parametrize('anchors', [(), (4, 4), (9, 4), (-1,), (65,), (True,), [4]])
def test_invalid_phase_anchors(anchors):
    with pytest.raises(ValueError, match='invalid_phase_anchors'):
        FeatureSpec(INITIAL_PATTERNS, anchors, 'step')


def test_invalid_patterns_mode_stones_and_turn():
    with pytest.raises(ValueError, match='invalid_feature_patterns'):
        FeatureSpec((), (0,), 'step')
    with pytest.raises(ValueError, match='invalid_feature_patterns'):
        FeatureSpec((INITIAL_PATTERNS[0], INITIAL_PATTERNS[0]), (0,), 'step')
    with pytest.raises(ValueError, match='invalid_phase_mode'):
        FeatureSpec(INITIAL_PATTERNS, (0,), 'invalid')
    spec = FeatureSpec(INITIAL_PATTERNS, (0,), 'step')
    for stones in (-1, 65, True):
        with pytest.raises(ValueError, match='invalid_stone_count'):
            spec.phase_weights(stones)
    with pytest.raises(ValueError, match='invalid_turn'):
        spec.row(BitPosition(0, 0), 'E')
    with pytest.raises(ValueError, match='invalid_bitboard_position'):
        spec.row(None, 'B')


def test_standalone_player_directory_import():
    """提出時にpackage親がなくても対局側moduleを読み込める。"""
    from pathlib import Path
    import subprocess
    import sys

    player = Path(__file__).resolve().parents[1] / 'reversi_player'
    result = subprocess.run(
        [sys.executable, '-B', '-c', 'import eval_2_patterns, eval_2_features'],
        cwd=player,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
