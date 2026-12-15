"""Manual MTの固定深度・時間別探索品質を再現可能に測る。"""

from __future__ import annotations

from dataclasses import asdict
from functools import lru_cache
import time
from typing import TypedDict

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search


class RootValue(TypedDict):
    """合法手ごとの固定深度値。D8も推定値で、完全読み値とは区別する。"""

    move: tuple[int, int]
    values: dict[str, float | None]
    completion: dict[str, bool]
    nodes: dict[str, int]
    leaves: dict[str, int]
    elapsed_ns: dict[str, int]


class ExactResult(TypedDict):
    """終局石差を独立refereeの規則で完全読みした結果。"""

    move_values: dict[str, int]
    optimal_moves: list[str]
    margin: int
    wdl: str
    nodes: int
    elapsed_ns: int
    status: str


class ExactSearchLimit(RuntimeError):
    """完全読みが事前登録済みのノード数または時間上限へ到達した。"""


def _other(color: str) -> str:
    """B/Wの手番を反転する。"""
    if color == 'B':
        return 'W'
    if color == 'W':
        return 'B'
    raise ValueError('invalid_color')


def _legal(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """Reference・search間で共有するBitboard合法手列挙を行う。"""
    return bitboard.BitPosition.from_rows(rows).legal_moves(color)


def _apply(
    rows: ai_engine.BoardRows,
    color: str,
    move: ai_engine.Move,
) -> ai_engine.BoardRows:
    """独立refereeを盤面更新の基準として使う。"""
    return referee.apply_move(rows, color, move)


def _policy(research_depth: int) -> timed_search.ResponsePolicy:
    """Reference探索用の外部期限付きpolicyを作る。"""
    return timed_search.ResponsePolicy(
        target_ns=9_500_000_000,
        new_depth_margin_ns=200_000_000,
        stop_margin_ns=100_000_000,
        max_depth=6,
        research_depth=max(6, research_depth),
    )


def fixed_root_values(
    rows: ai_engine.BoardRows,
    color: str,
    *,
    max_depth: int = 8,
) -> list[RootValue]:
    """各合法手を単独の全幅rootとして探索し、完了した深度別値を得る。

    単一root手の探索なので各着手は独立した全幅窓を持つ。Alpha-Betaの
    fail-low上限・fail-high下限を確定値として記録しない。未完了深度はNone。
    """
    if type(max_depth) is not int or not 1 <= max_depth <= 8:
        raise ValueError('unsupported_reference_depth')
    ai_engine.validate_position(rows, color)
    root_moves = _legal(rows, color)
    evaluator = manual_evaluation.evaluator('manual-mobility')
    result: list[RootValue] = []
    for move in root_moves:
        iterations: list[timed_search.Iteration] = []
        answer = timed_search.search_iterative(
            rows,
            color,
            (move,),
            _legal,
            _apply,
            command_received_ns=time.perf_counter_ns(),
            policy=_policy(max_depth),
            ordered=True,
            tt_capacity=0,
            iterations=iterations,
            move_ordering='static',
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
        )
        steps = {step.depth: step for step in iterations}
        result.append(
            {
                'move': move,
                'values': {
                    str(depth): steps[depth].value
                    if depth in steps and steps[depth].completed
                    else None
                    for depth in range(1, max_depth + 1)
                },
                'completion': {
                    str(depth): depth in steps and steps[depth].completed
                    for depth in range(1, max_depth + 1)
                },
                'nodes': {
                    str(depth): steps[depth].nodes if depth in steps else 0
                    for depth in range(1, max_depth + 1)
                },
                'leaves': {
                    str(depth): steps[depth].leaves if depth in steps else 0
                    for depth in range(1, max_depth + 1)
                },
                'elapsed_ns': {
                    str(depth): steps[depth].elapsed_ns if depth in steps else 0
                    for depth in range(1, max_depth + 1)
                },
            }
        )
        if answer.stop_reason not in ('max_depth_completed', 'time_limit', 'new_depth_deadline'):
            raise RuntimeError('unexpected_reference_stop:' + answer.stop_reason)
    return result


def timed_move(
    rows: ai_engine.BoardRows,
    color: str,
    seconds: float,
) -> dict[str, object]:
    """同じMT探索で単独時間予算の1着手を測る。"""
    if seconds not in (0.5, 2.0, 6.5):
        raise ValueError('unsupported_time_budget')
    ai_engine.validate_position(rows, color)
    root_moves = _legal(rows, color)
    if not root_moves:
        return {
            'move': None,
            'value': None,
            'completed_depth': 0,
            'max_depth_started': 0,
            'nodes': 0,
            'leaves': 0,
            'passes': 0,
            'cutoffs': 0,
            'stop_reason': 'no_legal_move',
            'elapsed_ns': 0,
            'iterations': [],
        }
    iterations: list[timed_search.Iteration] = []
    start = time.perf_counter_ns()
    answer = timed_search.search_iterative(
        rows,
        color,
        root_moves,
        _legal,
        _apply,
        command_received_ns=start,
        policy=timed_search.load_policy(research_depth='time'),
        limit_ns=None if seconds == 6.5 else int(seconds * 1_000_000_000),
        ordered=True,
        tt_capacity=0,
        iterations=iterations,
        move_ordering='static',
        board_backend='bitboard',
        bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
    )
    return {
        'move': answer.move,
        'value': answer.value,
        'completed_depth': answer.completed_depth,
        'max_depth_started': answer.max_depth_started,
        'nodes': answer.nodes,
        'leaves': answer.leaves,
        'passes': answer.passes,
        'cutoffs': answer.cutoffs,
        'stop_reason': answer.stop_reason,
        'elapsed_ns': time.perf_counter_ns() - start,
        'iterations': [asdict(step) for step in iterations],
    }


def exact_endgame(
    rows: referee.Rows,
    color: str,
    *,
    max_empties: int = 10,
    max_nodes: int = 1_500_000,
    max_seconds: float = 90.0,
) -> ExactResult:
    """終盤を独立refereeの配列盤面だけで完全読みし、着手別石差を返す。"""
    board = tuple(rows)
    ai_engine.validate_position(board, color)
    empties = sum(row.count('E') for row in board)
    if empties > max_empties:
        raise ValueError('endgame_position_exceeds_registered_limit')
    nodes = 0
    started = time.perf_counter_ns()

    def check_limit() -> None:
        """完全読みの資源上限を定期確認する。"""
        if nodes > max_nodes:
            raise ExactSearchLimit('node_limit')
        if nodes % 1024 == 0 and time.perf_counter_ns() - started > int(
            max_seconds * 1_000_000_000
        ):
            raise ExactSearchLimit('time_limit')

    @lru_cache(maxsize=None)
    def solve(position: tuple[str, ...], turn: str) -> int:
        """現在手番側から見た終局石差をAlpha-Betaでなく全探索する。"""
        nonlocal nodes
        nodes += 1
        check_limit()
        legal = referee.legal_moves(position, turn)
        other = _other(turn)
        if not legal:
            if not referee.legal_moves(position, other):
                diff = ''.join(position).count('B') - ''.join(position).count('W')
                return diff if turn == 'B' else -diff
            return -solve(position, other)
        return max(-solve(referee.apply_move(position, turn, move), other) for move in legal)

    legal = referee.legal_moves(board, color)
    if not legal:
        if referee.result(board) == 'NG':
            margin = solve(board, color)
        else:
            diff = ''.join(board).count('B') - ''.join(board).count('W')
            margin = diff if color == 'B' else -diff
        move_values: dict[str, int] = {}
        optimal: list[str] = []
    else:
        move_values = {
            f'{move[0]} {move[1]}': -solve(referee.apply_move(board, color, move), _other(color))
            for move in legal
        }
        margin = max(move_values.values())
        optimal = [move for move, value in move_values.items() if value == margin]
    return {
        'move_values': move_values,
        'optimal_moves': optimal,
        'margin': margin,
        'wdl': 'W' if margin > 0 else 'L' if margin < 0 else 'D',
        'nodes': nodes,
        'elapsed_ns': time.perf_counter_ns() - started,
        'status': 'complete',
    }


def metrics(
    move: tuple[int, int] | None,
    candidate_values: dict[str, float | int | None],
    reference_values: dict[str, float | int | None],
) -> dict[str, object]:
    """候補の順位と別深度の参照値からTop-k・Regret・一致率を算出する。"""
    candidate = {key: value for key, value in candidate_values.items() if value is not None}
    reference = {key: value for key, value in reference_values.items() if value is not None}
    if not candidate or not reference:
        return {
            'status': 'reference_unavailable',
            'selected_value': None,
            'regret': None,
            'best_move_accuracy': None,
            'top_k': None,
        }
    best = max(reference.values())
    best_moves = [key for key, value in reference.items() if value == best]
    selected = None if move is None else f'{move[0]} {move[1]}'
    selected_value = reference.get(selected) if selected is not None else None
    if selected_value is None:
        return {
            'status': 'selected_move_unreferenced',
            'selected_value': None,
            'regret': None,
            'best_move_accuracy': None,
            'top_k': None,
        }
    ranked = sorted(candidate.items(), key=lambda item: (-float(item[1]), item[0]))
    rank = next((index for index, (key, _) in enumerate(ranked, 1) if key in best_moves), None)
    top_k = {}
    for k in (1, 3, 5):
        count = min(k, len(ranked))
        candidates = {key for key, _ in ranked[:count]}
        top_k[str(k)] = {
            'hit': bool(candidates.intersection(best_moves)),
            'recall': len(candidates.intersection(best_moves)) / len(best_moves),
            'effective_k': count,
        }
    return {
        'status': 'scored',
        'selected_value': selected_value,
        'regret': best - selected_value,
        'best_move_accuracy': selected in best_moves,
        'best_reference_move_rank': rank,
        'reference_best_moves': best_moves,
        'top_k': top_k,
        'candidate_scale': 'manual_mobility_heuristic',
        'reference_scale': 'terminal_disc_margin'
        if all(type(v) is int for v in reference.values())
        else 'manual_mobility_heuristic',
    }


def wdl_loss(reference_margin: int, selected_margin: int) -> str | None:
    """完全読みの保証結果から勝敗損失だけを分類する。"""
    reference = 1 if reference_margin > 0 else 0 if reference_margin == 0 else -1
    selected = 1 if selected_margin > 0 else 0 if selected_margin == 0 else -1
    if selected >= reference:
        return None
    return ('win_to_draw' if selected == 0 else 'win_to_loss') if reference == 1 else 'draw_to_loss'
