"""全候補手の教師比較が同値とEdaxの列を正しく読むことの回帰。"""

import pytest

from tools.eval_1b_teachers import Score, _pair, _parse_edax


def test_teacher_pair_preserves_ties_and_direction() -> None:
    """最善同値集合を保持し、指定手のregretを参照側の尺度で算出する。"""
    a = {'e6': Score(3, '5', 8), 'd3': Score(3, '5', 9), 'c4': Score(1, '5', 7)}
    b = {'d3': Score(5, '9', 14), 'c4': Score(5, '9', 12), 'e6': Score(0, '9', 18)}
    report = _pair(a, b)
    assert report['best_set_intersects'] is True
    assert report['best_set_equal'] is False
    assert report['left_first_regret_in_right'] == 5
    assert report['right_first_regret_in_left'] == 0
    assert report['pair_inversions'] == 1
    assert report['pair_comparable'] == 1


def test_edax_parser_rejects_missing_or_reordered_rows() -> None:
    """N/sが空の列と負値を読み、途中の行欠損を完了と扱わない。"""
    output = (
        ' # | depth|score|       time   |  nodes (N)  |   N/s    | principal variation\n'
        '  1|   15   +28        0:00.000        100502            a8 A7\n'
        '  2|    9   -08        0:00.031        401405   12948548 h5 H7\n'
    )
    assert _parse_edax(output, 2) == [Score(28, '15', 100502, 0.0), Score(-8, '9', 401405, 0.031)]
    with pytest.raises(ValueError, match='row count'):
        _parse_edax(output, 3)
    with pytest.raises(ValueError, match='invalid Edax'):
        _parse_edax(output.replace('2|', '3|'), 2)
