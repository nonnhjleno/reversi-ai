"""Integration-2 の評価器切替・終盤完全読み・時間配分を共有する実行部品。

探索ランナーと対局ラッパーが同じ評価器選択・探索条件を使うため、
ここに候補の構築、通常探索と終盤完全読み、未完了時のフォールバックを集約する。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import time
from typing import Any, cast

from harness import referee
from reversi_player import ai_engine, timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.endgame_solver import EndgameResult, solve_endgame
from tools import eval_3_common as common

Clock = Callable[[], int]


class SwitchController:
    """根固定または葉切替で評価器成分を選ぶ制御器。

    `mode='leaf'` は評価する盤面の占有石数で成分を選ぶ。`mode='root'` は
    `select_root` で固定した根の占有石数だけを使い、探索中の葉では変えない。
    境界 `bounds[i]` 以下で成分 `i`、最後の境界を超えると最後の成分を使う。
    """

    def __init__(
        self,
        components: Sequence[common.CandidateEvaluator],
        bounds: Sequence[int],
        mode: str,
    ) -> None:
        if mode not in ('leaf', 'root'):
            raise ValueError('invalid_switch_mode')
        if not components or len(bounds) != len(components) - 1:
            raise ValueError('invalid_switch_bounds')
        if any(type(bound) is not int or not 0 <= bound <= 64 for bound in bounds):
            raise ValueError('invalid_switch_bounds')
        if any(left >= right for left, right in zip(bounds, bounds[1:])):
            raise ValueError('invalid_switch_bounds')
        self.components = tuple(components)
        self.bounds = tuple(int(bound) for bound in bounds)
        self.mode = mode
        self.active = 0

    def chosen(self, stones: int) -> int:
        """占有石数に対応する成分番号を返す。"""
        index = 0
        while index < len(self.bounds) and stones > self.bounds[index]:
            index += 1
        return index

    def select_root(self, board: BitPosition) -> None:
        """根固定方式の選択成分を根の占有石数で更新する。"""
        if self.mode == 'root':
            self.active = self.chosen((board.black | board.white).bit_count())

    def component_for(self, board: BitPosition) -> common.CandidateEvaluator:
        """この盤面評価に使う成分を返す。"""
        if self.mode == 'root':
            return self.components[self.active]
        stones = (board.black | board.white).bit_count()
        return self.components[self.chosen(stones)]

    def leaf(self, board: BitPosition, turn: str) -> float:
        """選択成分の黒視点正規化葉評価を返す。"""
        return self.component_for(board).leaf(board, turn)

    def masked(self, board: BitPosition, turn: str, move_mask: int) -> float:
        """選択成分の共用マスク付き葉評価を返す。"""
        return self.component_for(board).masked(board, turn, move_mask)

    def stone(self, board: BitPosition, turn: str) -> float:
        """選択成分の黒視点石差尺度評価を返す。"""
        return self.component_for(board).stone(board, turn)


@dataclass(frozen=True)
class EndgameConfig:
    """終盤完全読み事前試行の設定。"""

    threshold: int
    use_tt: bool = True
    ordering: str = 'parity-mobility'
    stable_bounds: bool = True
    budget_ns: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EndgameConfig:
        """辞書から検証済み設定を作る。"""
        threshold = int(data.get('threshold', 0))
        budget_raw = data.get('budget_ns')
        budget = None if budget_raw is None else int(budget_raw)
        if threshold < 0 or threshold > 64:
            raise ValueError('invalid_endgame_threshold')
        if budget is not None and budget <= 0:
            raise ValueError('invalid_endgame_budget')
        ordering = str(data.get('ordering', 'parity-mobility'))
        if ordering not in ('static', 'mobility', 'parity-mobility'):
            raise ValueError('invalid_endgame_ordering')
        return cls(
            threshold=threshold,
            use_tt=bool(data.get('use_tt', True)),
            ordering=ordering,
            stable_bounds=bool(data.get('stable_bounds', True)),
            budget_ns=budget,
        )


@dataclass(frozen=True)
class AllocationConfig:
    """反復深化の予測停止と合法手1つの高速経路。"""

    predictive_factor: float | None = None
    single_move_fast: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AllocationConfig:
        """辞書から時間配分設定を作る。"""
        if not data:
            return cls()
        raw_factor = data.get('predictive_factor')
        factor = None if raw_factor is None else float(raw_factor)
        if factor is not None and (not factor > 0 or not factor < 1e6):
            raise ValueError('invalid_predictive_factor')
        return cls(
            predictive_factor=factor,
            single_move_fast=bool(data.get('single_move_fast', False)),
        )


@dataclass(frozen=True)
class SearchOutcome:
    """1回の探索結果と終盤試行の統計。"""

    result: timed_search.TimedResult
    elapsed_ns: int
    endgame_attempted: bool
    endgame_completed: bool
    endgame_nodes: int
    endgame_reason: str | None
    endgame_margin: int | None
    endgame_elapsed_ns: int
    endgame_tt_hits: int
    endgame_tt_stores: int


def switch_evaluator(
    bundle: common.ModelBundle,
    spec: dict[str, Any],
) -> tuple[common.CandidateEvaluator, SwitchController]:
    """候補仕様から切替評価器と制御器を作る。"""
    candidate_id = str(spec['id'])
    mode = str(spec['mode'])
    names = [str(name) for name in cast(Sequence[str], spec['components'])]
    bounds = [int(value) for value in cast(Sequence[int], spec['bounds'])]
    components = [bundle.evaluator(name) for name in names]
    controller = SwitchController(components, bounds, mode)
    table_bytes = sum(component.table_bytes for component in components)
    model_size = sum(component.model_size_bytes for component in components)
    sources = tuple(sorted({source for c in components for source in c.source_models}))
    descriptor = common.canonical_digest(
        {'kind': f'switch_{mode}', 'components': names, 'bounds': bounds}
    )
    evaluator = common.CandidateEvaluator(
        candidate_id,
        controller.leaf,
        controller.masked,
        controller.stone,
        table_bytes,
        model_size,
        sources,
        descriptor,
        f'{mode} switch components={names} bounds={bounds}',
    )
    return evaluator, controller


def build_candidate(
    bundle: common.ModelBundle,
    spec: str | dict[str, Any],
) -> tuple[common.CandidateEvaluator, SwitchController | None]:
    """標準候補IDまたは切替仕様から評価器を返す。"""
    if isinstance(spec, str):
        return bundle.evaluator(spec), None
    if not isinstance(spec, dict) or 'components' not in spec:
        raise ValueError('invalid_candidate_spec')
    evaluator, controller = switch_evaluator(bundle, spec)
    return evaluator, controller


def _legal_rows(rows: ai_engine.BoardRows, turn: str) -> ai_engine.LegalMoves:
    """行形式盤面の合法手を返す。"""
    return tuple(referee.legal_moves(rows, turn))


def _apply_rows(rows: ai_engine.BoardRows, turn: str, move: ai_engine.Move) -> ai_engine.BoardRows:
    """行形式盤面へ着手した盤面を返す。"""
    return tuple(referee.apply_move(rows, turn, move))


def search_position(
    rows: ai_engine.BoardRows,
    color: str,
    moves: ai_engine.LegalMoves,
    evaluator: common.CandidateEvaluator,
    *,
    controller: SwitchController | None,
    policy: timed_search.ResponsePolicy,
    limit_ns: int | None,
    tt: common.TTParameters,
    tt_stats: ai_engine.TTDiagnostics | None,
    move_ordering: str,
    endgame: EndgameConfig | None = None,
    allocation: AllocationConfig | None = None,
    command_received_ns: int | None = None,
    clock: Clock | None = None,
    search_fn: Callable[..., timed_search.TimedResult] | None = None,
    root_preferred_moves: Sequence[ai_engine.Move] = (),
) -> SearchOutcome:
    """終盤では通常探索の結果を先に確保してから完全読みを試す。

    完全読みが未完了なら残時間で通常探索を続け、完了済みの浅い探索結果を
    失わない。全探索は元の `command_received_ns` の期限を共有する。
    `root_preferred_moves` は通常探索の根順だけを優先し、終盤完全読みの
    証明結果や通常探索の選択基準は変更しない。
    """
    now = clock if clock is not None else time.perf_counter_ns
    started_ns = now() if command_received_ns is None else command_received_ns
    if controller is not None and controller.mode == 'root':
        controller.select_root(BitPosition.from_rows(rows))
    alloc = allocation if allocation is not None else AllocationConfig()
    search_impl = search_fn if search_fn is not None else timed_search.search_iterative

    def normal_search(search_policy: timed_search.ResponsePolicy) -> timed_search.TimedResult:
        """先行処理を含めた残予算で通常探索を実行する。"""
        remaining = limit_ns
        if limit_ns is not None and preliminary is not None:
            reserve = max(100_000, min(120_000_000, limit_ns * 4 // 5), limit_ns // 20)
            remaining = max(
                timed_search.MIN_TIME_BUDGET_NS,
                limit_ns - max(0, now() - started_ns) - reserve,
            )
        return search_impl(
            rows,
            color,
            moves,
            _legal_rows,
            _apply_rows,
            command_received_ns=started_ns,
            policy=search_policy,
            limit_ns=remaining,
            clock=now,
            move_ordering=move_ordering,
            board_backend='bitboard',
            bitboard_evaluator=evaluator.leaf,
            speed_options=common.S5_EVAL_OPTIONS,
            masked_bitboard_evaluator=evaluator.masked,
            tt_stats=tt_stats,
            predictive_factor=alloc.predictive_factor,
            single_move_fast=alloc.single_move_fast,
            root_preferred_moves=tuple(root_preferred_moves),
            **tt.kwargs(),
        )

    preliminary: timed_search.TimedResult | None = None
    attempted = False
    solved: EndgameResult | None = None
    solver_elapsed_ns = 0
    endgame_reason: str | None = None
    if endgame is not None and endgame.threshold > 0:
        board = BitPosition.from_rows(rows)
        empties = 64 - (board.black | board.white).bit_count()
        if empties <= endgame.threshold:
            preliminary = normal_search(replace(policy, max_depth=1, research_depth=None))
            attempted = True
            normal_stop = started_ns + policy.target_ns - policy.stop_margin_ns
            if limit_ns is not None:
                reserve = max(100_000, min(120_000_000, limit_ns * 4 // 5), limit_ns // 20)
                normal_stop = min(normal_stop, started_ns + limit_ns - reserve)
            solver_deadline = normal_stop
            if endgame.budget_ns is not None:
                solver_deadline = min(solver_deadline, now() + endgame.budget_ns)
            solver_started = now()
            solved = solve_endgame(
                board,
                color,
                use_tt=endgame.use_tt,
                ordering=cast(Any, endgame.ordering),
                stable_bounds=endgame.stable_bounds,
                collect_root_values=False,
                deadline_ns=solver_deadline,
                clock=now,
            )
            solver_elapsed_ns = now() - solver_started
            endgame_reason = solved.reason
            if solved.completed and solved.margin is not None:
                value = ai_engine._terminal_score(solved.margin)
                result = timed_search.TimedResult(
                    solved.best_move,
                    value,
                    empties,
                    empties,
                    preliminary.nodes + solved.nodes,
                    preliminary.leaves + solved.leaves,
                    preliminary.passes,
                    preliminary.cutoffs + solved.cutoffs,
                    'endgame_exact_completed',
                    solver_deadline,
                    None,
                )
                return SearchOutcome(
                    result,
                    now() - started_ns,
                    True,
                    True,
                    solved.nodes,
                    endgame_reason,
                    solved.margin,
                    solver_elapsed_ns,
                    solved.tt_hits,
                    solved.tt_stores,
                )
    deadline = started_ns + policy.target_ns - policy.stop_margin_ns
    if limit_ns is not None:
        reserve = max(100_000, min(120_000_000, limit_ns * 4 // 5), limit_ns // 20)
        deadline = min(deadline, started_ns + limit_ns - reserve)
    if preliminary is not None and now() >= deadline:
        result = preliminary
    else:
        result = normal_search(policy)
    if preliminary is not None and result is not preliminary:
        chosen = preliminary if result.completed_depth < preliminary.completed_depth else result
        result = replace(
            chosen,
            max_depth_started=max(preliminary.max_depth_started, result.max_depth_started),
            nodes=preliminary.nodes + result.nodes,
            leaves=preliminary.leaves + result.leaves,
            passes=preliminary.passes + result.passes,
            cutoffs=preliminary.cutoffs + result.cutoffs,
            stop_reason=result.stop_reason,
            stop_deadline_ns=result.stop_deadline_ns,
            stop_requested_ns=result.stop_requested_ns,
        )
    return SearchOutcome(
        result,
        now() - started_ns,
        attempted,
        False,
        solved.nodes if solved is not None else 0,
        endgame_reason,
        solved.margin if solved is not None and solved.completed else None,
        solver_elapsed_ns,
        solved.tt_hits if solved is not None else 0,
        solved.tt_stores if solved is not None else 0,
    )
