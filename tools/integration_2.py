"""Integration-2 の再現可能な評価・探索・終盤・時間配分比較ランナー。

固定資産と `integration1_best` を照合し、Stage A〜F の条件を共有
チェックポイントへ原子的に保存する。既存 `tools.eval_3_common` の集計形式を
踏襲し、終盤完全読みと評価器切替は `tools.integration_2_runtime` を共有する。
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Any, cast

from harness import referee
from reversi_player import ai_engine, timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.endgame_solver import solve_endgame
from tools import eval_3_common as common
from tools import integration_2_runtime as runtime
from tools.integration_1 import _bootstrap_ratio, _load_json, _tt_dict
from tools.integration_1 import _tt_from_spec as _i1_tt_from_spec
from tools.phase7_longrun_os import replace_json

ROOT = common.ROOT
CONFIG_PATH = ROOT / 'configs/integration_2/20261231-01.json'
DEFAULT_EVIDENCE = ROOT / 'evaluation_results/integration-2/20261231-01'
STAGE_ID = 'integration-2-20261231-01'
_EXTRA_SOURCES = (
    'tools/integration_2.py',
    'tools/integration_2_runtime.py',
    'tools/integration_2_player.py',
    'tools/integration_2_games.py',
    'reversi_player/endgame_solver.py',
)


def _config() -> dict[str, Any]:
    """事前登録設定を返す。"""
    return _load_json(CONFIG_PATH)


def _sources() -> dict[str, str | None]:
    """現行ソースのSHA-256を返す。"""
    return common.source_fingerprints(extra=_EXTRA_SOURCES)


def _exactness_boards(context: _Context) -> list[tuple[BitPosition, str]]:
    """合成盤面・軌跡・val_200の両手番から重複を除いた完全一致検証集合を作る。"""
    cases: dict[tuple[int, int, str], BitPosition] = {}

    def add(board: BitPosition, turn: str) -> None:
        cases[(board.black, board.white, turn)] = board

    for board in common.synthetic_boards(2048, seed=20261227):
        add(board, 'B')
        add(board, 'W')
    for parent, child, _turn, _child_turn in common.trajectory_steps(seed=20261227, games=4):
        add(parent, 'B')
        add(parent, 'W')
        add(child, 'B')
        add(child, 'W')
    for item in context.val_200:
        board = item.example.board
        add(board, 'B')
        add(board, 'W')
    return [(cases[key], key[2]) for key in sorted(cases)]


def _emit(root: Path, stage: str, **state: object) -> None:
    """ステージ名を付けてイベントを記録する。"""
    common.emit(root, f'{STAGE_ID}:{stage}', **state)


def _write(path: Path, payload: object) -> None:
    """JSONを原子的に書き込む。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(path, payload)


def _tt_from_spec(spec: dict[str, Any]) -> common.TTParameters:
    """最終候補のTT辞書をTTParametersへ変換する。"""
    return _i1_tt_from_spec(spec)


def _finalist() -> dict[str, Any]:
    """`integration1_best` の原証拠を検証して返す。"""
    config = _config()
    path = ROOT / str(config['baseline']['path'])
    expected = str(config['baseline']['expect_sha256'])
    actual = common.sha256_file(path)
    if actual != expected:
        raise ValueError(f'integration1_finalist_sha_mismatch: {actual}')
    return _load_json(path)


def _occupied(board: BitPosition) -> int:
    """占有石数を返す。"""
    return (board.black | board.white).bit_count()


@dataclass(frozen=True)
class Condition:
    """1つの探索条件。"""

    label: str
    candidate: str | dict[str, Any]
    tt: common.TTParameters
    ordering: str
    endgame: runtime.EndgameConfig | None = None
    allocation: runtime.AllocationConfig | None = None


class _Context:
    """1ステージ実行で共有する固定資産・評価集合・チェックポイント。"""

    def __init__(self, root: Path, stage: str) -> None:
        self.root = root
        self.stage = stage
        self.stage_id = f'{STAGE_ID}:{stage}'
        self.config = _config()
        self.finalist = _finalist()
        self.assets = common.verify_fixed_assets()
        self.sources = _sources()
        self.bundle = common.ModelBundle(verify_assets=False)
        validation, self.excluded = common.load_validation(2211)
        self.validation: Sequence[Any] = validation
        self.val_200 = validation[:200]
        self.val_144 = validation[:144]
        self.val_24 = validation[:24]
        self.val_357 = [item for item in validation if 64 - _occupied(item.example.board) <= 8]
        by_empty: dict[int, list[Any]] = {number: [] for number in range(8, 19)}
        for item in validation:
            empties = 64 - _occupied(item.example.board)
            if empties in by_empty:
                by_empty[empties].append(item)
        dense: list[Any] = []
        for number in range(8, 19):
            group = by_empty.get(number, [])
            if len(group) < 20:
                raise ValueError(f'endgame_dense_too_few: {number}: {len(group)}')
            dense.extend(group[:20])
        self.endgame_dense = dense
        small: list[Any] = []
        small_count: dict[int, int] = {}
        for item in dense:
            empties = 64 - _occupied(item.example.board)
            if 8 <= empties <= 11 and small_count.get(empties, 0) < 10:
                small.append(item)
                small_count[empties] = small_count.get(empties, 0) + 1
        if len(small) != 40:
            raise ValueError(f'endgame_dense_small_size_mismatch: {len(small)}')
        self.endgame_small = small
        switch_positions: list[Any] = []
        switch_counts: dict[int, int] = {}
        for number in (8, 10, 12, 14):
            for item in by_empty[number]:
                if switch_counts.get(number, 0) < 3:
                    switch_positions.append(item)
                    switch_counts[number] = switch_counts.get(number, 0) + 1
        if len(switch_positions) != 12:
            raise ValueError(f'endgame_switch_size_mismatch: {len(switch_positions)}')
        self.endgame_switch = switch_positions
        self.switch_specs: dict[str, dict[str, Any]] = {
            str(spec['id']): spec
            for spec in cast(list[dict[str, Any]], self.config['stages']['C']['candidates'])
        }
        self._evaluator_cache: dict[
            str, tuple[common.CandidateEvaluator, runtime.SwitchController | None]
        ] = {}
        self.ck_dir = root / 'checkpoints'
        self.ck_dir.mkdir(parents=True, exist_ok=True)
        self._emit('stage_started', sources=self.sources, assets=self.assets)

    def _emit(self, kind: str, **state: object) -> None:
        _emit(self.root, self.stage, event=kind, **state)

    def evaluator(
        self, candidate: str | dict[str, Any]
    ) -> tuple[common.CandidateEvaluator, runtime.SwitchController | None]:
        """候補IDまたは切替仕様の評価器と制御器を返す。"""
        spec: str | dict[str, Any]
        if isinstance(candidate, str) and candidate in self.switch_specs:
            spec = self.switch_specs[candidate]
        else:
            spec = candidate
        key = spec if isinstance(spec, str) else common.canonical_digest(spec)
        cached = self._evaluator_cache.get(key)
        if cached is None:
            cached = runtime.build_candidate(self.bundle, spec)
            self._evaluator_cache[key] = cached
        return cached

    def task(
        self,
        key: str,
        request: dict[str, object],
        run: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        """既存チェックポイントを検証して返す。なければ実行して保存する。"""
        path = self.ck_dir / f'{key}.json'
        request_sha = common.canonical_digest(request)
        if path.is_file():
            saved = _load_json(path)
            if saved.get('request_sha256') != request_sha or saved.get('request') != request:
                raise ValueError(f'checkpoint_request_mismatch: {key}')
            result = cast(dict[str, Any], saved['result'])
            if saved.get('result_sha256') != common.canonical_digest(result):
                raise ValueError(f'checkpoint_result_mismatch: {key}')
            self._emit('checkpoint_reused', key=key, request_sha256=request_sha)
            return result
        self._emit('task_started', key=key, request=request)
        result = run()
        result_sha = common.canonical_digest(result)
        _write(
            path,
            {
                'stage_id': self.stage_id,
                'key': key,
                'request': request,
                'request_sha256': request_sha,
                'result': result,
                'result_sha256': result_sha,
            },
        )
        self._emit(
            'checkpoint_saved', key=key, request_sha256=request_sha, result_sha256=result_sha
        )
        return result


def _condition_request(condition: Condition) -> dict[str, object]:
    """Conditionをリクエスト用辞書にする。"""
    return {
        'label': condition.label,
        'candidate': condition.candidate,
        'tt': _tt_dict(condition.tt),
        'ordering': condition.ordering,
        'endgame': None
        if condition.endgame is None
        else {
            'threshold': condition.endgame.threshold,
            'use_tt': condition.endgame.use_tt,
            'ordering': condition.endgame.ordering,
            'stable_bounds': condition.endgame.stable_bounds,
            'budget_ns': condition.endgame.budget_ns,
        },
        'allocation': None
        if condition.allocation is None
        else {
            'predictive_factor': condition.allocation.predictive_factor,
            'single_move_fast': condition.allocation.single_move_fast,
        },
    }


def _run_conditions(
    context: _Context,
    conditions: Sequence[Condition],
    positions: Sequence[Any],
    *,
    policy: timed_search.ResponsePolicy,
    limit_ns: int | None,
) -> dict[str, Any]:
    """条件を局面ごとに巡回交互実行し、既存形式の集計を返す。"""
    if not conditions:
        raise ValueError('paired_tasks_required')
    labels = [condition.label for condition in conditions]
    if len(set(labels)) != len(labels):
        raise ValueError('paired_task_labels_must_be_unique')
    target = policy.target_ns
    state: dict[str, dict[str, Any]] = {}
    for label in labels:
        state[label] = {
            'total_nodes': 0,
            'total_leaves': 0,
            'total_elapsed_ns': 0,
            'max_elapsed_ns': 0,
            'depths': [],
            'regrets': [],
            'top1_hits': 0,
            'timeouts_target': 0,
            'timeouts_limit': 0,
            'tt_stats_list': [],
            'selection': [],
            'per_position': [],
            'by_stage': {
                'early': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
                'mid': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
                'late': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
            },
            'endgame_attempted': 0,
            'endgame_exact_completed': 0,
            'endgame_nodes': 0,
            'endgame_elapsed_ns': 0,
            'endgame_tt_hits': 0,
            'endgame_tt_stores': 0,
            'endgame_reasons': {},
            'single_legal_moves': 0,
            'terminal_or_no_move': 0,
            'passe_count': 0,
        }
    orders: list[list[str]] = []
    for item_index, item in enumerate(positions):
        board = item.example.board
        rows = board.to_rows()
        moves = tuple(referee.legal_moves(rows, 'B'))
        scores = {move: value for move, value in item.candidates}
        best_score = max(scores.values())
        bucket = common._stage_bucket(_occupied(board))
        order = [(item_index + offset) % len(conditions) for offset in range(len(conditions))]
        orders.append([labels[index] for index in order])
        for task_index in order:
            condition = conditions[task_index]
            evaluator, controller = context.evaluator(condition.candidate)
            cell = state[condition.label]
            stats = (
                ai_engine.TTDiagnostics(capacity=condition.tt.capacity)
                if condition.tt.capacity
                else None
            )
            started = time.perf_counter_ns()
            outcome = runtime.search_position(
                rows,
                'B',
                moves,
                evaluator,
                controller=controller,
                policy=policy,
                limit_ns=limit_ns,
                tt=condition.tt,
                tt_stats=stats,
                move_ordering=condition.ordering,
                endgame=condition.endgame,
                allocation=condition.allocation,
                command_received_ns=started,
                clock=time.perf_counter_ns,
            )
            res = outcome.result
            elapsed_ns = outcome.elapsed_ns
            if stats is not None:
                cell['tt_stats_list'].append(stats)
            if elapsed_ns > target:
                cell['timeouts_target'] += 1
            if limit_ns is not None and elapsed_ns > limit_ns:
                cell['timeouts_limit'] += 1
            cell['max_elapsed_ns'] = max(int(cell['max_elapsed_ns']), elapsed_ns)
            selected = res.move
            if selected is None or selected not in scores:
                raise ValueError(f'illegal_or_empty_move: {selected}')
            selected_score = scores[selected]
            regret = float(best_score - selected_score)
            hit = 1.0 if selected_score == best_score else 0.0
            cell['total_nodes'] += res.nodes
            cell['total_leaves'] += res.leaves
            cell['total_elapsed_ns'] += elapsed_ns
            cell['depths'].append(res.completed_depth)
            cell['regrets'].append(regret)
            cell['top1_hits'] += int(hit)
            cell['selection'].append([list(selected), res.value, res.completed_depth, regret])
            if outcome.endgame_attempted:
                cell['endgame_attempted'] += 1
                cell['endgame_nodes'] += outcome.endgame_nodes
                cell['endgame_elapsed_ns'] += outcome.endgame_elapsed_ns
                cell['endgame_tt_hits'] += outcome.endgame_tt_hits
                cell['endgame_tt_stores'] += outcome.endgame_tt_stores
                if outcome.endgame_reason is not None:
                    reasons = cast(dict[str, int], cell['endgame_reasons'])
                    reasons[outcome.endgame_reason] = reasons.get(outcome.endgame_reason, 0) + 1
            if outcome.endgame_completed:
                cell['endgame_exact_completed'] += 1
            if res.stop_reason == 'single_legal_move':
                cell['single_legal_moves'] += 1
            if res.stop_reason == 'no_legal_move':
                cell['terminal_or_no_move'] += 1
            cell['passe_count'] += res.passes
            cell['per_position'].append(
                {
                    'index': item_index,
                    'elapsed_ns': elapsed_ns,
                    'nodes': res.nodes,
                    'leaves': res.leaves,
                    'completed_depth': res.completed_depth,
                    'regret': regret,
                    'value': res.value,
                    'move': list(selected),
                    'stop_reason': res.stop_reason,
                    'passes': res.passes,
                    'cutoffs': res.cutoffs,
                    'endgame_attempted': outcome.endgame_attempted,
                    'endgame_completed': outcome.endgame_completed,
                    'endgame_nodes': outcome.endgame_nodes,
                    'endgame_reason': outcome.endgame_reason,
                    'endgame_margin': outcome.endgame_margin,
                    'endgame_elapsed_ns': outcome.endgame_elapsed_ns,
                }
            )
            cell['by_stage'][bucket]['regret'].append(regret)
            cell['by_stage'][bucket]['top1'].append(hit)
            cell['by_stage'][bucket]['depth'].append(float(res.completed_depth))
            cell['by_stage'][bucket]['nodes'].append(float(res.nodes))
    results: dict[str, Any] = {}
    for condition in conditions:
        evaluator, _controller = context.evaluator(condition.candidate)
        cell = state[condition.label]
        depths = cast(list[int], cell['depths'])
        regrets = cast(list[float], cell['regrets'])
        total_elapsed_ns = int(cell['total_elapsed_ns'])
        elapsed_s = total_elapsed_ns / 1_000_000_000
        by_stage = cast(dict[str, dict[str, list[float]]], cell['by_stage'])
        stage_summary = {
            key: {
                'positions': len(value['regret']),
                'regret': sum(value['regret']) / len(value['regret']) if value['regret'] else 0.0,
                'top1': sum(value['top1']) / len(value['top1']) if value['top1'] else 0.0,
                'mean_depth': sum(value['depth']) / len(value['depth']) if value['depth'] else 0.0,
                'mean_nodes': sum(value['nodes']) / len(value['nodes']) if value['nodes'] else 0.0,
            }
            for key, value in by_stage.items()
        }
        attempted = int(cell['endgame_attempted'])
        completed = int(cell['endgame_exact_completed'])
        entry = {
            **evaluator.metadata(),
            'candidate': condition.candidate,
            'tt': {'name': condition.tt.name, **condition.tt.kwargs()},
            'ordering': condition.ordering,
            'endgame': None
            if condition.endgame is None
            else {
                'threshold': condition.endgame.threshold,
                'use_tt': condition.endgame.use_tt,
                'ordering': condition.endgame.ordering,
                'stable_bounds': condition.endgame.stable_bounds,
                'budget_ns': condition.endgame.budget_ns,
            },
            'allocation': None
            if condition.allocation is None
            else {
                'predictive_factor': condition.allocation.predictive_factor,
                'single_move_fast': condition.allocation.single_move_fast,
            },
            'positions': len(positions),
            'total_elapsed_seconds': elapsed_s,
            'mean_elapsed_ms': (total_elapsed_ns / len(positions)) / 1_000_000,
            'max_elapsed_ms': int(cell['max_elapsed_ns']) / 1_000_000,
            'timeouts_over_target': int(cell['timeouts_target']),
            'timeouts_over_limit': int(cell['timeouts_limit']),
            'total_nodes': int(cell['total_nodes']),
            'total_leaves': int(cell['total_leaves']),
            'nps': int(cell['total_nodes']) / elapsed_s if elapsed_s > 0 else 0.0,
            'mean_depth': sum(depths) / len(depths),
            'min_depth': min(depths),
            'max_depth': max(depths),
            'depth_histogram': {str(depth): depths.count(depth) for depth in sorted(set(depths))},
            'regret': sum(regrets) / len(regrets),
            'top1_accuracy': int(cell['top1_hits']) / len(positions),
            'by_stage': stage_summary,
            'selection': cell['selection'],
            'selection_sha256': common.canonical_digest(cell['selection']),
            'tt_stats': (
                common._sum_tt(
                    cast(list[ai_engine.TTDiagnostics], cell['tt_stats_list']),
                    condition.tt.capacity,
                )
                if cell['tt_stats_list']
                else None
            ),
            'peak_working_set_bytes': common.peak_working_set_bytes(),
            'per_position': cell['per_position'],
            'endgame_attempted': attempted,
            'endgame_exact_completed': completed,
            'endgame_completion_rate': completed / attempted if attempted else None,
            'endgame_nodes': int(cell['endgame_nodes']),
            'endgame_elapsed_seconds': int(cell['endgame_elapsed_ns']) / 1_000_000_000,
            'endgame_tt_hits': int(cell['endgame_tt_hits']),
            'endgame_tt_stores': int(cell['endgame_tt_stores']),
            'endgame_reasons': cell['endgame_reasons'],
            'single_legal_moves': int(cell['single_legal_moves']),
            'terminal_or_no_move': int(cell['terminal_or_no_move']),
            'passes': int(cell['passe_count']),
        }
        results[condition.label] = entry
    return {
        'labels': labels,
        'execution_order_by_position': orders,
        'results': results,
    }


def _paired_task_i2(
    context: _Context,
    key: str,
    conditions: Sequence[Condition],
    positions: Sequence[Any],
    *,
    suite_name: str,
    policy: timed_search.ResponsePolicy,
    limit_ns: int | None,
) -> dict[str, Any]:
    """リクエスト照合付きで条件別探索を実行しチェックポイントへ保存する。"""
    request: dict[str, object] = {
        'kind': 'paired_search_i2',
        'suite': suite_name,
        'positions': len(positions),
        'conditions': [_condition_request(condition) for condition in conditions],
        'order_rotation': 'cyclic_by_position_index',
    }

    def run() -> dict[str, Any]:
        return _run_conditions(context, conditions, positions, policy=policy, limit_ns=limit_ns)

    return context.task(key, request, run)


def _suite_info(context: _Context, suite: str) -> tuple[str, Sequence[Any], Any, int | None]:
    """スイート名から固定集合・policy・上限nsを返す。"""
    if suite == 'fixed_d4':
        return 'fixed_d4', context.val_200, common.d4_policy(), None
    if suite == 'fixed_d6':
        return 'fixed_d6', context.val_200, common.d6_policy(), None
    if suite == 'timed_6_5s':
        return 'timed_6_5s', context.val_24, common.time65_policy(), 6_500_000_000
    if suite == 'timed_9_0s':
        return 'timed_9_0s', context.val_24, common.time90_policy(), None
    if suite == 'timed_6_5s_val144':
        return 'timed_6_5s_val144', context.val_144, common.time65_policy(), 6_500_000_000
    if suite == 'timed_9_0s_val144':
        return 'timed_9_0s_val144', context.val_144, common.time90_policy(), None
    raise ValueError(f'unknown_suite: {suite}')


def _compact(result: dict[str, Any]) -> dict[str, Any]:
    """要約に必要な集計項目だけを抜き出す。"""
    keys = (
        'positions',
        'total_elapsed_seconds',
        'mean_elapsed_ms',
        'max_elapsed_ms',
        'timeouts_over_target',
        'timeouts_over_limit',
        'total_nodes',
        'total_leaves',
        'nps',
        'mean_depth',
        'min_depth',
        'max_depth',
        'depth_histogram',
        'regret',
        'top1_accuracy',
        'by_stage',
        'tt_stats',
        'peak_working_set_bytes',
        'candidate_id',
        'candidate',
        'table_bytes',
        'model_size_bytes',
        'endgame',
        'allocation',
        'ordering',
        'tt',
        'note',
        'derived_config_sha256',
        'endgame_attempted',
        'endgame_exact_completed',
        'endgame_completion_rate',
        'endgame_nodes',
        'endgame_elapsed_seconds',
        'endgame_tt_hits',
        'endgame_tt_stores',
        'endgame_reasons',
        'single_legal_moves',
        'terminal_or_no_move',
        'passes',
    )
    return {key: result[key] for key in keys if key in result}


def _baseline_condition(label: str = 'integration1_best') -> Condition:
    """integration1_bestの探索条件を作る。"""
    finalist = _finalist()
    return Condition(
        label,
        str(finalist['candidate_id']),
        _tt_from_spec(cast(dict[str, Any], finalist['tt'])),
        str(finalist['ordering']),
    )


def _compare_search(
    base: dict[str, Any],
    other: dict[str, Any],
    *,
    seed: int,
    resamples: int,
    include_stage: bool = False,
) -> dict[str, Any]:
    """2条件の探索結果を比較した辞書を返す。"""
    base_per = cast(list[dict[str, Any]], base['per_position'])
    other_per = cast(list[dict[str, Any]], other['per_position'])
    ratios = [
        float(right['elapsed_ns']) / max(1.0, float(left['elapsed_ns']))
        for left, right in zip(base_per, other_per, strict=True)
    ]
    out: dict[str, Any] = {
        'delta_elapsed_seconds': other['total_elapsed_seconds'] - base['total_elapsed_seconds'],
        'elapsed_ratio': other['total_elapsed_seconds'] / base['total_elapsed_seconds'],
        'paired_time_ratio_geomean': math.exp(
            sum(math.log(max(1e-12, value)) for value in ratios) / len(ratios)
        ),
        'paired_time_ratio_median': statistics.median(ratios),
        'delta_nodes': other['total_nodes'] - base['total_nodes'],
        'delta_leaves': other['total_leaves'] - base['total_leaves'],
        'delta_regret': other['regret'] - base['regret'],
        'delta_top1': other['top1_accuracy'] - base['top1_accuracy'],
        'delta_mean_depth': other['mean_depth'] - base['mean_depth'],
        'selection_same': other['selection'] == base['selection'],
        'paired_time_ratio_bootstrap': _bootstrap_ratio(
            [float(row['elapsed_ns']) for row in other_per],
            [float(row['elapsed_ns']) for row in base_per],
            seed=seed,
            resamples=resamples,
        ),
        'delta_endgame_completed': other['endgame_exact_completed']
        - base['endgame_exact_completed'],
    }
    if include_stage:
        out['by_stage'] = {
            bucket: {
                'delta_regret': other['by_stage'][bucket]['regret']
                - base['by_stage'][bucket]['regret'],
                'delta_top1': other['by_stage'][bucket]['top1'] - base['by_stage'][bucket]['top1'],
                'delta_mean_depth': other['by_stage'][bucket]['mean_depth']
                - base['by_stage'][bucket]['mean_depth'],
                'other_regret': other['by_stage'][bucket]['regret'],
                'base_regret': base['by_stage'][bucket]['regret'],
            }
            for bucket in ('early', 'mid', 'late')
        }
    return out


def _stage_a(root: Path) -> None:
    """固定資産・integration1_bestを照合し、9秒TT/Root PVの併用を診断する。"""
    context = _Context(root, 'a')
    config = context.config
    candidate_hashes: dict[str, str] = {}
    for key in ('candidate_e_65s_zip_sha256', 'candidate_e_90s_zip_sha256'):
        suffix = '65s' if '65s' in key else '90s'
        path = ROOT / f'submissions/candidate-e/ranger-candidate-e-{suffix}.zip'
        expected = str(config['baseline']['frozen_candidate_e'][key])
        actual = common.sha256_file(path)
        if actual != expected:
            raise ValueError(f'candidate_e_zip_mismatch: {key}: {actual}')
        candidate_hashes[key] = actual
    raw = _load_json(common.L4_PATH)
    rows = cast(list[list[int]], raw['models']['l4'])
    nonzero = sum(1 for row in rows for value in row if value != 0)
    total = sum(len(row) for row in rows)
    if total != 780 or nonzero != 780:
        raise ValueError(f'l4_nonzero_check_failed: {nonzero}/{total}')
    ordering, base_tt = _condition_tt_specs(context)
    conditions: list[Condition] = []
    for spec in cast(list[dict[str, Any]], config['stages']['A']['supplement_conditions']):
        tt_name = str(spec['tt'])
        tt = common.TT_OFF if tt_name == 'off' else _tt_from_spec(base_tt)
        conditions.append(
            Condition(
                str(spec['label']),
                str(spec['candidate']),
                tt,
                str(spec['ordering']),
            )
        )
    supplements: dict[str, Any] = {}
    seed = int(config['seeds']['bootstrap_ci'])
    resamples = int(config['seeds']['bootstrap_resamples'])
    for suite in ('timed_6_5s', 'timed_9_0s'):
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        paired = _paired_task_i2(
            context,
            f'paired__a__{suite}',
            conditions,
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        base = cast(dict[str, Any], results['final_tt_rootpv'])
        base_per = cast(list[dict[str, Any]], base['per_position'])
        comparisons: dict[str, Any] = {}
        for label in ('no_tt', 'tt_d3'):
            other = cast(dict[str, Any], results[label])
            other_per = cast(list[dict[str, Any]], other['per_position'])
            changed = [
                {
                    'index': left['index'],
                    'final_move': left['move'],
                    'other_move': right['move'],
                    'final_regret': left['regret'],
                    'other_regret': right['regret'],
                    'final_depth': left['completed_depth'],
                    'other_depth': right['completed_depth'],
                    'final_value': left['value'],
                    'other_value': right['value'],
                }
                for left, right in zip(base_per, other_per, strict=True)
                if left['move'] != right['move'] or left['regret'] != right['regret']
            ]
            comparison = _compare_search(base, other, seed=seed, resamples=resamples)
            comparison['changed_positions'] = changed
            comparison['changed_count'] = len(changed)
            comparisons[label] = comparison
        supplements[suite] = {
            'results': {label: _compact(result) for label, result in results.items()},
            'per_position': {label: result['per_position'] for label, result in results.items()},
            'comparisons_to_final': comparisons,
        }
    payload = {
        'stage_id': f'{STAGE_ID}:a',
        'experiment_id': config['experiment_id'],
        'config_sha256': common.sha256_file(CONFIG_PATH),
        'assets': context.assets,
        'candidate_e_zip_sha256': candidate_hashes,
        'l4_rows': len(rows),
        'l4_coefficients': total,
        'l4_nonzero': nonzero,
        'integration1_best': context.finalist,
        'sources': context.sources,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'pinned_cpu_mask': common.pin_single_cpu(),
        'supplements': supplements,
    }
    _write(root / 'stage_a.json', payload)


def _condition_tt_specs(context: _Context) -> tuple[str, dict[str, Any]]:
    """基準OrderingとTT設定を返す。"""
    return (
        str(context.finalist['ordering']),
        cast(dict[str, Any], context.finalist['tt']),
    )


def _eval_cost_i2(
    context: _Context, evaluators: Sequence[common.CandidateEvaluator], rounds: int = 20
) -> dict[str, Any]:
    """評価器ごとの葉・マスク付き評価費用を交互ラウンドで測る。"""
    boards = [
        (item.example.board, 'B', item.example.board.legal_mask('B')) for item in context.val_200
    ]
    for evaluator in evaluators:
        for board, turn, mask in boards[:20]:
            evaluator.masked(board, turn, mask)
            evaluator.leaf(board, turn)
    repeats = 3
    raw: dict[str, dict[str, list[float]]] = {
        evaluator.candidate_id: {'masked_s': [], 'leaf_s': []} for evaluator in evaluators
    }

    def time_masked(evaluator: common.CandidateEvaluator) -> float:
        started = time.perf_counter()
        for _ in range(repeats):
            for board, turn, mask in boards:
                evaluator.masked(board, turn, mask)
        return time.perf_counter() - started

    def time_leaf(evaluator: common.CandidateEvaluator) -> float:
        started = time.perf_counter()
        for _ in range(repeats):
            for board, turn, _mask in boards:
                evaluator.leaf(board, turn)
        return time.perf_counter() - started

    for round_index in range(rounds):
        order = list(evaluators)
        if round_index % 2 == 1:
            order.reverse()
        for evaluator in order:
            raw[evaluator.candidate_id]['masked_s'].append(time_masked(evaluator))
            raw[evaluator.candidate_id]['leaf_s'].append(time_leaf(evaluator))
    baseline = evaluators[0].candidate_id
    summary: dict[str, Any] = {}
    for evaluator in evaluators:
        data = raw[evaluator.candidate_id]
        total_evals = repeats * len(boards)
        item: dict[str, Any] = {
            **evaluator.metadata(),
            'positions': len(boards),
            'repeats': repeats,
            'rounds': rounds,
            'masked_us_median': float(
                statistics.median(value / total_evals * 1_000_000 for value in data['masked_s'])
            ),
            'leaf_us_median': float(
                statistics.median(value / total_evals * 1_000_000 for value in data['leaf_s'])
            ),
            'masked_us_rounds': [value / total_evals * 1_000_000 for value in data['masked_s']],
            'leaf_us_rounds': [value / total_evals * 1_000_000 for value in data['leaf_s']],
        }
        if evaluator.candidate_id != baseline:
            base_data = raw[baseline]
            masked_ratios = [
                current / base
                for current, base in zip(data['masked_s'], base_data['masked_s'], strict=True)
            ]
            leaf_ratios = [
                current / base
                for current, base in zip(data['leaf_s'], base_data['leaf_s'], strict=True)
            ]
            item['paired_masked_ratio_median'] = statistics.median(masked_ratios)
            item['paired_leaf_ratio_median'] = statistics.median(leaf_ratios)
            item['paired_masked_ratio_geomean'] = math.exp(
                sum(math.log(value) for value in masked_ratios) / len(masked_ratios)
            )
            item['paired_leaf_ratio_geomean'] = math.exp(
                sum(math.log(value) for value in leaf_ratios) / len(leaf_ratios)
            )
        summary[evaluator.candidate_id] = item
    return {'baseline': baseline, 'summary': summary, 'raw_seconds': raw}


def _mismatch_stats(
    reference: common.CandidateEvaluator,
    candidate: common.CandidateEvaluator,
    boards: Sequence[tuple[BitPosition, str]],
) -> dict[str, Any]:
    """非完全一致候補の差分数を返す。"""
    mismatches = 0
    max_abs = 0.0
    total_abs = 0.0
    cases = 0
    for board, turn in boards:
        ref = reference.leaf(board, turn)
        got = candidate.leaf(board, turn)
        diff = abs(got - ref)
        total_abs += diff
        max_abs = max(max_abs, diff)
        cases += 1
        if got != ref:
            mismatches += 1
    return {
        'cases': cases,
        'mismatches': mismatches,
        'match_rate': (cases - mismatches) / cases if cases else None,
        'max_abs_error': max_abs,
        'mean_abs_error': total_abs / cases if cases else None,
    }


def _stage_b(root: Path) -> None:
    """高速パターン評価器と量子化を全検証条件で比較する。"""
    context = _Context(root, 'b')
    config = context.config
    candidates = [str(item) for item in cast(list[str], config['stages']['B']['candidates'])]
    evaluators = [context.evaluator(candidate_id)[0] for candidate_id in candidates]
    cost = _eval_cost_i2(context, evaluators)
    boards = _exactness_boards(context)
    exactness: dict[str, Any] = {}
    for ref_id, cand_id in cast(list[list[str]], config['stages']['B']['exactness_pairs']):
        reference = context.evaluator(ref_id)[0]
        candidate = context.evaluator(cand_id)[0]
        result = common.exactness_check(reference, candidate, boards)
        if not result['exact_match']:
            result['mismatch_stats'] = _mismatch_stats(reference, candidate, boards)
        exactness[f'{ref_id}__vs__{cand_id}'] = result
    ordering, tt_spec = _condition_tt_specs(context)
    tt = _tt_from_spec(tt_spec)
    seed = int(config['seeds']['bootstrap_ci'])
    resamples = int(config['seeds']['bootstrap_resamples'])
    conditions = [
        Condition(candidate_id, candidate_id, tt, ordering) for candidate_id in candidates
    ]
    fixed: dict[str, Any] = {}
    comparisons: dict[str, Any] = {}
    for suite in ('fixed_d4', 'fixed_d6'):
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        paired = _paired_task_i2(
            context,
            f'paired__b__{suite}',
            conditions,
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        fixed[suite] = {label: _compact(result) for label, result in results.items()}
        comp: dict[str, Any] = {}
        base = cast(dict[str, Any], results[candidates[0]])
        for candidate_id in candidates[1:]:
            other = cast(dict[str, Any], results[candidate_id])
            comparison = _compare_search(base, other, seed=seed, resamples=resamples)
            comparison['selection_same'] = other['selection'] == base['selection']
            comp[candidate_id] = comparison
        comparisons[suite] = comp
    timed: dict[str, Any] = {}
    for suite in ('timed_6_5s', 'timed_9_0s'):
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        paired = _paired_task_i2(
            context,
            f'paired__b__{suite}',
            conditions,
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        timed[suite] = {label: _compact(result) for label, result in results.items()}
        base = cast(dict[str, Any], results[candidates[0]])
        comparisons[suite] = {
            candidate_id: _compare_search(
                base,
                cast(dict[str, Any], results[candidate_id]),
                seed=seed,
                resamples=resamples,
                include_stage=True,
            )
            for candidate_id in candidates[1:]
        }
    payload = {
        'stage_id': f'{STAGE_ID}:b',
        'experiment_id': config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'eval_cost': cost,
        'exactness_board_count': len(boards),
        'exactness': exactness,
        'fixed': fixed,
        'timed': timed,
        'comparisons': comparisons,
    }
    _write(root / 'stage_b.json', payload)


def _switch_exactness(
    context: _Context,
    candidate: str | dict[str, Any],
    boards: Sequence[tuple[BitPosition, str]],
) -> dict[str, Any]:
    """Stage C切替評価器を明示的な成分選択と全検証集合で照合する。"""
    evaluator, controller = context.evaluator(candidate)
    if controller is None:
        raise ValueError('switch_controller_missing')
    candidate_id = evaluator.candidate_id
    leaf_mismatches = 0
    masked_mismatches = 0
    boundary_counts: dict[str, int] = {}
    boundary_mismatches: dict[str, int] = {}
    for board, turn in boards:
        stones = _occupied(board)
        if controller.mode == 'root':
            controller.select_root(board)
            expected = controller.components[controller.chosen(stones)]
        else:
            expected = controller.components[controller.chosen(stones)]
        mask = board.legal_mask(turn)
        ref_leaf = expected.leaf(board, turn)
        got_leaf = evaluator.leaf(board, turn)
        ref_masked = expected.masked(board, turn, mask)
        got_masked = evaluator.masked(board, turn, mask)
        if got_leaf != ref_leaf:
            leaf_mismatches += 1
        if got_masked != ref_masked:
            masked_mismatches += 1
        for bound in controller.bounds:
            if stones in (bound, bound + 1):
                key = f'{bound}:{stones}'
                boundary_counts[key] = boundary_counts.get(key, 0) + 1
                if got_leaf != ref_leaf or got_masked != ref_masked:
                    boundary_mismatches[key] = boundary_mismatches.get(key, 0) + 1
    return {
        'candidate_id': candidate_id,
        'mode': controller.mode,
        'bounds': list(controller.bounds),
        'components': [component.candidate_id for component in controller.components],
        'cases': len(boards),
        'leaf_mismatches': leaf_mismatches,
        'masked_mismatches': masked_mismatches,
        'exact_match': leaf_mismatches == 0 and masked_mismatches == 0,
        'boundary_stones_cases': boundary_counts,
        'boundary_stones_mismatches': boundary_mismatches,
    }


def _stage_c(root: Path) -> None:
    """根固定と葉切替の評価器候補を正確性・固定探索・時間探索で比較する。"""
    context = _Context(root, 'c')
    config = context.config
    specs = cast(list[dict[str, Any]], config['stages']['C']['candidates'])
    candidates = [str(spec['id']) for spec in specs]
    boards = _exactness_boards(context)
    exactness = {
        candidate_id: _switch_exactness(context, candidate_id, boards)
        for candidate_id in candidates
    }
    for candidate_id in candidates:
        if not exactness[candidate_id]['exact_match']:
            raise ValueError(f'switch_exactness_failed: {candidate_id}')
    base_candidate = 'eval1b_l4_fast'
    ordering, tt_spec = _condition_tt_specs(context)
    tt = _tt_from_spec(tt_spec)
    seed = int(config['seeds']['bootstrap_ci'])
    resamples = int(config['seeds']['bootstrap_resamples'])
    condition_ids = [base_candidate] + candidates
    conditions = [
        Condition(candidate_id, candidate_id, tt, ordering) for candidate_id in condition_ids
    ]
    fixed: dict[str, Any] = {}
    comparisons: dict[str, Any] = {}
    for suite in ('fixed_d4', 'fixed_d6'):
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        paired = _paired_task_i2(
            context,
            f'paired__c__{suite}',
            conditions,
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        fixed[suite] = {label: _compact(result) for label, result in results.items()}
        base = cast(dict[str, Any], results[base_candidate])
        comp: dict[str, Any] = {}
        for candidate_id in candidates:
            comp[candidate_id] = _compare_search(
                base,
                cast(dict[str, Any], results[candidate_id]),
                seed=seed,
                resamples=resamples,
            )
        comparisons[suite] = comp
    # TTと境界の整合性: 同じ明示切替規則のTT無効との固定D4一致を確認する。
    tt_consistency: dict[str, Any] = {}
    tt_off = common.TT_OFF
    for candidate_id in candidates:
        conditions_tt = [
            Condition('tt_on', candidate_id, tt, 'adap-d3-ekh-m1'),
            Condition('tt_off', candidate_id, tt_off, 'adap-d3-ekh-m1'),
        ]
        paired = _paired_task_i2(
            context,
            f'paired__c__ttcheck__{candidate_id}',
            conditions_tt,
            context.val_24,
            suite_name='fixed_d4_val24',
            policy=common.d4_policy(),
            limit_ns=None,
        )
        results = cast(dict[str, Any], paired['results'])
        on_sel = cast(list[list[Any]], results['tt_on']['selection'])
        off_sel = cast(list[list[Any]], results['tt_off']['selection'])
        value_mismatches = [
            index
            for index, (left, right) in enumerate(zip(on_sel, off_sel, strict=True))
            if left[1] != right[1]
        ]
        move_mismatches = [
            index
            for index, (left, right) in enumerate(zip(on_sel, off_sel, strict=True))
            if left[0] != right[0]
        ]
        tt_consistency[candidate_id] = {
            'positions': len(on_sel),
            'value_mismatch_indices': value_mismatches,
            'move_mismatch_indices': move_mismatches,
            'regret_delta': results['tt_on']['regret'] - results['tt_off']['regret'],
            'selection_value_consistent': not value_mismatches,
            'selection_identical': not move_mismatches,
        }
    # 時間探索は固定D6の基準比2倍以内・timeout 0の上位3件と基準を進める。
    base_fixed = cast(dict[str, Any], fixed['fixed_d6'][base_candidate])
    base_total = float(base_fixed['total_elapsed_seconds'])
    ranked = sorted(
        candidates,
        key=lambda cid: float(
            cast(dict[str, Any], fixed['fixed_d6'][cid])['total_elapsed_seconds']
        ),
    )
    eligible = [
        cid
        for cid in ranked
        if int(cast(dict[str, Any], fixed['fixed_d6'][cid])['timeouts_over_target']) == 0
        and int(cast(dict[str, Any], fixed['fixed_d6'][cid])['timeouts_over_limit']) == 0
        and float(cast(dict[str, Any], fixed['fixed_d6'][cid])['total_elapsed_seconds'])
        <= 2.0 * base_total
    ]
    promoted = [base_candidate] + [cid for cid in eligible[:3] if cid != base_candidate]
    promoted_conditions = [Condition(cid, cid, tt, ordering) for cid in promoted]
    timed: dict[str, Any] = {}
    timed_comparisons: dict[str, Any] = {}
    for suite in ('timed_6_5s', 'timed_9_0s'):
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        paired = _paired_task_i2(
            context,
            f'paired__c__{suite}',
            promoted_conditions,
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        timed[suite] = {label: _compact(result) for label, result in results.items()}
        base = cast(dict[str, Any], results[base_candidate])
        timed_comparisons[suite] = {
            cid: _compare_search(
                base,
                cast(dict[str, Any], results[cid]),
                seed=seed,
                resamples=resamples,
                include_stage=True,
            )
            for cid in promoted
            if cid != base_candidate
        }
    payload = {
        'stage_id': f'{STAGE_ID}:c',
        'experiment_id': config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'candidates': specs,
        'exactness': exactness,
        'tt_consistency': tt_consistency,
        'base_fixed_d6': _compact(base_fixed),
        'fixed': fixed,
        'comparisons': comparisons,
        'promotion_rule': 'zero timeouts, <=2x baseline fixed D6 elapsed, top 3 elapsed among candidates plus baseline',
        'promoted_timed': promoted,
        'timed': timed,
        'timed_comparisons': timed_comparisons,
    }
    _write(root / 'stage_c.json', payload)


def _endgame_suite(
    context: _Context,
    positions: Sequence[Any],
    variants: Sequence[dict[str, Any]],
    *,
    deadline_seconds: float,
    collect_root_values: bool = False,
) -> dict[str, Any]:
    """終盤ソルバの個別変種を評価集合で実行する。"""
    results: dict[str, Any] = {}
    for variant in variants:
        vid = str(variant['id'])
        rows: list[dict[str, Any]] = []
        total_nodes = 0
        total_time = 0.0
        total_elapsed_ns = 0
        completed = 0
        for index, item in enumerate(positions):
            board = item.example.board
            empties = 64 - _occupied(board)
            started = time.perf_counter_ns()
            deadline = started + int(deadline_seconds * 1_000_000_000)
            result = solve_endgame(
                board,
                'B',
                use_tt=bool(variant['use_tt']),
                ordering=cast(Any, str(variant['ordering'])),
                stable_bounds=bool(variant['stable_bounds']),
                collect_root_values=collect_root_values,
                deadline_ns=deadline,
                clock=time.perf_counter_ns,
            )
            elapsed_ns = time.perf_counter_ns() - started
            total_nodes += result.nodes
            total_elapsed_ns += elapsed_ns
            total_time += elapsed_ns / 1_000_000_000
            if result.completed:
                completed += 1
            rows.append(
                {
                    'index': index,
                    'empties': empties,
                    'completed': result.completed,
                    'reason': result.reason,
                    'best_move': list(result.best_move) if result.best_move else None,
                    'margin': result.margin,
                    'wdl': result.wdl,
                    'nodes': result.nodes,
                    'leaves': result.leaves,
                    'cutoffs': result.cutoffs,
                    'tt_hits': result.tt_hits,
                    'tt_stores': result.tt_stores,
                    'elapsed_ns': elapsed_ns,
                    'root_move_values': result.root_move_values,
                    'optimal_moves': list(result.optimal_moves),
                }
            )
        by_empties: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = str(row['empties'])
            bucket = by_empties.setdefault(
                key,
                {
                    'positions': 0,
                    'completed': 0,
                    'total_ns': 0,
                    'total_nodes': 0,
                    'tt_hits': 0,
                    'cutoffs': 0,
                },
            )
            bucket['positions'] += 1
            bucket['completed'] += int(bool(row['completed']))
            bucket['total_ns'] += row['elapsed_ns']
            bucket['total_nodes'] += row['nodes']
            bucket['tt_hits'] += row['tt_hits']
            bucket['cutoffs'] += row['cutoffs']
        results[vid] = {
            'variant': variant,
            'positions': len(rows),
            'completed': completed,
            'completion_rate': completed / len(rows) if rows else 0.0,
            'total_elapsed_seconds': total_time,
            'total_nodes': total_nodes,
            'mean_nodes': total_nodes / len(rows) if rows else 0.0,
            'mean_elapsed_ms': (total_elapsed_ns / len(rows)) / 1_000_000 if rows else 0.0,
            'by_empties': by_empties,
            'rows': rows,
        }
    return results


def _oracle_consistency(context: _Context) -> dict[str, Any]:
    """空き8以下の既存357局面で既存oracleと新ソルバの完全一致を確認する。"""
    from tools.search_quality import exact_endgame

    variants = cast(list[dict[str, Any]], context.config['stages']['D']['variants'])
    records: list[dict[str, Any]] = []
    mismatch_count = 0
    for index, item in enumerate(context.val_357):
        board = item.example.board
        rows = board.to_rows()
        ref = exact_endgame(rows, 'B', max_empties=8)
        variant_checks: dict[str, Any] = {}
        for variant in variants:
            vid = str(variant['id'])
            got = solve_endgame(
                board,
                'B',
                use_tt=bool(variant['use_tt']),
                ordering=cast(Any, str(variant['ordering'])),
                stable_bounds=bool(variant['stable_bounds']),
                collect_root_values=True,
            )
            ok = (
                got.completed
                and got.margin == ref['margin']
                and got.root_move_values == ref['move_values']
            )
            variant_checks[vid] = {
                'completed': got.completed,
                'margin': got.margin,
                'margin_match': got.margin == ref['margin'],
                'root_values_match': got.root_move_values == ref['move_values'],
                'match': ok,
                'nodes': got.nodes,
                'tt_hits': got.tt_hits,
                'best_move_optimal': (
                    got.best_move is not None
                    and f'{got.best_move[0]} {got.best_move[1]}' in ref['optimal_moves']
                ),
            }
            if not ok:
                mismatch_count += 1
        records.append(
            {
                'index': index,
                'reference_margin': ref['margin'],
                'reference_nodes': ref.get('nodes'),
                'variants': variant_checks,
            }
        )
    return {
        'positions': len(records),
        'comparisons': len(records) * len(variants),
        'mismatch_count': mismatch_count,
        'complete_match': mismatch_count == 0,
        'records': records,
    }


def _variant_consistency(data: dict[str, Any]) -> dict[str, Any]:
    """変種間で完了した同一局面の石差・WDL一致を集計する。"""
    by_variant: dict[str, dict[int, dict[str, Any]]] = {}
    for vid, payload in data.items():
        by_variant[vid] = {
            int(row['index']): row for row in cast(list[dict[str, Any]], payload['rows'])
        }
    consistency: dict[str, Any] = {}
    for left_id, left_rows in by_variant.items():
        for right_id, right_rows in by_variant.items():
            if left_id >= right_id:
                continue
            compared = 0
            margin_mismatches: list[int] = []
            move_mismatches: list[int] = []
            for idx, left in left_rows.items():
                right = right_rows[idx]
                if not left['completed'] or not right['completed']:
                    continue
                compared += 1
                if left['margin'] != right['margin'] or left['wdl'] != right['wdl']:
                    margin_mismatches.append(idx)
                elif left['best_move'] != right['best_move']:
                    move_mismatches.append(idx)
            consistency[f'{left_id}__vs__{right_id}'] = {
                'compared': compared,
                'margin_mismatches': margin_mismatches,
                'best_move_differences': move_mismatches,
            }
    return consistency


def _stage_d(root: Path) -> None:
    """終盤専用完全読みを正確性・速度・統合切替で検証する。"""
    context = _Context(root, 'd')
    config = context.config
    stage_cfg = cast(dict[str, Any], config['stages']['D'])
    specs = cast(list[dict[str, Any]], stage_cfg['variants'])
    dense_deadline = float(stage_cfg['dense_deadline_seconds'])
    small_deadline = float(stage_cfg['small_deadline_seconds'])
    oracle_result = context.task(
        'endgame_solver__oracle_consistency',
        {'kind': 'endgame_oracle_consistency', 'positions': len(context.val_357)},
        lambda: _oracle_consistency(context),
    )
    dense = context.task(
        'endgame_solver__dense_variants',
        {
            'kind': 'endgame_solver_dense',
            'positions': len(context.endgame_dense),
            'variants': specs,
            'deadline_seconds': dense_deadline,
            'collect_root_values': False,
        },
        lambda: _endgame_suite(
            context,
            context.endgame_dense,
            specs,
            deadline_seconds=dense_deadline,
            collect_root_values=False,
        ),
    )
    small = context.task(
        'endgame_solver__dense_small',
        {
            'kind': 'endgame_solver_dense',
            'positions': len(context.endgame_small),
            'variants': specs,
            'deadline_seconds': small_deadline,
            'collect_root_values': False,
        },
        lambda: _endgame_suite(
            context,
            context.endgame_small,
            specs,
            deadline_seconds=small_deadline,
            collect_root_values=False,
        ),
    )
    consistency_dense = _variant_consistency(dense)
    consistency_small = _variant_consistency(small)
    ordering, tt_spec = _condition_tt_specs(context)
    tt = _tt_from_spec(tt_spec)
    thresholds = [int(value) for value in cast(list[int], stage_cfg['integration_thresholds'])]
    budgets = cast(dict[str, int], stage_cfg['integration_budgets_ns'])
    seed = int(config['seeds']['bootstrap_ci'])
    resamples = int(config['seeds']['bootstrap_resamples'])
    integrated: dict[str, Any] = {}
    for suite in ('timed_6_5s', 'timed_9_0s'):
        _name, _ignored, policy, limit_ns = _suite_info(context, suite)
        conditions: list[Condition] = [Condition('baseline', 'eval1b_l4_fast', tt, ordering)]
        for threshold in thresholds:
            endgame = runtime.EndgameConfig(
                threshold=threshold,
                use_tt=True,
                ordering='parity-mobility',
                stable_bounds=True,
                budget_ns=int(budgets[str(threshold)]),
            )
            conditions.append(
                Condition(
                    f'endgame_{threshold}',
                    'eval1b_l4_fast',
                    tt,
                    ordering,
                    endgame=endgame,
                )
            )
        paired = _paired_task_i2(
            context,
            f'paired__d__{suite}__switch12',
            conditions,
            context.endgame_switch,
            suite_name=f'{suite}__switch12',
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        base = cast(dict[str, Any], results['baseline'])
        integrated[suite] = {
            'results': {label: _compact(result) for label, result in results.items()},
            'comparisons': {
                label: _compare_search(
                    base, cast(dict[str, Any], result), seed=seed, resamples=resamples
                )
                for label, result in results.items()
                if label != 'baseline'
            },
            'per_position': {label: result['per_position'] for label, result in results.items()},
            'execution_order_by_position': paired['execution_order_by_position'],
        }
    payload = {
        'stage_id': f'{STAGE_ID}:d',
        'experiment_id': config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'oracle_consistency': oracle_result,
        'dense_variants': {
            vid: {key: value for key, value in data.items() if key != 'rows'}
            for vid, data in dense.items()
        },
        'dense_rows': {vid: data['rows'] for vid, data in dense.items()},
        'dense_consistency': consistency_dense,
        'small_variants': {
            vid: {key: value for key, value in data.items() if key != 'rows'}
            for vid, data in small.items()
        },
        'small_rows': {vid: data['rows'] for vid, data in small.items()},
        'small_consistency': consistency_small,
        'integrated': integrated,
    }
    _write(root / 'stage_d.json', payload)


def _micro_positions(context: _Context) -> list[dict[str, Any]]:
    """合法手1つ・終局・パスを含む固定マイクロ検証局面を返す。"""
    cases: list[dict[str, Any]] = []
    seen: set[tuple[int, int, str]] = set()
    one_move_count = 0
    for index, item in enumerate(context.validation):
        board = item.example.board
        board_rows = board.to_rows()
        moves = tuple(referee.legal_moves(board_rows, 'B'))
        if len(moves) == 1:
            key = (board.black, board.white, 'B')
            if key not in seen:
                seen.add(key)
                cases.append(
                    {
                        'id': f'one_move_{index}',
                        'kind': 'single_legal_move',
                        'board': board,
                        'color': 'B',
                        'moves': moves,
                    }
                )
                one_move_count += 1
                if one_move_count >= 4:
                    break
    terminal_board = BitPosition.from_rows(('BBBBBBBB',) * 4 + ('WWWWWWWW',) * 4)
    cases.append(
        {
            'id': 'terminal_full',
            'kind': 'terminal',
            'board': terminal_board,
            'color': 'B',
            'moves': (),
        }
    )
    rows: ai_engine.BoardRows = referee.INITIAL_ROWS
    color = 'B'
    pass_found = 0
    for _ in range(160):
        moves = tuple(referee.legal_moves(rows, color))
        other = 'W' if color == 'B' else 'B'
        if not moves:
            if referee.legal_moves(rows, other):
                board = BitPosition.from_rows(rows)
                key = (board.black, board.white, color)
                if key not in seen and pass_found < 2:
                    seen.add(key)
                    cases.append(
                        {
                            'id': f'pass_{pass_found}',
                            'kind': 'pass',
                            'board': board,
                            'color': color,
                            'moves': (),
                        }
                    )
                    pass_found += 1
                color = other
                continue
        if not moves:
            break
        rows = referee.apply_move(rows, color, moves[0])
        color = other
        if pass_found >= 2 and one_move_count >= 4:
            break
    return cases


def _stage_e(root: Path) -> None:
    """時間配分・終盤切替・反復深化条件を6.5秒/9秒で比較する。"""
    context = _Context(root, 'e')
    config = context.config
    specs = cast(list[dict[str, Any]], config['stages']['E']['variants'])
    ordering, tt_spec = _condition_tt_specs(context)
    tt = _tt_from_spec(tt_spec)
    conditions: list[Condition] = []
    for spec in specs:
        endgame_raw = spec.get('endgame')
        endgame = (
            runtime.EndgameConfig.from_dict(cast(dict[str, Any], endgame_raw))
            if isinstance(endgame_raw, dict)
            else None
        )
        allocation = runtime.AllocationConfig.from_dict(
            cast(dict[str, Any] | None, spec.get('allocation'))
        )
        conditions.append(
            Condition(
                str(spec['id']),
                'eval1b_l4_fast',
                tt,
                ordering,
                endgame=endgame,
                allocation=allocation,
            )
        )
    seed = int(config['seeds']['bootstrap_ci'])
    resamples = int(config['seeds']['bootstrap_resamples'])
    timed: dict[str, Any] = {}
    for suite in ('timed_6_5s', 'timed_9_0s'):
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        paired = _paired_task_i2(
            context,
            f'paired__e__{suite}',
            conditions,
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        base = cast(dict[str, Any], results['baseline'])
        timed[suite] = {
            'results': {label: _compact(result) for label, result in results.items()},
            'comparisons': {
                label: _compare_search(
                    base, cast(dict[str, Any], result), seed=seed, resamples=resamples
                )
                for label, result in results.items()
                if label != 'baseline'
            },
            'per_position': {label: result['per_position'] for label, result in results.items()},
        }
    micro_cases = _micro_positions(context)
    micro_results: dict[str, Any] = {}
    policy65 = common.time65_policy()
    for case in micro_cases:
        board = cast(BitPosition, case['board'])
        color = str(case['color'])
        moves = cast(ai_engine.LegalMoves, case['moves'])
        rows = board.to_rows()
        case_results: dict[str, Any] = {}
        for condition in conditions:
            evaluator, controller = context.evaluator(condition.candidate)
            started = time.perf_counter_ns()
            outcome = runtime.search_position(
                rows,
                color,
                moves,
                evaluator,
                controller=controller,
                policy=policy65,
                limit_ns=6_500_000_000,
                tt=condition.tt,
                tt_stats=None,
                move_ordering=condition.ordering,
                endgame=condition.endgame,
                allocation=condition.allocation,
                command_received_ns=started,
                clock=time.perf_counter_ns,
            )
            case_results[condition.label] = {
                'elapsed_ns': outcome.elapsed_ns,
                'move': list(outcome.result.move) if outcome.result.move is not None else None,
                'stop_reason': outcome.result.stop_reason,
                'completed_depth': outcome.result.completed_depth,
                'nodes': outcome.result.nodes,
                'endgame_attempted': outcome.endgame_attempted,
                'endgame_completed': outcome.endgame_completed,
                'endgame_reason': outcome.endgame_reason,
            }
        micro_results[str(case['id'])] = {
            'kind': case['kind'],
            'color': color,
            'legal_moves': len(moves),
            'conditions': case_results,
        }
    payload = {
        'stage_id': f'{STAGE_ID}:e',
        'experiment_id': config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'conditions': [_condition_request(condition) for condition in conditions],
        'timed': timed,
        'micro_benchmark': micro_results,
    }
    _write(root / 'stage_e.json', payload)


def _finalist_condition(
    context: _Context,
    finalist: dict[str, Any],
    *,
    label: str = 'finalist',
    endgame: runtime.EndgameConfig | None = None,
    allocation: runtime.AllocationConfig | None = None,
    tt: common.TTParameters | None = None,
    ordering: str | None = None,
    use_endgame_field: bool = True,
    use_allocation_field: bool = True,
) -> Condition:
    """finalist.jsonから探索条件を構築する。"""
    candidate = cast(str | dict[str, Any], finalist.get('candidate', finalist.get('candidate_id')))
    tt_value = tt if tt is not None else _tt_from_spec(cast(dict[str, Any], finalist['tt']))
    ordering_value = ordering if ordering is not None else str(finalist['ordering'])
    if endgame is None and use_endgame_field and isinstance(finalist.get('endgame'), dict):
        endgame = runtime.EndgameConfig.from_dict(cast(dict[str, Any], finalist['endgame']))
    if allocation is None and use_allocation_field and isinstance(finalist.get('allocation'), dict):
        allocation = runtime.AllocationConfig.from_dict(
            cast(dict[str, Any], finalist['allocation'])
        )
    return Condition(label, candidate, tt_value, ordering_value, endgame, allocation)


def _stage_f_search(root: Path) -> None:
    """最終候補の検証（完全性・固定探索・時間探索・oracle・GA・ablation）。"""
    context = _Context(root, 'f')
    finalist = _load_json(root / 'finalist.json')
    candidate = cast(str | dict[str, Any], finalist.get('candidate', finalist.get('candidate_id')))
    finalist_cond = _finalist_condition(context, finalist, label='finalist')
    baseline_cond = _baseline_condition('integration1_best')
    boards = _exactness_boards(context)
    exactness: dict[str, Any]
    if isinstance(candidate, dict):
        exactness = _switch_exactness(context, candidate, boards)
    else:
        reference_id = finalist.get('exactness_reference')
        if isinstance(reference_id, str):
            evaluator, _c = context.evaluator(candidate)
            reference, _r = context.evaluator(reference_id)
            exactness = common.exactness_check(reference, evaluator, boards)
            if not exactness['exact_match']:
                exactness['mismatch_stats'] = _mismatch_stats(reference, evaluator, boards)
        else:
            exactness = {
                'cases': len(boards),
                'exact_match': None,
                'note': 'non_exact_candidate_or_no_reference; see Stage B/D',
            }
    seed = int(context.config['seeds']['bootstrap_ci'])
    resamples = int(context.config['seeds']['bootstrap_resamples'])
    fixed: dict[str, Any] = {}
    fixed_comparisons: dict[str, Any] = {}
    for suite in ('fixed_d4', 'fixed_d6'):
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        # 固定深度では終盤切替・時間配分を使わず評価器とTTだけを比較する。
        fixed_conditions = [
            Condition(
                'finalist',
                finalist_cond.candidate,
                finalist_cond.tt,
                finalist_cond.ordering,
            ),
            Condition(
                'integration1_best',
                baseline_cond.candidate,
                baseline_cond.tt,
                baseline_cond.ordering,
            ),
        ]
        paired = _paired_task_i2(
            context,
            f'paired__f__{suite}',
            fixed_conditions,
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        fixed[suite] = {label: _compact(result) for label, result in results.items()}
        fixed_comparisons[suite] = _compare_search(
            cast(dict[str, Any], results['integration1_best']),
            cast(dict[str, Any], results['finalist']),
            seed=seed,
            resamples=resamples,
            include_stage=True,
        )
    timed_144: dict[str, Any] = {}
    timed_144_paired: dict[str, Any] = {}
    timers = {'timed_6_5s_val144': 'timed_6_5s_val144', 'timed_9_0s_val144': 'timed_9_0s_val144'}
    for key, suite in timers.items():
        _name, positions, policy, limit_ns = _suite_info(context, suite)
        paired = _paired_task_i2(
            context,
            f'finalist__{key}',
            [finalist_cond, baseline_cond],
            positions,
            suite_name=suite,
            policy=policy,
            limit_ns=limit_ns,
        )
        results = cast(dict[str, Any], paired['results'])
        timed_144[key] = _compact(cast(dict[str, Any], results['finalist']))
        timed_144_paired[key] = {
            'baseline': _compact(cast(dict[str, Any], results['integration1_best'])),
            'comparison': _compare_search(
                cast(dict[str, Any], results['integration1_best']),
                cast(dict[str, Any], results['finalist']),
                seed=seed,
                resamples=resamples,
                include_stage=True,
            ),
            'execution_order_by_position': paired['execution_order_by_position'],
        }
    baseline_stage_f_path = (
        ROOT / 'evaluation_results/integration-1/20261231-01/stage_f_search.json'
    )
    baseline_reference: dict[str, Any] = {}
    if baseline_stage_f_path.is_file():
        baseline_payload = _load_json(baseline_stage_f_path)
        baseline_reference = {
            'source': str(baseline_stage_f_path.relative_to(ROOT)),
            'source_sha256': common.sha256_file(baseline_stage_f_path),
            'search': baseline_payload.get('search'),
        }
    oracle = context.task(
        'finalist__endgame_oracle_357',
        {
            'kind': 'finalist_endgame_oracle',
            'candidate': candidate,
            'tt': _tt_dict(finalist_cond.tt),
            'ordering': finalist_cond.ordering,
            'endgame': _condition_request(finalist_cond)['endgame'],
            'allocation': _condition_request(finalist_cond)['allocation'],
            'positions': len(context.val_357),
        },
        lambda: _finalist_oracle(context, finalist_cond),
    )
    ga = context.task(
        'finalist__game_analysis_56',
        {
            'kind': 'finalist_game_analysis',
            'candidate': candidate,
            'tt': _tt_dict(finalist_cond.tt),
            'ordering': finalist_cond.ordering,
            'endgame': _condition_request(finalist_cond)['endgame'],
            'allocation': _condition_request(finalist_cond)['allocation'],
            'positions': 56,
        },
        lambda: _finalist_ga(context, finalist_cond),
    )
    # TT ablation: 同じ固定D6でTT on/offを比較する。
    tt_off = common.TT_OFF
    tt_conditions = [
        Condition('tt_on', finalist_cond.candidate, finalist_cond.tt, 'adap-d3-ekh-m1'),
        Condition('tt_off', finalist_cond.candidate, tt_off, 'adap-d3-ekh-m1'),
    ]
    tt_paired = _paired_task_i2(
        context,
        'ablation__tt__fixed_d6',
        tt_conditions,
        context.val_200,
        suite_name='fixed_d6',
        policy=common.d6_policy(),
        limit_ns=None,
    )
    tt_results = cast(dict[str, Any], tt_paired['results'])
    endgame_ablation: dict[str, Any] | None = None
    if finalist_cond.endgame is not None:
        no_endgame = Condition(
            'finalist_no_endgame',
            finalist_cond.candidate,
            finalist_cond.tt,
            finalist_cond.ordering,
            endgame=None,
            allocation=finalist_cond.allocation,
        )
        endgame_conditions = [finalist_cond, no_endgame]
        ablation_suites: dict[str, Any] = {}
        for suite in ('timed_6_5s', 'timed_9_0s'):
            _name, _positions, policy, limit_ns = _suite_info(context, suite)
            paired = _paired_task_i2(
                context,
                f'ablation__endgame__{suite}__switch12',
                endgame_conditions,
                context.endgame_switch,
                suite_name=f'{suite}__switch12',
                policy=policy,
                limit_ns=limit_ns,
            )
            results = cast(dict[str, Any], paired['results'])
            ablation_suites[suite] = {
                'results': {label: _compact(result) for label, result in results.items()},
                'comparison': _compare_search(
                    cast(dict[str, Any], results['finalist_no_endgame']),
                    cast(dict[str, Any], results['finalist']),
                    seed=seed,
                    resamples=resamples,
                ),
            }
        endgame_ablation = ablation_suites
    payload = {
        'stage_id': f'{STAGE_ID}:f',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'finalist': finalist,
        'exactness_board_count': len(boards),
        'exactness': exactness,
        'fixed': fixed,
        'fixed_comparisons': fixed_comparisons,
        'timed_144': timed_144,
        'timed_144_paired': timed_144_paired,
        'baseline_reference': baseline_reference,
        'endgame_oracle': oracle,
        'game_analysis': ga,
        'ablation': {
            'tt_fixed_d6': {
                'results': {label: _compact(result) for label, result in tt_results.items()},
                'comparison': _compare_search(
                    cast(dict[str, Any], tt_results['tt_off']),
                    cast(dict[str, Any], tt_results['tt_on']),
                    seed=seed,
                    resamples=resamples,
                ),
            },
            'endgame_on_off_switch12': endgame_ablation,
        },
    }
    _write(root / 'stage_f_search.json', payload)


def _finalist_oracle(context: _Context, condition: Condition) -> dict[str, Any]:
    """既存357終盤oracleで最終候補の手の最適性を確認する。"""
    from tools.search_quality import exact_endgame

    evaluator, controller = context.evaluator(condition.candidate)
    policy = common.time65_policy()
    regrets: list[float] = []
    optimal_hits = 0
    timeouts_target = 0
    timeouts_limit = 0
    total_nodes = 0
    total_elapsed = 0
    endgame_attempted = 0
    endgame_completed = 0
    rows_out: list[dict[str, Any]] = []
    for index, item in enumerate(context.val_357):
        board = item.example.board
        rows = board.to_rows()
        moves = tuple(referee.legal_moves(rows, 'B'))
        oracle = exact_endgame(rows, 'B', max_empties=8)
        oracle_vals = oracle['move_values']
        best_val = max(oracle_vals.values())
        started = time.perf_counter_ns()
        outcome = runtime.search_position(
            rows,
            'B',
            moves,
            evaluator,
            controller=controller,
            policy=policy,
            limit_ns=6_500_000_000,
            tt=condition.tt,
            tt_stats=None,
            move_ordering=condition.ordering,
            endgame=condition.endgame,
            allocation=condition.allocation,
            command_received_ns=started,
            clock=time.perf_counter_ns,
        )
        res = outcome.result
        if res.move is None:
            raise ValueError('finalist_oracle_empty_move')
        if outcome.elapsed_ns > policy.target_ns:
            timeouts_target += 1
        if outcome.elapsed_ns > 6_500_000_000:
            timeouts_limit += 1
        total_nodes += res.nodes
        total_elapsed += outcome.elapsed_ns
        if outcome.endgame_attempted:
            endgame_attempted += 1
        if outcome.endgame_completed:
            endgame_completed += 1
        selected_val = oracle_vals[f'{res.move[0]} {res.move[1]}']
        regret = float(best_val - selected_val)
        regrets.append(regret)
        if selected_val == best_val:
            optimal_hits += 1
        rows_out.append(
            {
                'index': index,
                'move': list(res.move),
                'regret': regret,
                'elapsed_ns': outcome.elapsed_ns,
                'stop_reason': res.stop_reason,
                'endgame_completed': outcome.endgame_completed,
                'endgame_reason': outcome.endgame_reason,
            }
        )
    return {
        'positions': len(regrets),
        'oracle_regret': sum(regrets) / len(regrets),
        'oracle_top1': optimal_hits / len(regrets),
        'timeouts_over_target': timeouts_target,
        'timeouts_over_limit': timeouts_limit,
        'total_elapsed_seconds': total_elapsed / 1_000_000_000,
        'total_nodes': total_nodes,
        'endgame_attempted': endgame_attempted,
        'endgame_exact_completed': endgame_completed,
        'records': rows_out,
    }


def _finalist_ga(context: _Context, condition: Condition) -> dict[str, Any]:
    """Game Analysis 56局面で最終候補を6.5秒条件で回帰確認する。"""
    if common.sha256_file(common.GA_PATH) != common.GA_SHA256:
        raise ValueError('ga_benchmark_hash_mismatch')
    raw = json.loads(common.GA_PATH.read_bytes())
    entries = cast(list[dict[str, Any]], raw['entries'])
    evaluator, controller = context.evaluator(condition.candidate)
    policy = common.time65_policy()
    total_nodes = 0
    total_ns = 0
    max_elapsed_ns = 0
    depths: list[int] = []
    played_matches = 0
    exact_checked = 0
    exact_optimal = 0
    timeouts_target = 0
    timeouts_limit = 0
    for entry in entries:
        rows = tuple(str(row) for row in entry['board'])
        turn = str(entry['turn'])
        moves = tuple(referee.legal_moves(rows, turn))
        started = time.perf_counter_ns()
        outcome = runtime.search_position(
            rows,
            turn,
            moves,
            evaluator,
            controller=controller,
            policy=policy,
            limit_ns=6_500_000_000,
            tt=condition.tt,
            tt_stats=None,
            move_ordering=condition.ordering,
            endgame=condition.endgame,
            allocation=condition.allocation,
            command_received_ns=started,
            clock=time.perf_counter_ns,
        )
        res = outcome.result
        if outcome.elapsed_ns > policy.target_ns:
            timeouts_target += 1
        if outcome.elapsed_ns > 6_500_000_000:
            timeouts_limit += 1
        total_nodes += res.nodes
        total_ns += outcome.elapsed_ns
        max_elapsed_ns = max(max_elapsed_ns, outcome.elapsed_ns)
        depths.append(res.completed_depth)
        played = entry.get('played_move')
        if isinstance(played, list) and len(played) == 2 and res.move == (played[0], played[1]):
            played_matches += 1
        ex = entry.get('exact', {})
        if isinstance(ex, dict) and ex.get('status') == 'complete' and res.move is not None:
            exact_checked += 1
            best_mvs = {tuple(int(x) for x in m.split()) for m in ex.get('best_moves', ())}
            if res.move in best_mvs:
                exact_optimal += 1
    elapsed_s = total_ns / 1_000_000_000
    return {
        'positions': len(entries),
        'timeouts_over_target': timeouts_target,
        'timeouts_over_limit': timeouts_limit,
        'total_elapsed_seconds': elapsed_s,
        'mean_elapsed_ms': total_ns / len(entries) / 1_000_000,
        'max_elapsed_ms': max_elapsed_ns / 1_000_000,
        'mean_depth': sum(depths) / len(depths),
        'min_depth': min(depths),
        'max_depth': max(depths),
        'total_nodes': total_nodes,
        'nps': total_nodes / elapsed_s if elapsed_s > 0 else 0.0,
        'played_move_match_rate': played_matches / len(entries),
        'exact_checked': exact_checked,
        'exact_optimal_rate': exact_optimal / exact_checked if exact_checked else None,
    }


def _stage_g(root: Path) -> None:
    """事前登録変更後の直列開発対局を順に取得する。"""
    from tools import integration_2_games

    for mode, time_mode, pairs in (
        ('main', '6.5s', 20),
        ('main', '9.0s', 20),
        ('aux', '6.5s', 8),
        ('aux', '9.0s', 8),
    ):
        integration_2_games._run_condition(root, mode, time_mode, pairs)
        integration_2_games._write_combined_summary(root)


_STAGES: dict[str, Callable[[Path], None]] = {
    'a': _stage_a,
    'b': _stage_b,
    'c': _stage_c,
    'd': _stage_d,
    'e': _stage_e,
    'f': _stage_f_search,
    'g': _stage_g,
}


def main(argv: Sequence[str] | None = None) -> None:
    """launch / run / status を提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('launch', 'run', 'status'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('stage', nargs='?', choices=tuple(_STAGES))
    args = parser.parse_args(argv)
    root = args.directory.resolve()
    if args.action == 'status':
        print(json.dumps(common.status_payload(root), ensure_ascii=False))
        return
    if args.stage is None:
        raise SystemExit('stage is required')
    if args.action == 'launch':
        info = common.launch_detached(
            'tools.integration_2', root, f'{STAGE_ID}:{args.stage}', extra_args=(args.stage,)
        )
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    common.run_stage_main(root, f'{STAGE_ID}:{args.stage}', lambda: _STAGES[args.stage](root))


if __name__ == '__main__':
    main()
