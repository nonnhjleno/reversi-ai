"""Manual-Cの葉評価、探索同値性と段階選定の回帰を確認する。"""

from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest

from harness import referee
from reversi_player import manual_evaluation, timed_search
from reversi_player.bitboard import BitPosition
from tools.manual_b import Study
from tools.manual_b_backend import staged_table
from tools.manual_b_state import BASELINE, STAGED_DESIGN, Event, Request, reconstruct, weights_id

CONFIG = Path(__file__).resolve().parents[1] / 'benchmark_sets/manual_c/20261211-01.json'


def _positions():
    """独立refereeでパスと終局まで到達可能な局面を作る。"""
    rng = Random(43)
    rows, color = referee.INITIAL_ROWS, 'B'
    while True:
        legal = referee.legal_moves(rows, color)
        yield rows, color, legal
        other = 'W' if color == 'B' else 'B'
        if legal:
            rows = referee.apply_move(rows, color, rng.choice(legal))
        elif not referee.legal_moves(rows, other):
            return
        color = other


def test_boundary_rows_and_fixed_coordinates() -> None:
    design = STAGED_DESIGN
    weights = list(design.baseline)
    assert design.order == (1, 9, 17, 2, 10, 18, 7, 15, 23)
    weights[1], weights[9], weights[17] = 8, 32, 56
    table = staged_table(tuple(weights))
    assert [table[n][0][1] for n in (23, 24, 25, 48, 49, 50)] == [8, 32, 32, 32, 56, 56]
    assert {divisor for _, divisor in table} == {5000}
    weights[16] = 99
    with pytest.raises(ValueError, match='stage weights'):
        staged_table(tuple(weights))
    weights[16], weights[17] = 100, 56.0
    with pytest.raises(ValueError, match='stage weights'):
        staged_table(tuple(weights))


@pytest.mark.parametrize('depth', [3, 5])
def test_w0_search_equivalence_at_each_stage(depth: int) -> None:
    fixed = manual_evaluation.evaluator('manual-mobility')
    staged = manual_evaluation._table_evaluator(staged_table(BASELINE * 3))
    occupied_seen = set()
    for rows, color, legal in _positions():
        board = BitPosition.from_rows(rows)
        occupied = (board.black | board.white).bit_count()
        if occupied not in (23, 24, 25, 48, 49, 50, 63, 64) and len(legal) > 1:
            continue
        occupied_seen.add(occupied)
        assert fixed(board, color) == staged(board, color)
        flipped = BitPosition(board.white, board.black)
        assert staged(board, color) == -staged(flipped, color)
        runs = []
        for evaluation in (fixed, staged):
            steps: list[timed_search.Iteration] = []
            result = timed_search.search_iterative(
                rows,
                color,
                tuple(legal),
                referee.legal_moves,
                referee.apply_move,
                command_received_ns=0,
                clock=lambda: 0,
                policy=timed_search.ResponsePolicy(max_depth=depth),
                board_backend='bitboard',
                bitboard_evaluator=evaluation,
                iterations=steps,
            )
            runs.append((result, steps))
        assert runs[0] == runs[1]
    assert {23, 24, 25, 48, 49, 50} <= occupied_seen


def test_leaf_uses_next_stage_and_terminal_skips_weights() -> None:
    rows, color, legal = next(
        entry for entry in _positions() if sum(r.count('E') for r in entry[0]) == 41
    )
    bundle = list(BASELINE * 3)
    bundle[1], bundle[9] = 8, 56
    table = staged_table(tuple(bundle))
    evaluator = manual_evaluation._table_evaluator(table)
    visited = []

    def at_leaf(board: BitPosition, turn: str) -> float:
        occupied = (board.black | board.white).bit_count()
        value = evaluator(board, turn)
        assert occupied == 24
        assert value == manual_evaluation._weighted(board, tuple(bundle[8:16]))
        visited.append(occupied)
        return value

    timed_search.search_iterative(
        rows,
        color,
        tuple(legal),
        referee.legal_moves,
        referee.apply_move,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.ResponsePolicy(max_depth=1),
        board_backend='bitboard',
        bitboard_evaluator=at_leaf,
    )
    assert visited
    late_rows, late_color, late_legal = next(
        entry for entry in _positions() if sum(r.count('E') for r in entry[0]) == 1 and entry[2]
    )
    with patch.object(manual_evaluation, '_weighted', side_effect=AssertionError('terminal leaf')):
        result = timed_search.search_iterative(
            late_rows,
            late_color,
            tuple(late_legal),
            referee.legal_moves,
            referee.apply_move,
            command_received_ns=0,
            clock=lambda: 0,
            policy=timed_search.ResponsePolicy(max_depth=1),
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
        )
    assert result.completed_depth == 1


def _record(request: Request, *, win: bool) -> Event:
    """対局を起動せずCの選定規則を検証するための適格な24局集計。"""
    return {
        'request': request.data(),
        'key': '1' * 64,
        'cache_hit': False,
        'seconds': 0.0,
        'saved_seconds': 0.0,
        'result': {
            'games': 24,
            'points_twice': 30 if win else 24,
            'margin_sum': 12 if win else 0,
            'safe': True,
            'metrics': {},
            'evidence_sha256': 'a' * 64,
        },
    }


@pytest.mark.parametrize('promote', [False, True])
def test_sweep_and_progression_replay(promote: bool) -> None:
    design = STAGED_DESIGN
    events: list[Event] = []
    while request := reconstruct(events, design=design).next:
        state = reconstruct(events, design=design)
        if request.stage == 'c1' and request.direction == 1 and state.route == []:
            assert request.opponent == design.baseline
        win = promote and (not events or request.stage != 'c1')
        events.append(_record(request, win=win))
    state = reconstruct(events, design=design)
    assert state.phase == 'complete' and len(state.rounds) == 3
    assert state.steps[1] == (2 if promote else 1)
    assert [e['request']['stage'] for e in events if e['request']['stage'] != 'c1'] == (
        ['c2', 'c3', 'c4'] if promote else []
    )
    assert state.recommendation == (
        (*design.baseline[:1], 24, *design.baseline[2:]) if promote else design.baseline
    )
    assert weights_id(design.baseline) != weights_id(BASELINE)


def test_campaign_cache_uses_actual_c4_opponent(tmp_path: Path) -> None:
    study = Study(CONFIG, tmp_path)
    study.output.mkdir(parents=True)
    study.runner_path.write_text('{}', encoding='utf-8')
    (study.output / 'preregister.json').write_text('{}', encoding='utf-8')
    w0 = STAGED_DESIGN.baseline
    w1 = (*w0[:1], 24, *w0[2:])
    c1, c4 = [study._tasks(Request(stage, w1, w0), stage) for stage in ('c1', 'c4')]
    assert c1[0] != c4[0]
    assert all(task['opponent'] == list(w0) for task in c1[1].values())
    assert all(task['opponent'] == list(BASELINE) for task in c4[1].values())
    assert all(task['candidate'] == list(w1) and task['mode'] == 'MT' for task in c4[1].values())
