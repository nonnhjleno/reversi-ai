"""D7・D8と時間優先型を独立Minimaxおよび制御時計で検証する。"""

import random

import pytest

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from reversi_player import reversi, search_trace
from tests.test_ai_phase4 import CASES
from tests.test_ai_phase8 import _oracle


def _late_position():
    """参照Minimaxで全幅を調べられる、空き8マスの到達局面を返す。"""
    rng = random.Random(9125)
    rows, turn = referee.INITIAL_ROWS, 'B'
    for _ in range(60):
        if sum(row.count('E') for row in rows) == 8:
            assert len(referee.legal_moves(rows, turn)) > 1
            return rows, turn
        moves = referee.legal_moves(rows, turn)
        if moves:
            rows = referee.apply_move(rows, turn, rng.choice(moves))
        turn = 'W' if turn == 'B' else 'B'
    raise AssertionError('fixture did not reach eight empty squares')


_EVALUATE = manual_evaluation.evaluator('manual-mobility')


def test_unconfigured_player_uses_candidate_c_profile(monkeypatch):
    """提出用ソースの通常起動既定をCandidate-C正式評価設定と一致させる。"""
    names = (
        'REVERSI_EVAL_CONFIG',
        search_trace.MODEL_ENV,
        timed_search.SEARCH_DEPTH_ENV,
        timed_search.RESEARCH_DEPTH_ENV,
        ai_engine.TT_CAPACITY_ENV,
        timed_search.MOVE_ORDERING_ENV,
        timed_search.BOARD_BACKEND_ENV,
        search_trace.NTUPLE_BACKEND_ENV,
        search_trace.MANUAL_EVALUATION_ENV,
        'REVERSI_PHASE11_MODEL',
        'REVERSI_PHASE11_MODEL_SHA256',
    )
    for name in names:
        monkeypatch.delenv(name, raising=False)

    observed = {}
    evaluator = object()

    class Controller:
        def __init__(self, *_args, **kwargs):
            observed.update(kwargs)
            observed['policy'] = _args[2]
            self.select = lambda *_: None

        def begin(self, _received):
            return None

    monkeypatch.setattr(search_trace, 'load', lambda *_args: None)
    monkeypatch.setattr(
        search_trace,
        'direct_evaluator',
        lambda *args, **kwargs: observed.update(evaluator_args=(args, kwargs)) or evaluator,
    )
    monkeypatch.setattr(timed_search, 'TimedSelector', Controller)
    monkeypatch.setattr(reversi, 'Board', lambda **_kwargs: object())

    def end_input():
        raise EOFError

    monkeypatch.setattr('builtins.input', end_input)
    reversi.main()

    assert observed['policy'].research_depth == 'time'
    assert observed['limit_ns'] == timed_search.MAX_TIME_BUDGET_NS
    assert observed['move_ordering'] == 'adap-d3-ekh-m1'
    assert observed['board_backend'] == 'bitboard'
    assert observed['tt_capacity'] == 0
    assert observed['bitboard_evaluator'] is evaluator
    assert observed['evaluator_args'][1]['manual'] == 'manual-mobility'


def _search(rows, turn, research_depth, iterations, clock=lambda: 0):
    """本体Bitboard探索を任意の単調時計で起動する。"""
    return timed_search.search_iterative(
        rows,
        turn,
        tuple(referee.legal_moves(rows, turn)),
        lambda board, color: tuple(referee.legal_moves(board, color)),
        referee.apply_move,
        command_received_ns=0,
        clock=clock,
        policy=timed_search.ResponsePolicy(
            target_ns=100, new_depth_margin_ns=10, stop_margin_ns=5, research_depth=research_depth
        ),
        board_backend='bitboard',
        bitboard_evaluator=_EVALUATE,
        iterations=iterations,
    )


@pytest.mark.parametrize('depth', [7, 8, 'time'])
@pytest.mark.parametrize('turn', ['B', 'W'])
def test_research_depth_matches_independent_minimax(depth, turn):
    """両色の根から評価視点・終局値・パスと同点時の着手順を照合する。"""
    rows, _ = _late_position()
    legal = referee.legal_moves(rows, turn)
    assert legal
    assert list(bitboard.BitPosition.from_rows(rows).legal_moves(turn)) == legal
    expected, move = _oracle(
        rows,
        turn,
        8 if depth == 'time' else depth,
        lambda board, color: _EVALUATE(bitboard.BitPosition.from_rows(board), color),
    )
    steps = []
    result = _search(rows, turn, depth, steps)
    assert (result.value, result.move) == (expected if turn == 'B' else -expected, move)
    assert all(step.completed for step in steps)
    assert result.passes > 0
    if depth == 'time':
        assert result.completed_depth <= 8
        assert result.stop_reason == 'terminal_depth_completed'
    else:
        assert result.completed_depth == depth


@pytest.mark.parametrize(
    'mode,completed,cutoff',
    [
        (mode, depth, cutoff)
        for mode in (7, 8, 'time')
        for depth, cutoff in ((0, 95), (6, 90), (6, 95))
    ]
    + [(8, 7, 95), ('time', 7, 95)],
)
def test_research_depth_deadline_keeps_last_completed_iteration(mode, completed, cutoff):
    """開始前とD1・D7・D8の途中で停止し、暫定手と最後の完了結果を照合する。"""
    rows, turn = _late_position()
    steps = []
    ticks = 0

    def clock():
        """指定反復の入口か、途中の数ノードを通過した時点で時刻を進める。"""
        nonlocal ticks
        if len(steps) < completed:
            return 0
        ticks += 1
        return cutoff if cutoff == 90 or ticks >= 30 else 0

    reference = _search(rows, turn, 6 if completed != 7 else 7, [])
    result = _search(rows, turn, mode, steps, clock)
    assert result.move in referee.legal_moves(rows, turn)
    assert result.completed_depth == completed
    if completed:
        assert (result.move, result.value) == (reference.move, reference.value)
    else:
        assert result.value is None
    assert result.stop_reason == ('new_depth_deadline' if cutoff == 90 else 'time_limit')
    if cutoff == 95:
        assert result.max_depth_started == completed + 1
        assert not steps[-1].completed
        assert steps[-1].move is steps[-1].value is None
    else:
        assert result.max_depth_started == completed


def test_time_priority_stops_when_one_move_proves_terminal_value():
    """空きマスが残っていても全枝が終局値で確定した時点で反復を終える。"""
    rows = ('BWEEEEEE',) + ('EEEEEEEE',) * 7
    result = _search(rows, 'B', 'time', [])
    assert (result.move, result.value) == ((2, 0), 1003)
    assert result.completed_depth == 1
    assert result.stop_reason == 'terminal_depth_completed'


@pytest.mark.parametrize('label', ['pass', 'terminal_with_empty'])
def test_time_priority_no_legal_move_avoids_search(label):
    """パスと終局では根に合法手がなく、反復を開始しない。"""
    case = CASES[label]
    steps = []
    answer = _search(tuple(case['rows']), case['color'], 'time', steps)
    assert answer.move is answer.value is None
    assert not steps and answer.completed_depth == answer.nodes == 0
    assert answer.stop_reason == 'no_legal_move'
