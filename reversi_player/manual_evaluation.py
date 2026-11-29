"""Bitboardで数える手作業の非終局評価。値は常に黒視点。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from reversi_player.bitboard import BitPosition

_FULL = (1 << 64) - 1
_LEFT = 0x0101010101010101
_RIGHT = _LEFT << 7
_CORNERS = 0x8100000000000081
_PACK_FILE = 0x0102040810204080


def _portable_count(bits: int) -> int:
    """bit_countのないPythonで同じ個数を得る。"""
    return bin(bits).count('1')


_count: Callable[[int], int] = getattr(int, 'bit_count', _portable_count)


def _edge_count(edge: int) -> int:
    """1辺を8bitで表し、両端から続く石を和集合として数える。角は除く。"""
    stable = 0
    for corner, step in ((1, 1), (128, -1)):
        bit = corner
        while bit and edge & bit:
            stable |= bit
            bit = bit << step if step > 0 else bit >> -step
    return _count(stable & 0x7E)


_EDGE_COUNTS = tuple(_edge_count(edge) for edge in range(256))
_CORNER_NEIGHBORS = tuple(
    (
        1 << (x + 8 * y),
        1 << (adjacent_x + 8 * adjacent_y),
        (1 << (adjacent_x + 8 * y)) | (1 << (x + 8 * adjacent_y)),
    )
    for x, adjacent_x in ((0, 1), (7, 6))
    for y, adjacent_y in ((0, 1), (7, 6))
)
_EARLY = (100, 36, 8, -8, 23, -42, -14, 0)
_MIDDLE = (100, 32, 5, -6, 25, -35, -12, 0)
_LATE = (100, 30, 2, -3, 35, -24, -8, 4)


def _neighbors(bits: int) -> int:
    """8方向に隣接する座標の和集合を得る。列の折り返しを除く。"""
    lateral = ((bits & ~_LEFT) >> 1) | ((bits & ~_RIGHT) << 1)
    row = bits | lateral
    return (lateral | (row << 8) | (row >> 8)) & _FULL


def _stable_edges(bits: int) -> int:
    """4辺の角につながる石の下界。角を除くため辺間で重ならない。"""
    return (
        _EDGE_COUNTS[bits & 255]
        + _EDGE_COUNTS[bits >> 56]
        + _EDGE_COUNTS[((bits & _LEFT) * _PACK_FILE >> 56) & 255]
        + _EDGE_COUNTS[(((bits >> 7) & _LEFT) * _PACK_FILE >> 56) & 255]
    )


def _mobility(position: BitPosition) -> int:
    """両色が今すぐ置けるマス数の差を返す。"""
    return _count(position.legal_mask('B')) - _count(position.legal_mask('W'))


def _features(position: BitPosition) -> tuple[int, int, int, int, int, int, int]:
    """固定順で黒−白の非終局特徴を返す。"""
    black, white = position.black, position.white
    empty = _FULL ^ (black | white)
    neighbor_empty = _neighbors(empty)
    x_mask = c_mask = 0
    for corner, x_square, c_squares in _CORNER_NEIGHBORS:
        if empty & corner:
            x_mask |= x_square
            c_mask |= c_squares
    return (
        _count(black & _CORNERS) - _count(white & _CORNERS),
        _mobility(position),
        _count(_neighbors(white) & empty) - _count(_neighbors(black) & empty),
        _count(black & neighbor_empty) - _count(white & neighbor_empty),
        _stable_edges(black) - _stable_edges(white),
        _count(black & x_mask) - _count(white & x_mask),
        _count(black & c_mask) - _count(white & c_mask),
    )


def _cornell(position: BitPosition, _turn: str) -> float:
    """Mini-Othello公開式の三項を同じ比で実装する。"""
    black, white = position.black, position.white
    corners = _count(black & _CORNERS) - _count(white & _CORNERS)
    return (1000 * corners + 100 * _mobility(position) + _count(black) - _count(white)) / 10464


def _weighted(position: BitPosition, weights: tuple[int, ...]) -> float:
    """符号を含む固定係数の内積を有界な値へ変換する。"""
    score = sum(value * weight for value, weight in zip(_features(position), weights))
    if weights[-1]:
        score += weights[-1] * (_count(position.black) - _count(position.white))
    return score / 5000


def _mobility_value(position: BitPosition, _turn: str) -> float:
    """中盤の係数を全ての非終局に用いる。"""
    return _weighted(position, _MIDDLE)


def _staged(position: BitPosition, _turn: str) -> float:
    """空き数で序盤・中盤・終盤の係数を選ぶ。"""
    occupied = _count(position.black | position.white)
    weights = _EARLY if occupied <= 23 else _LATE if occupied >= 49 else _MIDDLE
    return _weighted(position, weights)


_EVALUATORS = {
    'manual-cornell': _cornell,
    'manual-mobility': _mobility_value,
    'manual-staged': _staged,
}


def evaluator(name: str) -> Callable[[BitPosition, str], float]:
    """実験名を非終局Bitboard評価に結び付ける。"""
    try:
        return _EVALUATORS[name]
    except KeyError as error:
        raise ValueError('invalid_manual_evaluation') from error
