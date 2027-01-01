"""終盤の空きマスを完全読みする軽量Bitboardソルバ。

`timed_search.search_iterative` の通常探索とは独立に、終局石差を直接計算する。
すべての返す値は手番視点ではなく根の着手色 `color` 視点の終局石差である。
途中で締切やノード上限に達した場合は未完了を明示し、部分結果を返さない。
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable, Literal

from reversi_player import ai_engine
from reversi_player.bitboard import BitPosition

Clock = Callable[[], int]
OrderingName = Literal['static', 'mobility', 'parity-mobility']

_FULL = (1 << 64) - 1
_CORNER_BITS = (1 << 0) | (1 << 7) | (1 << 56) | (1 << 63)
_CORNER_SET = frozenset((0, 7, 56, 63))
_X_SQUARE_BITS = (
    (1 << 1) | (1 << 6) | (1 << 9) | (1 << 14) | (1 << 49) | (1 << 54) | (1 << 57) | (1 << 62)
)
_RIGHT = 0x8080808080808080
_LEFT = 0x0101010101010101


@dataclass(frozen=True)
class EndgameResult:
    """終盤完全読みの結果。未完了時は best_move / margin を公開しない。"""

    completed: bool
    best_move: tuple[int, int] | None
    margin: int | None
    wdl: str | None
    root_move_values: dict[str, int]
    optimal_moves: tuple[str, ...]
    nodes: int
    leaves: int
    cutoffs: int
    tt_hits: int
    tt_stores: int
    ordering: str
    use_tt: bool
    stable_bounds: bool
    reason: str


def _counts(black: int, white: int) -> tuple[int, int]:
    """黒白それぞれの石数を返す。"""
    return black.bit_count(), white.bit_count()


def _edge_stable_lower(own: int) -> int:
    """角から辺に連続する自石を数え、証明可能な安定石数の下界を返す。

    辺に沿って角から途切れずに続く石だけを数える。空きや相手石で止まる。
    すべての返す石は最後まで反転されないため、過大評価しない。
    """
    stable = own & _CORNER_BITS
    for corner, deltas in (
        (0, (1, 8)),
        (7, (-1, 8)),
        (56, (1, -8)),
        (63, (-1, -8)),
    ):
        if not ((own >> corner) & 1):
            continue
        for delta in deltas:
            pos = corner + delta
            while 0 <= pos < 64:
                if pos in _CORNER_SET:
                    break
                if delta in (1, -1) and pos % 8 in (0, 7):
                    break
                if not ((own >> pos) & 1):
                    break
                stable |= 1 << pos
                pos += delta
    return stable.bit_count()


def stable_discs_lower_bound(black: int, white: int) -> tuple[int, int]:
    """黒・白の証明可能な安定石数下界を返す。"""
    return _edge_stable_lower(black), _edge_stable_lower(white)


def _empty_components(empty: int) -> list[tuple[int, int]]:
    """空きマスの4近傍連結成分とサイズを返す。"""
    components: list[tuple[int, int]] = []
    remaining = empty
    while remaining:
        seed = remaining & -remaining
        component = seed
        frontier = seed
        remaining ^= seed
        while frontier:
            neighbours = (
                ((frontier & ~_RIGHT) << 1)
                | ((frontier & ~_LEFT) >> 1)
                | ((frontier << 8) & _FULL)
                | (frontier >> 8)
            ) & remaining
            remaining ^= neighbours
            component |= neighbours
            frontier = neighbours
        components.append((component, component.bit_count()))
    return components


def _component_size(labels: list[tuple[int, int]], bit: int) -> int:
    """着手先ビットが属する空き成分サイズを返す。"""
    for component, size in labels:
        if component & bit:
            return size
    return 1


class _SearchLimitReached(Exception):
    """時間・ノード上限による中断。"""


def solve_endgame(
    board: BitPosition,
    color: str,
    *,
    use_tt: bool = True,
    ordering: OrderingName = 'parity-mobility',
    stable_bounds: bool = False,
    collect_root_values: bool = False,
    max_nodes: int | None = None,
    deadline_ns: int | None = None,
    clock: Clock | None = None,
    check_interval: int = 256,
) -> EndgameResult:
    """終局石差を完全読みし、根の着手色視点の最大石差と最善手を返す。

    `deadline_ns` は `clock()` と同じ単調時刻の絶対値で、`clock` 省略時は
    `time.perf_counter_ns` を使う。上限到達時は `completed=False` を返し、
    `best_move` と `margin` は `None` にする。
    """
    if not isinstance(board, BitPosition):
        raise ValueError('invalid_bitboard_position')
    if color not in ('B', 'W'):
        raise ValueError('invalid_color')
    if ordering not in ('static', 'mobility', 'parity-mobility'):
        raise ValueError('invalid_endgame_ordering')
    if max_nodes is not None and max_nodes < 0:
        raise ValueError('invalid_max_nodes')
    now = clock if clock is not None else time.perf_counter_ns
    nodes = 0
    leaves = 0
    cutoffs = 0
    tt_hits = 0
    tt_stores = 0
    tt: dict[int, tuple[int, int, int | None]] = {}
    # entry: (flag, value, best_bit)。flag: 0=exact, 1=lower, 2=upper
    root_moves = board.legal_moves(color)

    def check() -> None:
        """一定ノードごとに上限を確認する。"""
        if max_nodes is not None and nodes >= max_nodes:
            raise _SearchLimitReached('node_limit')
        if deadline_ns is not None and nodes % check_interval == 0 and now() >= deadline_ns:
            raise _SearchLimitReached('time_limit')

    def terminal_margin(black: int, white: int, turn: str) -> int:
        """現在手番側から見た終局石差を返す。"""
        b, w = _counts(black, white)
        diff = b - w
        return diff if turn == 'B' else -diff

    def solve(
        black: int,
        white: int,
        turn: str,
        alpha: int,
        beta: int,
        remaining: int,
    ) -> tuple[int, int | None]:
        nonlocal nodes, leaves, cutoffs, tt_hits, tt_stores
        nodes += 1
        check()
        key = black | (white << 64) | ((1 if turn == 'W' else 0) << 128)
        original_alpha, original_beta = alpha, beta
        tt_move: int | None = None
        if use_tt:
            entry = tt.get(key)
            if entry is not None:
                flag, entry_value, move_bit = entry
                tt_hits += 1
                if flag == 0:
                    return entry_value, move_bit
                if flag == 1 and entry_value >= beta:
                    return entry_value, move_bit
                if flag == 2 and entry_value <= alpha:
                    return entry_value, move_bit
                if flag == 1 and entry_value > alpha:
                    alpha = entry_value
                elif flag == 2 and entry_value < beta:
                    beta = entry_value
                tt_move = move_bit
        if stable_bounds and remaining >= 3:
            black_stable, white_stable = stable_discs_lower_bound(black, white)
            if turn == 'B':
                lower = 2 * black_stable - 64
                upper = 64 - 2 * white_stable
            else:
                lower = 2 * white_stable - 64
                upper = 64 - 2 * black_stable
            if lower >= beta:
                return lower, tt_move
            if upper <= alpha:
                return upper, tt_move
        pos = BitPosition(black, white)
        mask = pos.legal_mask(turn)
        best_bit: int | None = None
        if mask == 0:
            other = 'W' if turn == 'B' else 'B'
            if pos.legal_mask(other) == 0:
                leaves += 1
                value = terminal_margin(black, white, turn)
            else:
                child_value, _ = solve(black, white, other, -beta, -alpha, remaining)
                value = -child_value
        else:
            moves_bits: list[int] = []
            m = mask
            while m:
                bit = m & -m
                moves_bits.append(bit)
                m ^= bit
            if ordering == 'static':
                moves_bits.sort(
                    key=lambda bit: (
                        0 if bit in _CORNER_SET else 1,
                        1 if bit & _X_SQUARE_BITS else 0,
                        bit,
                    )
                )
            else:
                labels = _empty_components(_FULL ^ (black | white))
                scored: list[tuple[tuple[int, int, int, int], int]] = []
                for bit in moves_bits:
                    idx = bit.bit_length() - 1
                    move = (idx % 8, idx // 8)
                    child = pos.play(turn, move)
                    child_pos = BitPosition(child.black, child.white)
                    opp_mobility = child_pos.legal_mask('W' if turn == 'B' else 'B').bit_count()
                    corner = 0 if bit in _CORNER_SET else 1
                    x_square = 1 if bit & _X_SQUARE_BITS else 0
                    parity = 0
                    if ordering == 'parity-mobility':
                        parity = 0 if _component_size(labels, bit) % 2 == 1 else 1
                    scored.append(((corner, parity, x_square, opp_mobility), bit))
                scored.sort(key=lambda item: (item[0], item[1]))
                moves_bits = [item[1] for item in scored]
                if tt_move is not None and tt_move in moves_bits:
                    moves_bits.remove(tt_move)
                    moves_bits.insert(0, tt_move)
            value = -10_000
            for bit in moves_bits:
                idx = bit.bit_length() - 1
                move = (idx % 8, idx // 8)
                child = pos.play(turn, move)
                child_value, _ = solve(
                    child.black,
                    child.white,
                    'W' if turn == 'B' else 'B',
                    -beta,
                    -alpha,
                    remaining - 1,
                )
                child_value = -child_value
                if child_value > value:
                    value = child_value
                    best_bit = bit
                if value > alpha:
                    alpha = value
                if alpha >= beta:
                    cutoffs += 1
                    break
                check()
        if value <= original_alpha:
            flag = 2
        elif value >= original_beta:
            flag = 1
        else:
            flag = 0
        if use_tt:
            tt[key] = (flag, value, best_bit)
            tt_stores += 1
        return value, best_bit

    root_move_values: dict[str, int] = {}
    try:
        if not root_moves:
            root_other = 'W' if color == 'B' else 'B'
            if not board.legal_mask(root_other):
                margin = board.disc_difference(color)
                reason = 'terminal'
            else:
                remaining = 64 - (board.black | board.white).bit_count()
                value, _ = solve(board.black, board.white, root_other, -65, 65, remaining)
                margin = -value
                reason = 'pass'
            return EndgameResult(
                True,
                None,
                margin,
                'W' if margin > 0 else 'L' if margin < 0 else 'D',
                {},
                (),
                nodes,
                leaves,
                cutoffs,
                tt_hits,
                tt_stores,
                ordering,
                use_tt,
                stable_bounds,
                reason,
            )
        remaining = 64 - (board.black | board.white).bit_count()
        if collect_root_values:
            for move in root_moves:
                child = board.play(color, move)
                other = 'W' if color == 'B' else 'B'
                value, _ = solve(
                    child.black,
                    child.white,
                    other,
                    -65,
                    65,
                    remaining - 1,
                )
                root_move_values[f'{move[0]} {move[1]}'] = -value
            best_value = max(root_move_values.values())
            optimal = tuple(move for move, value in root_move_values.items() if value == best_value)
            chosen_optimal = min(
                (tuple(int(x) for x in move.split()) for move in optimal),
                key=lambda m: (m[1], m[0]),
            )
            best_move_tuple: tuple[int, int] | None = (chosen_optimal[0], chosen_optimal[1])
            margin = best_value
        else:
            alpha, beta = -65, 65
            margin = -10_000
            best_move_tuple = None
            for move in root_moves:
                child = board.play(color, move)
                other = 'W' if color == 'B' else 'B'
                value, _ = solve(
                    child.black,
                    child.white,
                    other,
                    -beta,
                    -alpha,
                    remaining - 1,
                )
                value = -value
                if value > margin or (
                    value == margin
                    and best_move_tuple is not None
                    and (move[1], move[0]) < (best_move_tuple[1], best_move_tuple[0])
                ):
                    margin, best_move_tuple = value, move
                if value > alpha:
                    alpha = value
                check()
            optimal = (
                (f'{best_move_tuple[0]} {best_move_tuple[1]}',)
                if best_move_tuple is not None
                else ()
            )
        best_move = best_move_tuple
        reason = 'completed'
        return EndgameResult(
            True,
            best_move,
            margin,
            'W' if margin > 0 else 'L' if margin < 0 else 'D',
            root_move_values,
            optimal,
            nodes,
            leaves,
            cutoffs,
            tt_hits,
            tt_stores,
            ordering,
            use_tt,
            stable_bounds,
            reason,
        )
    except _SearchLimitReached as limit:
        return EndgameResult(
            False,
            None,
            None,
            None,
            {},
            (),
            nodes,
            leaves,
            cutoffs,
            tt_hits,
            tt_stores,
            ordering,
            use_tt,
            stable_bounds,
            str(limit),
        )


def solve_endgame_rows(
    rows: ai_engine.BoardRows,
    color: str,
    *,
    use_tt: bool = True,
    ordering: OrderingName = 'parity-mobility',
    stable_bounds: bool = False,
    collect_root_values: bool = False,
    max_nodes: int | None = None,
    deadline_ns: int | None = None,
    clock: Clock | None = None,
    check_interval: int = 256,
) -> EndgameResult:
    """行形式の盤面を受け取り、Bitboardへ変換して完全読みする。"""
    board = BitPosition.from_rows(rows)
    return solve_endgame(
        board,
        color,
        use_tt=use_tt,
        ordering=ordering,
        stable_bounds=stable_bounds,
        collect_root_values=collect_root_values,
        max_nodes=max_nodes,
        deadline_ns=deadline_ns,
        clock=clock,
        check_interval=check_interval,
    )
