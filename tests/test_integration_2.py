"""Integration-2 の終盤完全読み・評価器切替・時間配分条件を検証する。"""

from __future__ import annotations

from functools import lru_cache

import pytest

from harness import referee
from reversi_player import bitboard, timed_search
from reversi_player.endgame_solver import (
    solve_endgame,
    solve_endgame_rows,
    stable_discs_lower_bound,
)
from tools import eval_3_common as common
from tools import integration_2_runtime as runtime
from tools.search_quality import exact_endgame


def _rows(text: str) -> tuple[str, ...]:
    return tuple(text.split())


def test_stable_discs_lower_bound_counts_only_corner_connected_edges() -> None:
    """角から連続する辺の石だけを証明可能な安定石下界に数える。"""
    board = bitboard.BitPosition.from_rows(
        _rows('BBBBBBBB BWWWWWWW BWBWWWWW BWWBWWWW BWWWBWWW BWWWWBWW BWWWWWBW BWWWWWWB')
    )
    black, white = stable_discs_lower_bound(board.black, board.white)
    # 上辺8石と左辺の残り6石、右下角の計16石が角から辺へ連続する。白は角がない。
    assert black == 16
    assert white == 0


def test_stable_bound_is_lower_for_both_colors() -> None:
    """安定石下界は終局石数以下であり、過大評価しない。"""
    board = bitboard.BitPosition.from_rows(
        _rows('BBBBBBBB BWWWWWWB BWBBBBWB BWBWWBWB BWBWWBWB BWBBBBWB BWWWWWWB BBBBBBBB')
    )
    black, white = stable_discs_lower_bound(board.black, board.white)
    assert black + white <= 64
    assert black >= 4
    assert white == 0


@lru_cache(maxsize=1)
def _validation_positions() -> tuple[common.CandidatePosition, ...]:
    validation, _excluded = common.load_validation(400)
    return tuple(validation)


def _endgame_positions() -> list[bitboard.BitPosition]:
    positions = []
    for item in _validation_positions():
        board = item.example.board
        if 64 - (board.black | board.white).bit_count() <= 8:
            positions.append(board)
        if len(positions) == 3:
            break
    assert len(positions) == 3
    return positions


@pytest.mark.parametrize('ordering', ['static', 'mobility', 'parity-mobility'])
def test_endgame_solver_matches_existing_oracle(ordering: str) -> None:
    """終盤ソルバは既存oracleと全root手値・石差・最善手集合で一致する。"""
    for board in _endgame_positions():
        rows = board.to_rows()
        oracle = exact_endgame(rows, 'B', max_empties=8)
        result = solve_endgame(
            board,
            'B',
            use_tt=True,
            ordering=ordering,
            stable_bounds=True,
            collect_root_values=True,
        )
        assert result.completed
        assert result.margin == oracle['margin']
        assert result.root_move_values == oracle['move_values']
        assert result.wdl == ('W' if result.margin > 0 else 'L' if result.margin < 0 else 'D')
        assert set(result.optimal_moves).issubset(set(oracle['optimal_moves']))
        assert set(result.optimal_moves) == {
            move for move, value in oracle['move_values'].items() if value == oracle['margin']
        }


@pytest.mark.parametrize('use_tt', [False, True])
def test_endgame_solver_best_move_matches_oracle(use_tt: bool) -> None:
    """終端石差と最善手がTTの有無・安定石境界で変わらない。"""
    for board in _endgame_positions():
        oracle = exact_endgame(board.to_rows(), 'B', max_empties=8)
        result = solve_endgame(
            board,
            'B',
            use_tt=use_tt,
            ordering='parity-mobility',
            stable_bounds=True,
            collect_root_values=False,
        )
        assert result.completed
        assert result.margin == oracle['margin']
        assert result.best_move is not None
        key = f'{result.best_move[0]} {result.best_move[1]}'
        assert key in oracle['optimal_moves']
        assert result.optimal_moves == (key,)


def test_endgame_solver_rows_matches_board() -> None:
    """行形式入口はBitboard入口と同じ結果を返す。"""
    board = _endgame_positions()[0]
    direct = solve_endgame(board, 'B', ordering='parity-mobility', stable_bounds=True)
    rows = solve_endgame_rows(board.to_rows(), 'B', ordering='parity-mobility', stable_bounds=True)
    assert rows.completed and direct.completed
    assert rows.margin == direct.margin
    assert rows.best_move == direct.best_move


def test_endgame_solver_incomplete_hides_partial_result() -> None:
    """ノード上限で未完了なら最善手と石差を返さず、部分値を公開しない。"""
    board = _endgame_positions()[0]
    result = solve_endgame(board, 'B', max_nodes=1, collect_root_values=True)
    assert not result.completed
    assert result.best_move is None
    assert result.margin is None
    assert result.wdl is None
    assert result.root_move_values == {}
    assert result.optimal_moves == ()
    assert result.reason == 'node_limit'


def _candidate(
    evaluator_id: str,
    value: float,
) -> common.CandidateEvaluator:
    def leaf(_board: bitboard.BitPosition, _turn: str) -> float:
        return value

    def masked(_board: bitboard.BitPosition, _turn: str, _mask: int) -> float:
        return value

    def stone(_board: bitboard.BitPosition, _turn: str) -> float:
        return value * 64.0

    return common.CandidateEvaluator(evaluator_id, leaf, masked, stone, 0, 0, (), None, '')


def _board_with_stones(stones: int) -> bitboard.BitPosition:
    black = (1 << stones) - 1
    return bitboard.BitPosition(black, 0)


def test_switch_controller_leaf_mode_uses_leaf_occupancy() -> None:
    """葉切替は各葉の占有石数で成分を選び、境界の前後で切り替わる。"""
    first = _candidate('first', 0.1)
    second = _candidate('second', 0.9)
    controller = runtime.SwitchController([first, second], [45], 'leaf')
    assert controller.chosen(45) == 0
    assert controller.chosen(46) == 1
    board45 = _board_with_stones(45)
    board46 = _board_with_stones(46)
    assert controller.leaf(board45, 'B') == 0.1
    assert controller.leaf(board46, 'B') == 0.9
    assert controller.masked(board45, 'B', 0) == 0.1
    assert controller.masked(board46, 'B', 0) == 0.9


def test_switch_controller_root_mode_pins_component_for_all_leaves() -> None:
    """根固定は根の占有石数だけで成分を決め、探索中の葉で変更しない。"""
    first = _candidate('first', 0.1)
    second = _candidate('second', 0.9)
    controller = runtime.SwitchController([first, second], [45], 'leaf')
    root_controller = runtime.SwitchController([first, second], [45], 'root')
    root_controller.select_root(_board_with_stones(46))
    assert root_controller.component_for(_board_with_stones(10)) is second
    assert root_controller.component_for(_board_with_stones(60)) is second
    assert controller.component_for(_board_with_stones(10)) is first
    assert controller.component_for(_board_with_stones(54)) is second
    assert controller.chosen(45) == 0
    assert controller.chosen(46) == 1


def test_switch_controller_rejects_invalid_bounds() -> None:
    """重複・逆順・成分数不一致の境界を拒否する。"""
    first = _candidate('first', 0.1)
    second = _candidate('second', 0.9)
    third = _candidate('third', 0.5)
    with pytest.raises(ValueError, match='invalid_switch_bounds'):
        runtime.SwitchController([first, second], [45, 45], 'leaf')
    with pytest.raises(ValueError, match='invalid_switch_bounds'):
        runtime.SwitchController([first, second], [53, 45], 'leaf')
    with pytest.raises(ValueError, match='invalid_switch_bounds'):
        runtime.SwitchController([first, second, third], [45], 'leaf')
    with pytest.raises(ValueError, match='invalid_switch_mode'):
        runtime.SwitchController([first, second], [45], 'invalid')


def test_search_position_endgame_fallback_keeps_legal_move() -> None:
    """終盤完全読みが未完了なら部分値を採用せず通常探索の合法手へ戻る。"""
    board = next(
        item.example.board
        for item in _validation_positions()
        if 64 - (item.example.board.black | item.example.board.white).bit_count() <= 8
        and solve_endgame(item.example.board, 'B').nodes > 300
    )
    rows = board.to_rows()
    moves = tuple(referee.legal_moves(rows, 'B'))
    evaluator = _candidate('dummy', 0.0)
    policy = timed_search.ResponsePolicy(target_ns=7_000_000_000, max_depth=2)

    endgame = runtime.EndgameConfig(
        threshold=8,
        use_tt=True,
        ordering='parity-mobility',
        stable_bounds=True,
        budget_ns=1,
    )
    outcome = runtime.search_position(
        rows,
        'B',
        moves,
        evaluator,
        controller=None,
        policy=policy,
        limit_ns=None,
        tt=common.TT_OFF,
        tt_stats=None,
        move_ordering='static',
        endgame=endgame,
        command_received_ns=0,
        clock=lambda: 1_000_000_000_000,
    )
    assert outcome.endgame_attempted
    assert not outcome.endgame_completed
    assert outcome.endgame_reason == 'time_limit'
    assert outcome.result.move in moves
    assert outcome.result.value is None


def test_endgame_timeout_preserves_completed_normal_search(monkeypatch) -> None:
    """完全読みと再探索の中断時、先に完了した探索手と評価値を保持する。"""
    board = next(
        item.example.board
        for item in _validation_positions()
        if 64 - (item.example.board.black | item.example.board.white).bit_count() <= 8
        and len(referee.legal_moves(item.example.board.to_rows(), 'B')) >= 2
    )
    rows = board.to_rows()
    moves = tuple(referee.legal_moves(rows, 'B'))
    events = []

    def search(*args, **kwargs):
        events.append(('normal', kwargs['policy'].max_depth, kwargs['command_received_ns']))
        if len(events) == 1:
            return timed_search.TimedResult(
                moves[1], 42.0, 1, 1, 10, 8, 0, 0, 'max_depth_completed', 600, None
            )
        return timed_search.TimedResult(moves[0], None, 0, 1, 2, 1, 0, 0, 'time_limit', 600, 600)

    def incomplete(*args, **kwargs):
        events.append(('solver', kwargs['deadline_ns']))
        return runtime.EndgameResult(
            False, None, None, None, {}, (), 5, 2, 0, 0, 0, 'static', False, False, 'time_limit'
        )

    monkeypatch.setattr(runtime, 'solve_endgame', incomplete)
    outcome = runtime.search_position(
        rows,
        'B',
        moves,
        _candidate('dummy', 0.0),
        controller=None,
        policy=timed_search.ResponsePolicy(max_depth=2),
        limit_ns=None,
        tt=common.TT_OFF,
        tt_stats=None,
        move_ordering='static',
        endgame=runtime.EndgameConfig(threshold=8, ordering='static', budget_ns=100),
        command_received_ns=0,
        clock=lambda: 0,
        search_fn=search,
    )
    assert events == [('normal', 1, 0), ('solver', 100), ('normal', 2, 0)]
    assert outcome.endgame_attempted and not outcome.endgame_completed
    assert outcome.result.move == moves[1]
    assert outcome.result.value == 42.0
    assert outcome.result.completed_depth == 1
    assert outcome.result.nodes == 12


def test_endgame_normal_search_keeps_original_budget(monkeypatch) -> None:
    """先行探索と完全読みに使った時間を再探索の予算から差し引く。"""
    board = next(
        item.example.board
        for item in _validation_positions()
        if 64 - (item.example.board.black | item.example.board.white).bit_count() <= 8
        and referee.legal_moves(item.example.board.to_rows(), 'B')
    )
    rows = board.to_rows()
    moves = tuple(referee.legal_moves(rows, 'B'))
    current = [0]
    budgets = []

    def search(*args, **kwargs):
        budgets.append(kwargs['limit_ns'])
        current[0] += 100_000_000
        return timed_search.TimedResult(
            moves[0], 1.0, 1, 1, 1, 1, 0, 0, 'max_depth_completed', 0, None
        )

    def incomplete(*args, **kwargs):
        current[0] += 2_000_000_000
        return runtime.EndgameResult(
            False, None, None, None, {}, (), 5, 2, 0, 0, 0, 'static', False, False, 'time_limit'
        )

    monkeypatch.setattr(runtime, 'solve_endgame', incomplete)
    runtime.search_position(
        rows,
        'B',
        moves,
        _candidate('dummy', 0.0),
        controller=None,
        policy=timed_search.ResponsePolicy(max_depth=2),
        limit_ns=6_500_000_000,
        tt=common.TT_OFF,
        tt_stats=None,
        move_ordering='static',
        endgame=runtime.EndgameConfig(threshold=8, ordering='static', budget_ns=2_000_000_000),
        command_received_ns=0,
        clock=lambda: current[0],
        search_fn=search,
    )
    assert budgets == [6_500_000_000, 4_075_000_000]


def _single_move_rows() -> tuple[tuple[str, ...], str]:
    """黒の合法手が1つだけになる固定盤面を返す。"""
    rows = ('BWEEEEEE',) + ('EEEEEEEE',) * 7
    assert referee.legal_moves(rows, 'B') == [(2, 0)]
    return rows, 'B'


def test_single_move_fast_returns_legal_move_without_search() -> None:
    """合法手1つの高速経路は探索せず唯一の合法手を返す。"""
    rows, color = _single_move_rows()
    board = bitboard.BitPosition.from_rows(rows)
    legal = board.legal_moves(color)
    assert len(legal) == 1
    result = timed_search.search_iterative(
        rows,
        color,
        legal,
        lambda b, c: tuple(referee.legal_moves(b, c)),
        referee.apply_move,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.ResponsePolicy(max_depth=4),
        board_backend='bitboard',
        bitboard_evaluator=lambda _board, _turn: 0.0,
        single_move_fast=True,
    )
    assert result.move == legal[0]
    assert result.stop_reason == 'single_legal_move'
    assert result.nodes == 0
    assert result.completed_depth == 0


@pytest.mark.parametrize('factor', [0.0, -1.0, float('nan'), float('inf'), True])
def test_predictive_factor_rejects_invalid_values(factor: float) -> None:
    """予測時間配分係数は正の有限数だけを受理する。"""
    rows = ('EEEEEEEE',) * 8
    with pytest.raises(ValueError, match='invalid_search_order_or_clock'):
        timed_search.search_iterative(
            rows,
            'B',
            (),
            lambda b, c: tuple(referee.legal_moves(b, c)),
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: 0,
            policy=timed_search.ResponsePolicy(max_depth=2),
            predictive_factor=factor,
        )


def test_stage_g_runs_registered_serial_conditions(monkeypatch, tmp_path) -> None:
    """主比較と補助比較を登録順に実行し、各条件の結果を集約する。"""
    from tools import integration_2, integration_2_games

    calls = []
    monkeypatch.setattr(
        integration_2_games,
        '_run_condition',
        lambda root, mode, time_mode, pairs: calls.append((root, mode, time_mode, pairs)),
    )
    monkeypatch.setattr(
        integration_2_games, '_write_combined_summary', lambda root: calls.append(root)
    )
    integration_2._stage_g(tmp_path)
    assert calls == [
        (tmp_path, 'main', '6.5s', 20),
        tmp_path,
        (tmp_path, 'main', '9.0s', 20),
        tmp_path,
        (tmp_path, 'aux', '6.5s', 8),
        tmp_path,
        (tmp_path, 'aux', '9.0s', 8),
        tmp_path,
    ]
