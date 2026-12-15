"""Manual MTの固定深度・時間別探索品質を再現可能に測る。"""

from __future__ import annotations

from dataclasses import asdict
from functools import lru_cache
import argparse
from collections import Counter
from collections.abc import Mapping
import hashlib
import json
import math
from pathlib import Path
import random
import re
import statistics
import time
from contextlib import nullcontext
from typing import TypedDict
from uuid import uuid4

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tools.development_pairs import _lease
from tools.experiment_environment import (
    Environment,
    PowerPolicy,
    _event_id,
    _sample,
    stop_reason,
)
from tools.phase11_data import canonical
from tools.phase7_longrun_os import replace_json

DEPTHS = tuple(range(1, 9))
BUDGETS = (0.5, 2.0, 6.5)
REPEATS = 2
PROJECT = Path(__file__).resolve().parents[1]
BASELINE = PROJECT / 'baselines/manual_mt_v1/manifest.json'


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


class Classification(TypedDict):
    """開発局面の分類と比較可能な参照最善手。"""

    labels: list[str]
    best_moves: list[str]
    d2_top3_overlap: list[str]
    d2_d6_rank_correlation: float | None
    d4_top3_overlap: list[str]
    d2_d6_best_changed: bool | None
    d6_d8_best_changed: bool | None
    critical_wdl_losses: list[str]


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


def _policy(research_depth: int, target_ns: int = 9_500_000_000) -> timed_search.ResponsePolicy:
    """Reference探索用の外部期限付きpolicyを作る。"""
    return timed_search.ResponsePolicy(
        target_ns=target_ns,
        new_depth_margin_ns=200_000_000,
        stop_margin_ns=100_000_000,
        max_depth=min(6, research_depth),
        research_depth=research_depth if research_depth > 6 else None,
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
    deadline = time.perf_counter_ns() + 90_000_000_000
    for move in root_moves:
        iterations: list[timed_search.Iteration] = []
        start = time.perf_counter_ns()
        budget = min(9_500_000_000, deadline - start)
        if budget > 200_000_000:
            answer = timed_search.search_iterative(
                rows,
                color,
                (move,),
                _legal,
                _apply,
                command_received_ns=start,
                policy=_policy(max_depth, budget),
                ordered=True,
                tt_capacity=0,
                iterations=iterations,
                move_ordering='static',
                board_backend='bitboard',
                bitboard_evaluator=evaluator,
            )
            if answer.stop_reason not in (
                'max_depth_completed',
                'time_limit',
                'new_depth_deadline',
            ):
                raise RuntimeError('unexpected_reference_stop:' + answer.stop_reason)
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
    actions: list[timed_search.RootActionIteration] = []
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
        root_action_trace=actions,
        move_ordering='static',
        board_backend='bitboard',
        bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
    )
    elapsed_ns = time.perf_counter_ns() - start
    if answer.move not in root_moves:
        raise ValueError('timed_search_illegal_move')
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
        'elapsed_ns': elapsed_ns,
        'target_7s_exceeded': elapsed_ns > 7_000_000_000,
        'external_10s_threshold_exceeded': elapsed_ns > 10_000_000_000,
        'iterations': [asdict(step) for step in iterations],
        'root_actions': [asdict(step) for step in actions],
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
    candidate_values: Mapping[str, float | int | None],
    reference_values: Mapping[str, float | int | None],
) -> dict[str, object]:
    """候補の順位と別深度の参照値からTop-k・Regret・一致率を算出する。"""
    candidate = {key: value for key, value in candidate_values.items() if value is not None}
    reference = {key: value for key, value in reference_values.items() if value is not None}
    if not reference:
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
    ranked = sorted(candidate.items(), key=lambda item: -item[1])
    ranks = _ranks(candidate)
    rank = min((ranks[key] for key in best_moves if key in ranks), default=None)
    top_k = {}
    for k in (1, 2, 3, 5):
        candidates = {key for key, _ in ranked if ranks[key] <= k}
        top_k[str(k)] = {
            'hit': bool(candidates.intersection(best_moves)),
            'recall': len(candidates.intersection(best_moves)) / len(best_moves),
            'effective_k': len(candidates),
        }
    return {
        'status': 'scored',
        'selected_value': selected_value,
        'regret': best - selected_value,
        'best_move_accuracy': selected in best_moves,
        'best_reference_move_rank': rank,
        'reference_best_moves': best_moves,
        'top_k': top_k if candidate.keys() == reference.keys() else None,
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


def _position_from_record(record: dict[str, object]) -> tuple[ai_engine.BoardRows, str]:
    """登録局面の形状・合法性を検査して盤面を返す。"""
    board = record.get('board')
    color = record.get('to_move')
    if not isinstance(board, list) or any(not isinstance(row, str) for row in board):
        raise ValueError('invalid_registered_board')
    if color not in ('B', 'W'):
        raise ValueError('invalid_registered_color')
    rows = tuple(board)
    ai_engine.validate_position(rows, color)
    recorded = record.get('legal_moves')
    if recorded != [list(move) for move in _legal(rows, color)]:
        raise ValueError('registered_legal_moves_mismatch')
    return rows, color


def _read_json(path: Path) -> dict[str, object]:
    """JSON objectを読み、保存済みcampaign証拠の破損を拒否する。"""
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('expected_json_object:' + str(path))
    return value


def _atomic_json(path: Path, value: object) -> None:
    """同じディレクトリの一時ファイルから状態を原子的に保存する。"""
    replace_json(path, value)


def _sha(path: Path) -> str:
    """実ファイルのSHA-256を返す。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source_sha(path: Path) -> str:
    """PythonソースとJSON設定の改行をLFへ統一して照合する。"""
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def _registration(root: Path) -> tuple[dict[str, object], list[dict[str, object]]]:
    """母集団とソースの封印を実行前に照合する。"""
    data = _read_json(root / 'preregistration.json')
    files = data.get('files')
    sources = data.get('source_sha256')
    if not isinstance(files, dict) or not isinstance(sources, dict) or not sources:
        raise ValueError('invalid_registration_inventory')
    records: list[dict[str, object]] = []
    for split in ('development', 'held_out'):
        name = split + '.json'
        if _sha(root / name) != files.get(name):
            raise ValueError('population_hash_mismatch:' + name)
        subset = _load_population(root / name, split)
        if dict(Counter(record['stratum'] for record in subset)) != data.get(split):
            raise ValueError('population_strata_mismatch:' + split)
        records.extend(subset)
    if len(records) != data.get('positions') or any(
        len({record[field] for record in records}) != len(records)
        for field in ('id', 'd4_key', 'generation_seed')
    ):
        raise ValueError('population_count_or_duplicate')
    for name, digest in sources.items():
        if _source_sha(PROJECT / name) != digest:
            raise ValueError('source_hash_mismatch:' + name)
    if _sha(BASELINE) != data.get('baseline_manifest_sha256'):
        raise ValueError('baseline_manifest_mismatch')
    audit_hash = data.get('audit_sha256')
    if audit_hash is not None and _sha(root / 'audit.json') != audit_hash:
        raise ValueError('audit_hash_mismatch')
    baseline_assets = _read_json(BASELINE)['assets']
    if not isinstance(baseline_assets, dict):
        raise ValueError('baseline_assets_missing')
    for name, digest in baseline_assets.items():
        if _sha(BASELINE.parent / name) != digest:
            raise ValueError('frozen_asset_hash_mismatch:' + name)
    return data, records


def _load_population(path: Path, split: str) -> list[dict[str, object]]:
    """固定済み登録集合を検査してsplit内の全局面を返す。"""
    data = _read_json(path)
    records = data.get('positions')
    if data.get('split') != split or not isinstance(records, list):
        raise ValueError('registered_population_mismatch:' + split)
    checked: list[dict[str, object]] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or record.get('split') != split:
            raise ValueError('invalid_registered_position')
        rows, color = _position_from_record(record)
        key = record.get('d4_key')
        ident = record.get('id')
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', ident):
            raise ValueError('invalid_position_id')
        position = bitboard.BitPosition.from_rows(rows)
        own, opponent = (
            (position.black, position.white) if color == 'B' else (position.white, position.black)
        )
        a, b = canonical(own, opponent)
        if key != f'{a:016x}:{b:016x}' or not isinstance(key, str) or key in seen:
            raise ValueError('duplicate_or_missing_registered_orbit')
        seen.add(key)
        if sum(row.count('E') for row in rows) != record.get('empties'):
            raise ValueError('registered_empty_count_mismatch')
        checked.append(record)
    return checked


def _coord(move: object) -> str | None:
    """JSONまたは実行中の着手座標を共通キーへ変換する。"""
    if isinstance(move, (list, tuple)) and len(move) == 2 and all(type(x) is int for x in move):
        return f'{move[0]} {move[1]}'
    return None


def _depth_values(refs: list[object], depth: int) -> dict[str, float]:
    """完了した根着手の数値だけを取り出す。"""
    values: dict[str, float] = {}
    for item in refs:
        if not isinstance(item, dict) or not isinstance(item.get('values'), dict):
            raise ValueError('invalid_fixed_reference')
        key = _coord(item.get('move'))
        value = item['values'].get(str(depth))
        if key is not None and isinstance(value, (int, float)):
            values[key] = float(value)
    return values


def _ranks(values: Mapping[str, float]) -> dict[str, int]:
    """同値に同じ順位を与え、次の順位は同値の手数だけ進める。"""
    return {
        move: 1 + sum(other > score for other in values.values()) for move, score in values.items()
    }


def _classification(
    reference: Mapping[str, float],
    depths: Mapping[int, Mapping[str, float]],
    *,
    exact: bool,
) -> Classification:
    """事前固定した条件から重なりを許す分類を返す。"""
    classes = ['normal']
    best = {key for key, value in reference.items() if value == max(reference.values())}
    ranks = _ranks(depths[2]) if depths[2].keys() == reference.keys() else {}
    overlaps = {}
    for depth in (2, 4):
        shallow = depths[depth]
        here = _ranks(shallow) if shallow.keys() == reference.keys() else {}
        overlaps[depth] = sorted(best & {key for key, rank in here.items() if rank <= 3})
        if len(here) >= 4 and any(here[key] >= 4 for key in best):
            classes.append(f'hidden_best_d{depth}')
            if not overlaps[depth]:
                classes.append(f'hidden_best_strong_d{depth}')
    correlation = None
    if len(ranks) >= 3 and depths[6].keys() == reference.keys():
        moves = sorted(ranks)
        deep = _ranks(depths[6])
        try:
            correlation = statistics.correlation(
                [ranks[move] for move in moves], [deep[move] for move in moves]
            )
        except statistics.StatisticsError:
            pass
        if correlation is not None and correlation <= 0.5:
            classes.append('rank_unstable')
    critical: set[str] = set()
    if exact and reference:
        classes.append('exact')
        maximum = max(reference.values())
        critical.update(
            loss
            for value in reference.values()
            if (loss := wdl_loss(int(maximum), int(value))) is not None
        )
        if critical:
            classes.append('critical')

    def best_changed(a: int, b: int) -> bool | None:
        left, right = depths[a], depths[b]
        if not left or left.keys() != right.keys():
            return None
        return {move for move, rank in _ranks(left).items() if rank == 1} != {
            move for move, rank in _ranks(right).items() if rank == 1
        }

    return {
        'labels': classes,
        'best_moves': sorted(best),
        'd2_top3_overlap': overlaps[2],
        'd4_top3_overlap': overlaps[4],
        'd2_d6_rank_correlation': correlation,
        'd2_d6_best_changed': best_changed(2, 6),
        'd6_d8_best_changed': best_changed(6, 8),
        'critical_wdl_losses': sorted(critical),
    }


def _discovery(run: dict[str, object], best: set[str]) -> dict[str, object]:
    """参照最善手を初めて探索／採用した時点と暫定首位の履歴を求める。"""
    actions, iterations = run.get('root_actions'), run.get('iterations')
    started = leader = completed = None
    elapsed = 0
    lost_again = False
    leading_by_depth: dict[int, float] = {}
    if isinstance(actions, list):
        for action in actions:
            if not isinstance(action, dict):
                continue
            move = _coord(action.get('move'))
            if started is None and move in best:
                started = action['elapsed_ns'] - action['action_elapsed_ns']
            if action.get('completed') and action.get('bound') == 'EXACT':
                depth, value = action['depth'], action['value']
                if value > leading_by_depth.get(depth, -float('inf')):
                    leading_by_depth[depth] = value
                    if leader is None and move in best:
                        leader = action['elapsed_ns']
    if isinstance(iterations, list):
        for iteration in iterations:
            if isinstance(iteration, dict):
                elapsed += iteration['elapsed_ns']
                if iteration.get('completed'):
                    if _coord(iteration.get('move')) in best:
                        if completed is None:
                            completed = elapsed
                    elif completed is not None:
                        lost_again = True
    return {
        'first_root_start_ns': started,
        'first_incumbent_ns': leader,
        'first_completed_best_ns': completed,
        'lost_after_discovery': lost_again,
        'final_best': _coord(run.get('move')) in best,
        'status': 'unavailable'
        if not isinstance(actions, list)
        else 'discovered'
        if started is not None
        else 'interrupted_before_discovery'
        if run.get('stop_reason') == 'time_limit'
        else 'not_discovered',
    }


def _analyze(campaign: Path) -> dict[str, object]:
    """開発用の原証拠だけから評価指標を再構成する。"""
    state = _read_json(campaign / 'state.json')
    rows = _receipts(campaign, 'development')
    results: list[dict[str, object]] = []
    labels: Counter[str] = Counter()
    groups: dict[str, dict[str, list[tuple[float, bool]]]] = {}
    for ident, row in rows.items():
        if row.get('registration_sha256') != state['registration_sha256']:
            raise ValueError('analysis_registration_mismatch')
        refs = row.get('fixed_root_values')
        if not isinstance(refs, list):
            raise ValueError('invalid_reference_values')
        depths = {depth: _depth_values(refs, depth) for depth in DEPTHS}
        exact = row.get('exact')
        is_exact = row.get('exact_status') == 'oracle_agrees' and isinstance(exact, dict)
        reference: dict[str, float | int] = {}
        if is_exact and isinstance(exact, dict) and isinstance(exact.get('move_values'), dict):
            reference.update(exact['move_values'])
        elif row.get('stratum') == 'early_mid' and len(depths[8]) == len(refs):
            reference.update(depths[8])
        classification = _classification(reference, depths, exact=is_exact)
        labels.update(classification['labels'])
        best = set(classification['best_moves'])
        samples: list[dict[str, object]] = []
        for field in ('fixed_measurements', 'time_measurements'):
            runs = row.get(field)
            if not isinstance(runs, list):
                raise ValueError('invalid_measurements:' + field)
            for run in runs:
                if not isinstance(run, dict):
                    raise ValueError('invalid_measurement')
                if field == 'fixed_measurements' and not run.get('completed'):
                    continue
                move = run.get('move')
                coordinate = _coord(move)
                selected = (
                    (int(coordinate.split()[0]), int(coordinate.split()[1])) if coordinate else None
                )
                depth = run.get('depth', run.get('completed_depth'))
                ranking = depths.get(depth, {}) if isinstance(depth, int) else {}
                scored = metrics(selected, ranking, reference)
                value = reference.get(coordinate) if coordinate else None
                regret = scored.get('regret')
                category = 'exact' if is_exact else 'd8_estimate'
                condition = (
                    f'D{depth}' if field == 'fixed_measurements' else f'{run["budget_seconds"]}s'
                )
                if isinstance(regret, (int, float)):
                    for label in classification['labels']:
                        groups.setdefault(f'{label}:{category}:{condition}', {}).setdefault(
                            ident, []
                        ).append((float(regret), scored['best_move_accuracy'] is True))
                elapsed_ns = run.get('elapsed_ns')
                nodes = run.get('nodes')
                samples.append(
                    {
                        'condition': condition,
                        'repeat': run.get('repeat'),
                        'depth': depth,
                        'elapsed_ns': run.get('elapsed_ns'),
                        'nodes': run.get('nodes'),
                        'leaves': run.get('leaves'),
                        'stop_reason': run.get('stop_reason'),
                        'nodes_per_second': nodes * 1e9 / elapsed_ns
                        if isinstance(nodes, int) and isinstance(elapsed_ns, int) and elapsed_ns > 0
                        else None,
                        **scored,
                        'wdl_loss': wdl_loss(int(max(reference.values())), int(value))
                        if is_exact and value is not None
                        else None,
                        'discovery': _discovery(run, best)
                        if best and field == 'time_measurements'
                        else None,
                    }
                )
        results.append(
            {
                'position_id': ident,
                'classification': classification,
                'rank_by_depth': {
                    str(d): _ranks(values) if len(values) == len(refs) else None
                    for d, values in depths.items()
                },
                'measurements': samples,
            }
        )
    summaries = {}
    for key, group in groups.items():
        means = sorted(statistics.mean(regret for regret, _ in runs) for runs in group.values())
        accuracy = statistics.mean(
            statistics.mean(match for _, match in runs) for runs in group.values()
        )
        spans = [
            max(value for value, _ in runs) - min(value for value, _ in runs)
            for runs in group.values()
            if len(runs) > 1
        ]
        summaries[key] = {
            'positions': len(group),
            'mean': statistics.mean(means),
            'median': statistics.median(means),
            'max': means[-1],
            'p90': means[math.ceil(len(means) * 0.90) - 1],
            'p95': means[math.ceil(len(means) * 0.95) - 1],
            'per_position': means,
            'mean_best_move_accuracy': accuracy,
            'within_position_regret_spans': spans,
        }
    return {
        'registration_sha256': state['registration_sha256'],
        'development_rows': len(rows),
        'classification_counts': dict(labels),
        'rows': results,
        'regret_by_condition': summaries,
    }


def _campaign_row(record: dict[str, object], *, measure: bool) -> dict[str, object]:
    """一局面の参照値と開発split用のMT診断を計算する。"""
    rows, color = _position_from_record(record)
    empties = sum(row.count('E') for row in rows)
    exact: ExactResult | None = None
    exact_status = 'not_applicable'
    if empties <= 10:
        try:
            exact = exact_endgame(rows, color, max_seconds=45.0)
        except ExactSearchLimit as error:
            exact_status = str(error)
        else:
            oracle = _bitboard_oracle(rows, color)
            expected = (exact['move_values'], exact['margin'])
            exact_status = 'oracle_agrees' if oracle == expected else 'oracle_unconfirmed'
            if oracle is not None and oracle != expected:
                raise ValueError('exact_endgame_disagrees_with_oracle')
    references = fixed_root_values(rows, color, max_depth=min(8, empties))
    measurements: list[dict[str, object]] = []
    fixed: list[timed_search.Iteration] = []
    if measure:
        legal = _legal(rows, color)
        if legal:
            timed_search.search_iterative(
                rows,
                color,
                legal,
                _legal,
                _apply,
                command_received_ns=time.perf_counter_ns(),
                policy=_policy(min(8, empties)),
                ordered=True,
                tt_capacity=0,
                iterations=fixed,
                move_ordering='static',
                board_backend='bitboard',
                bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
            )
        seed = record.get('generation_seed', 2026121599)
        rng = random.Random(seed if type(seed) is int else 2026121599)
        for repeat in range(REPEATS):
            for budget in rng.sample(BUDGETS, k=len(BUDGETS)):
                measurements.append(
                    {
                        'budget_seconds': budget,
                        'repeat': repeat,
                        **timed_move(rows, color, budget),
                    }
                )
    fixed_by_depth = {
        depth: {
            key: value
            for root in references
            if (key := _coord(root['move'])) is not None
            and (value := root['values'].get(str(depth))) is not None
        }
        for depth in (2, 4, 6, 8)
    }
    is_exact = exact is not None and exact_status == 'oracle_agrees'
    classification_reference: Mapping[str, float] = {}
    if is_exact and exact is not None:
        classification_reference = exact['move_values']
    elif empties > 10 and len(fixed_by_depth[8]) == len(references):
        classification_reference = fixed_by_depth[8]
    return {
        'position_id': record['id'],
        'split': record['split'],
        'stratum': record['stratum'],
        'reference_kind': 'exact_terminal_margin'
        if exact_status == 'oracle_agrees'
        else 'unverified_terminal'
        if empties <= 10
        else 'manual_w0_fixed_depth_estimate',
        'exact': exact,
        'exact_status': exact_status,
        'classification': _classification(classification_reference, fixed_by_depth, exact=is_exact),
        'fixed_root_values': references,
        'fixed_measurements': [asdict(step) for step in fixed],
        'time_measurements': measurements,
    }


def _bitboard_oracle(rows: ai_engine.BoardRows, color: str) -> tuple[dict[str, int], int] | None:
    """別の盤面更新と枝刈りで完全読みの根評価を照合する。"""
    deadline = time.perf_counter() + 15.0

    def visit(pos: bitboard.BitPosition, turn: str, alpha: int, beta: int) -> int:
        if time.perf_counter() >= deadline:
            raise ExactSearchLimit('oracle_time_limit')
        other = _other(turn)
        moves = pos.legal_moves(turn)
        if not moves:
            if not pos.legal_mask(other):
                return pos.disc_difference(turn)
            return -visit(pos, other, -beta, -alpha)
        best = -65
        for move in moves:
            best = max(best, -visit(pos.play(turn, move), other, -beta, -alpha))
            alpha = max(alpha, best)
            if alpha >= beta:
                break
        return best

    root = bitboard.BitPosition.from_rows(rows)
    try:
        values = {
            f'{x} {y}': -visit(root.play(color, (x, y)), _other(color), -65, 65)
            for x, y in root.legal_moves(color)
        }
        margin = max(values.values()) if values else visit(root, color, -65, 65)
        return values, margin
    except ExactSearchLimit:
        return None


def _run(args: argparse.Namespace) -> int:
    """排他ロックを取り、局面単位でcampaignを取得する。"""
    _, positions = _registration(args.registration)
    campaign: Path = args.output
    campaign.mkdir(parents=True, exist_ok=True)
    with _lease(campaign / 'campaign.lock'):
        return _collect(
            campaign, _sha(args.registration / 'preregistration.json'), positions, args.resume
        )


def _receipts(campaign: Path, split: str) -> dict[str, dict[str, object]]:
    """指定したsplitだけの封印済み証拠を読む。"""
    records = {}
    for path in sorted((campaign / split).glob('*.json')):
        receipt = _read_json(path)
        row = receipt.get('row')
        if (
            not isinstance(row, dict)
            or row.get('position_id') != path.stem
            or row.get('split') != split
            or receipt.get('sha256') != _row_digest(row)
        ):
            raise ValueError('invalid_campaign_receipt:' + path.name)
        records[path.stem] = row
    return records


def _row_digest(row: dict[str, object]) -> str:
    """JSONのキー順と改行によらない測定行の指紋を返す。"""
    return hashlib.sha256(json.dumps(row, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _collect(
    campaign: Path, registration_hash: str, positions: list[dict[str, object]], resume: bool
) -> int:
    """局面単位の原子的な証拠を照合して未取得局面のみを測る。"""
    state_path = campaign / 'state.json'
    pause = campaign / 'pause.request'
    if resume:
        state = _read_json(state_path)
        if state.get('registration_sha256') != registration_hash:
            raise ValueError('resume_registration_hash_mismatch')
        if pause.exists():
            pause.replace(campaign / f'pause-{uuid4().hex}.request')
    elif (
        state_path.exists() or _receipts(campaign, 'development') or _receipts(campaign, 'held_out')
    ):
        raise ValueError('campaign_exists_use_resume')
    else:
        state = {
            'experiment': 'search-quality-20261215-01',
            'registration_sha256': registration_hash,
        }
    schedule = {str(record['id']): record for record in positions}
    development = _receipts(campaign, 'development')
    held_out = _receipts(campaign, 'held_out')
    if development.keys() & held_out.keys():
        raise ValueError('repeated_receipt_across_splits')
    saved = {**development, **held_out}
    for ident, row in saved.items():
        if (
            ident not in schedule
            or row['split'] != schedule[ident]['split']
            or row.get('registration_sha256') != registration_hash
        ):
            raise ValueError('campaign_receipt_registration_mismatch')
    done = set(saved)
    pending = [record for ident, record in schedule.items() if ident not in done]
    state = {
        'experiment': state['experiment'],
        'registration_sha256': registration_hash,
        'scheduled': len(schedule),
    }

    def checkpoint(status: str, reason: str | None = None) -> None:
        _atomic_json(
            state_path, {**state, 'status': status, 'completed': len(done), 'reason': reason}
        )

    checkpoint('running')
    power_policy = PowerPolicy(battery_stop_percent=20)
    environment = Environment(campaign, power_policy, stage='search-quality')
    try:
        with environment.hold() if pending and not pause.exists() else nullcontext():
            for record in pending:
                if pause.exists():
                    checkpoint('paused', 'user_pause')
                    return 0
                ident = str(record['id'])
                split = str(record['split'])
                before = _sample()
                reason = stop_reason(before['power'], power_policy)
                if reason is not None or before['event_error'] is not None:
                    checkpoint('paused', reason or 'standby_log_unavailable')
                    return 0
                work_start = time.time()
                row = _campaign_row(record, measure=split == 'development')
                after = _sample()
                row['registration_sha256'] = registration_hash
                row['elapsed_seconds'] = time.time() - work_start
                row['environment'] = {'before': before, 'after': after}
                ratio = max(before['cpu_median_ns'], after['cpu_median_ns']) / min(
                    before['cpu_median_ns'], after['cpu_median_ns']
                )
                row['cpu_probe_ratio'] = ratio
                row['cpu_probe_above_1_20'] = ratio > 1.20
                obstacle = stop_reason(after['power'], power_policy)
                if after['event_error'] is not None or _event_id(before) != _event_id(after):
                    obstacle = obstacle or 'standby_or_missing_event_log'
                if any(before['power'][k] != after['power'][k] for k in ('source', 'power_saver')):
                    obstacle = obstacle or 'power_condition_changed'
                receipt = {'row': row, 'sha256': _row_digest(row)}
                if obstacle is not None:
                    rejected = campaign / 'interrupted' / split
                    rejected.mkdir(parents=True, exist_ok=True)
                    _atomic_json(
                        rejected / f'{ident}-{uuid4().hex}.json', {**receipt, 'reason': obstacle}
                    )
                    checkpoint('paused', obstacle)
                    return 0
                target = campaign / split
                target.mkdir(exist_ok=True)
                _atomic_json(target / f'{ident}.json', receipt)
                done.add(ident)
                checkpoint('running')
    except KeyboardInterrupt:
        checkpoint('paused', 'keyboard_interrupt')
        return 0
    except Exception as error:
        checkpoint('interrupted', f'{type(error).__name__}: {error}')
        raise
    checkpoint('complete')
    return 0


def main(argv: list[str] | None = None) -> int:
    """plan・run・status・pause・resume・analyzeを提供するCLI入口。"""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    plan = sub.add_parser('plan')
    plan.add_argument('--registration', type=Path, required=True)
    run = sub.add_parser('run')
    run.add_argument('--registration', type=Path, required=True)
    run.add_argument('--output', type=Path, required=True)
    run.add_argument('--resume', action='store_true')
    status = sub.add_parser('status')
    status.add_argument('--output', type=Path, required=True)
    pause = sub.add_parser('pause')
    pause.add_argument('--output', type=Path, required=True)
    resume = sub.add_parser('resume')
    resume.add_argument('--registration', type=Path, required=True)
    resume.add_argument('--output', type=Path, required=True)
    analyze = sub.add_parser('analyze')
    analyze.add_argument('--output', type=Path, required=True)
    smoke = sub.add_parser('smoke')
    smoke.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == 'plan':
        registration, records = _registration(args.registration)
        print(
            json.dumps(
                {
                    'development': registration['development'],
                    'held_out': registration['held_out'],
                    'total': len(records),
                    'registration_sha256': _sha(args.registration / 'preregistration.json'),
                }
            )
        )
        return 0
    if args.command in ('run', 'resume'):
        args.resume = args.command == 'resume' or args.resume
        return _run(args)
    if args.command == 'pause':
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / 'pause.request').write_text(
            'pause at next position boundary\n', encoding='utf-8'
        )
        return 0
    if args.command == 'smoke':
        generator = random.Random(2026121599)
        board: ai_engine.BoardRows = referee.INITIAL_ROWS
        turn = 'B'
        while sum(row.count('E') for row in board) > 12:
            legal = referee.legal_moves(board, turn)
            if legal:
                board = referee.apply_move(board, turn, generator.choice(legal))
            turn = _other(turn)
        fixed = fixed_root_values(board, turn, max_depth=2)
        timed = timed_move(board, turn, 0.5)
        end: ai_engine.BoardRows = referee.INITIAL_ROWS
        end_turn = 'B'
        while sum(row.count('E') for row in end) > 4:
            legal = referee.legal_moves(end, end_turn)
            if legal:
                end = referee.apply_move(end, end_turn, generator.choice(legal))
            end_turn = _other(end_turn)
        exact = exact_endgame(end, end_turn, max_empties=4)
        result = {
            'status': 'passed',
            'separate_seed': 2026121599,
            'fixed_root_moves': len(fixed),
            'timed_stop_reason': timed['stop_reason'],
            'exact_status': exact['status'],
            'exact_nodes': exact['nodes'],
        }
        _atomic_json(args.output, result)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.command == 'status':
        print(json.dumps(_read_json(args.output / 'state.json'), ensure_ascii=False, indent=2))
        return 0
    summary = _analyze(args.output)
    _atomic_json(args.output / 'analysis.json', summary)
    print(
        json.dumps(
            {
                'development_rows': summary['development_rows'],
                'analysis': str(args.output / 'analysis.json'),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
