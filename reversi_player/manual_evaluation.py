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


def _features(
    position: BitPosition, mobility: int | None = None
) -> tuple[int, int, int, int, int, int, int]:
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
        _mobility(position) if mobility is None else mobility,
        _count(_neighbors(white) & empty) - _count(_neighbors(black) & empty),
        _count(black & neighbor_empty) - _count(white & neighbor_empty),
        _stable_edges(black) - _stable_edges(white),
        _count(black & x_mask) - _count(white & x_mask),
        _count(black & c_mask) - _count(white & c_mask),
    )


def mobility_features(position: BitPosition) -> tuple[int, ...]:
    """Ridgeと共有する8特徴量を黒−白の順で返す。"""
    return (*_features(position), _count(position.black) - _count(position.white))


def _cornell(position: BitPosition, _turn: str) -> float:
    """Mini-Othello公開式の三項を同じ比で実装する。"""
    black, white = position.black, position.white
    corners = _count(black & _CORNERS) - _count(white & _CORNERS)
    return (1000 * corners + 100 * _mobility(position) + _count(black) - _count(white)) / 10464


def _weighted(position: BitPosition, weights: tuple[int, ...], divisor: int = 5000) -> float:
    """符号を含む固定係数の内積を有界な値へ変換する。"""
    score = sum(value * weight for value, weight in zip(_features(position), weights))
    if weights[-1]:
        score += weights[-1] * (_count(position.black) - _count(position.white))
    return score / divisor


def _mobility_value(position: BitPosition, _turn: str) -> float:
    """中盤の係数を全ての非終局に用いる。"""
    return _weighted(position, _MIDDLE)


def _mobility_value_from_mask(position: BitPosition, turn: str, current: int) -> float:
    """探索で計算済みの手番側マスクを使って、同じW0値を返す。"""
    if turn == 'B':
        mobility = _count(current) - _count(position.legal_mask('W'))
    else:
        mobility = _count(position.legal_mask('B')) - _count(current)
    return (
        sum(value * weight for value, weight in zip(_features(position, mobility), _MIDDLE)) / 5000
    )


def _mobility_value_unrolled(position: BitPosition, _turn: str) -> float:
    """W0の整数加重和を直接計算し、従来と同じ除算で値を返す。"""
    a, b, c, d, e, f, g = _features(position)
    wa, wb, wc, wd, we, wf, wg, _ = _MIDDLE
    return (a * wa + b * wb + c * wc + d * wd + e * we + f * wf + g * wg) / 5000


def _mobility_value_from_mask_unrolled(position: BitPosition, turn: str, current: int) -> float:
    """共有マスクで求めたW0の特徴量から、zipを使わず同じ加重和を返す。"""
    if turn == 'B':
        mobility = _count(current) - _count(position.legal_mask('W'))
    else:
        mobility = _count(position.legal_mask('B')) - _count(current)
    a, b, c, d, e, f, g = _features(position, mobility)
    wa, wb, wc, wd, we, wf, wg, _ = _MIDDLE
    return (a * wa + b * wb + c * wc + d * wd + e * we + f * wf + g * wg) / 5000


def _staged(position: BitPosition, _turn: str) -> float:
    """空き数で序盤・中盤・終盤の係数を選ぶ。"""
    occupied = _count(position.black | position.white)
    weights = _EARLY if occupied <= 23 else _LATE if occupied >= 49 else _MIDDLE
    return _weighted(position, weights)


_BOUNDARIES = {
    's01': (16, 40),
    's02': (16, 49),
    's03': (16, 56),
    's04': (24, 40),
    's05': (24, 49),
    's06': (24, 56),
    's07': (32, 40),
    's08': (32, 49),
    's09': (32, 56),
}

_ANCHORS = {'l01': (4, 32, 64), 'l02': (12, 32, 56), 'l03': (20, 36, 52)}


def _interpolate(
    occupied: int, left: int, right: int, first: tuple[int, ...], last: tuple[int, ...]
) -> tuple[tuple[int, ...], int]:
    """係数分子と評価時の除数を生成する。実行時の葉では使わない。"""
    numerators = tuple((right - occupied) * a + (occupied - left) * b for a, b in zip(first, last))
    return numerators, (right - left) * 5000


def _linear_row(occupied: int, anchors: tuple[int, int, int]) -> tuple[tuple[int, ...], int]:
    """基準点と範囲外では従来係数をそのまま使う。"""
    start, middle, end = anchors
    if occupied <= start:
        return _EARLY, 5000
    if occupied == middle:
        return _MIDDLE, 5000
    if occupied >= end:
        return _LATE, 5000
    if occupied < middle:
        return _interpolate(occupied, start, middle, _EARLY, _MIDDLE)
    return _interpolate(occupied, middle, end, _MIDDLE, _LATE)


_COEFFICIENT_TABLES: dict[str, tuple[tuple[tuple[int, ...], int], ...]] = {
    'manual-staged-' + label: tuple(
        (_EARLY if n < middle else _MIDDLE if n < late else _LATE, 5000) for n in range(65)
    )
    for label, (middle, late) in _BOUNDARIES.items()
}
_COEFFICIENT_TABLES.update(
    {
        'manual-linear-' + label: tuple(_linear_row(n, anchors) for n in range(65))
        for label, anchors in _ANCHORS.items()
    }
)


def _table_evaluator(
    table: tuple[tuple[tuple[int, ...], int], ...],
) -> Callable[[BitPosition, str], float]:
    """石数で係数を取得する既存の黒視点評価を返す。"""

    def evaluate(position: BitPosition, _turn: str) -> float:
        """事前計算した整数係数で特徴を評価する。"""
        weights, divisor = table[_count(position.black | position.white)]
        return _weighted(position, weights, divisor)

    return evaluate


_EVALUATORS = {
    'manual-cornell': _cornell,
    'manual-mobility': _mobility_value,
    'manual-staged': _staged,
    **{name: _table_evaluator(table) for name, table in _COEFFICIENT_TABLES.items()},
    'manual-staged-s05': _staged,
}


def opponent_potential_mobility(position: BitPosition, mover_color: str) -> int:
    """着手後盤面で、着手側の石に8近傍で隣接する空きマスの個数を返す。

    同一の空きマスはビット和集合により重複計上しない。
    """
    if mover_color == 'B':
        own = position.black
    elif mover_color == 'W':
        own = position.white
    else:
        raise ValueError('invalid_color')
    empty = _FULL ^ (position.black | position.white)
    return _count(_neighbors(own) & empty)


def light_ordering_score(
    position: BitPosition,
    mover_color: str,
    own_mask: int,
    opp_mask: int,
) -> int:
    """着手後盤面の角・Mobility・潜在Mobilityを着手側視点で軽量採点する。

    既存W0の中盤係数（角100、Mobility 32、潜在Mobility 5）を用いる。
    両者合法手なしの終局時は確定石差から非終局範囲外の値を返し、パスは非終局として扱う。
    """
    if mover_color == 'B':
        own, opp = position.black, position.white
    elif mover_color == 'W':
        own, opp = position.white, position.black
    else:
        raise ValueError('invalid_color')
    if opp_mask == 0 and own_mask == 0:
        diff = _count(own) - _count(opp)
        if diff > 0:
            return 5_000_000 + 5000 * diff
        if diff < 0:
            return -5_000_000 + 5000 * diff
        return 0
    empty = _FULL ^ (own | opp)
    corners = _count(own & _CORNERS) - _count(opp & _CORNERS)
    mobility = _count(own_mask) - _count(opp_mask)
    potential = _count(_neighbors(opp) & empty) - _count(_neighbors(own) & empty)
    return 100 * corners + 32 * mobility + 5 * potential


def evaluator(name: str) -> Callable[[BitPosition, str], float]:
    """実験名を非終局Bitboard評価に結び付ける。"""
    try:
        return _EVALUATORS[name]
    except KeyError as error:
        raise ValueError('invalid_manual_evaluation') from error
