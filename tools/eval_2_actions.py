"""候補手後の疎特徴を親手番の評価尺度へ変換する研究用部品。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from reversi_player.bitboard import BitPosition
from reversi_player.eval_2_features import FeatureSpec, SparseRow

ActionKind = Literal['normal', 'opponent_pass', 'terminal']


@dataclass(frozen=True)
class ActionFeatures:
    """着手座標、親視点の疎行、固定石差と着手後の状態種別。"""

    move: tuple[int, int]
    row: SparseRow
    offset: float
    kind: ActionKind


def encode_actions(
    position: BitPosition, turn: str, spec: FeatureSpec
) -> tuple[ActionFeatures, ...]:
    """全合法手の子局面を親視点に変換する。根で合法手がなければ空列。"""
    if not isinstance(position, BitPosition):
        raise ValueError('invalid_bitboard_position')
    if type(turn) is not str or turn not in ('B', 'W'):
        raise ValueError('invalid_turn')
    if not isinstance(spec, FeatureSpec):
        raise ValueError('invalid_feature_spec')
    other = 'W' if turn == 'B' else 'B'
    result: list[ActionFeatures] = []
    for move in position.legal_moves(turn):
        child = position.play(turn, move)
        if child.legal_mask(other):
            row = tuple((column, -value) for column, value in spec.row(child, other))
            result.append(ActionFeatures(move, row, 0.0, 'normal'))
        elif child.legal_mask(turn):
            result.append(ActionFeatures(move, spec.row(child, turn), 0.0, 'opponent_pass'))
        else:
            result.append(ActionFeatures(move, (), float(child.disc_difference(turn)), 'terminal'))
    return tuple(result)
