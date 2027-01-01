"""高速混合評価と終盤境界の検証。"""

from __future__ import annotations

import pytest

from reversi_player.bitboard import BitPosition
from tools import eval_3_common as common
from tools import integration_2_c2


def _fake_candidate(name: str, value: float) -> common.CandidateEvaluator:
    """既知の定数評価を返すテスト用成分を作る。"""

    def leaf(_board: BitPosition, _turn: str) -> float:
        return value

    def masked(_board: BitPosition, _turn: str, _mask: int) -> float:
        return value

    def stone(_board: BitPosition, _turn: str) -> float:
        return value * 64.0

    return common.CandidateEvaluator(name, leaf, masked, stone, 8, 8, (), None, 'test')


class _Bundle:
    """事前に決めた成分を提供する。"""

    def evaluator(self, name: str) -> common.CandidateEvaluator:
        values = {'eval1b_l4_fast': 0.2, 'fast_array_rich': 0.6, 'quant16_rich': 0.8}
        return _fake_candidate(name, values[name])


def test_mixture_weights_and_late_boundary() -> None:
    """等重みと占有48・49の両側で葉・共有マスクの値を照合する。"""
    models = integration_2_c2._models(_Bundle())
    for stones in (48, 49):
        board = BitPosition((1 << stones) - 1, 0)
        for name, expected in (
            ('baseline', 0.2),
            ('fast_rich_equal', 0.4),
            ('quant16_equal', 0.5),
            ('late_rich_equal', 0.2 if stones == 48 else 0.4),
        ):
            assert models[name].leaf(board, 'B') == pytest.approx(expected)
            assert models[name].masked(board, 'B', 0) == pytest.approx(expected)
