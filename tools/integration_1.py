"""Integration-1 の再現可能な探索比較ランナー。

固定資産・凍結Candidate-Eを照合し、共有チェックポイントへ各タスク結果を
原子的に保存する。Stage B〜E と Stage F の探索系検証を同じ条件定義で実行し、
再開時はリクエストと結果の SHA-256 を照合して再利用する。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

from reversi_player.bitboard import BitPosition
from reversi_player.eval_1b_sparse import SparseModel
from reversi_player.eval_1_model import Model
from tools import eval_3_common as common
from tools.phase7_longrun_os import replace_json

ROOT = common.ROOT
CONFIG_PATH = ROOT / 'configs/integration_1/20261231-01.json'
DEFAULT_EVIDENCE = ROOT / 'evaluation_results/integration-1/20261231-01'
STAGE_ID = 'integration-1-20261231-01'
_EXTRA_SOURCES = ('tools/integration_1.py',)


def _load_json(path: Path) -> dict[str, Any]:
    """JSONオブジェクトを読み、辞書以外を拒否する。"""
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict):
        raise ValueError(f'json_object_required: {path}')
    return cast(dict[str, Any], raw)


def _config() -> dict[str, Any]:
    """事前登録設定を返す。"""
    return _load_json(CONFIG_PATH)


def _sources() -> dict[str, str | None]:
    """現行ソースのSHA-256を返す。"""
    return common.source_fingerprints(extra=_EXTRA_SOURCES)


def _emit(root: Path, stage: str, **state: object) -> None:
    """ステージ名を付けてイベントを記録する。"""
    common.emit(root, f'{STAGE_ID}:{stage}', **state)


def _write(path: Path, payload: object) -> None:
    """JSONを原子的に書き込む。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_json(path, payload)


def _tt_dict(tt: common.TTParameters) -> dict[str, object]:
    """TT設定をJSONへ保存できる辞書にする。"""
    return {
        'name': tt.name,
        'capacity': tt.capacity,
        'key_mode': tt.key_mode,
        'replacement': tt.replacement,
        'ways': tt.ways,
        'min_probe_depth': tt.min_probe_depth,
        'min_store_depth': tt.min_store_depth,
        'move_ordering': tt.move_ordering,
        'value_reuse': tt.value_reuse,
        'iteration_reuse': tt.iteration_reuse,
    }


def _tt_from_spec(spec: dict[str, Any]) -> common.TTParameters:
    """設定辞書または名前からTTParametersを構築する。"""
    name = str(spec.get('id', spec.get('name', 'off')))
    if name == 'off':
        return common.TT_OFF
    if name == 'tt_s4' and 'min_probe_depth' not in spec:
        return common.TT_S4
    return common.TTParameters(
        cast(Any, name),
        int(spec['capacity']),
        str(spec.get('key_mode', 'packed')),
        str(spec.get('replacement', 'always')),
        int(spec.get('ways', 1)),
        int(spec.get('min_probe_depth', 2)),
        int(spec.get('min_store_depth', 2)),
        bool(spec.get('move_ordering', True)),
        bool(spec.get('value_reuse', True)),
        bool(spec.get('iteration_reuse', True)),
    )


def _tt_spec_for_config(config: dict[str, Any], tt_name: str) -> dict[str, Any]:
    """Stage B の初期TT設定を返す。"""
    initial = cast(dict[str, Any], config['stages']['B']['initial_tt_s4'])
    if tt_name == 'off':
        return {'name': 'off'}
    if tt_name == 'tt_s4':
        return {'name': 'tt_s4', **initial}
    raise ValueError(f'unknown_tt_name: {tt_name}')


def _suite_request(
    candidate_id: str,
    tt: common.TTParameters,
    ordering: str,
    suite: str,
) -> tuple[dict[str, object], Callable[[_Context], dict[str, Any]]]:
    """候補・TT・Ordering・スイートのリクエストと実行関数を返す。"""
    position_counts = {
        'fixed_d4': 200,
        'fixed_d6': 200,
        'timed_6_5s': 24,
        'timed_9_0s': 24,
        'timed_6_5s_val144': 144,
        'timed_9_0s_val144': 144,
    }
    if suite not in position_counts:
        raise ValueError(f'unknown_suite: {suite}')
    request: dict[str, object] = {
        'kind': 'search_suite',
        'candidate_id': candidate_id,
        'tt': _tt_dict(tt),
        'ordering': ordering,
        'suite': suite,
        'positions': position_counts[suite],
        'per_position': True,
    }

    def run(context: _Context) -> dict[str, Any]:
        evaluator = context.bundle.evaluator(candidate_id)
        if suite == 'fixed_d4':
            return common.run_search_suite(
                evaluator,
                context.val_200,
                policy=common.d4_policy(),
                limit_ns=None,
                tt=tt,
                move_ordering=ordering,
                per_position=True,
            )
        if suite == 'fixed_d6':
            return common.run_search_suite(
                evaluator,
                context.val_200,
                policy=common.d6_policy(),
                limit_ns=None,
                tt=tt,
                move_ordering=ordering,
                per_position=True,
            )
        if suite in ('timed_6_5s', 'timed_9_0s', 'timed_6_5s_val144', 'timed_9_0s_val144'):
            positions = context.val_144 if suite.endswith('val144') else context.val_24
            policy = (
                common.time65_policy() if suite.startswith('timed_6_5s') else common.time90_policy()
            )
            limit = 6_500_000_000 if suite.startswith('timed_6_5s') else None
            return common.run_search_suite(
                evaluator,
                positions,
                policy=policy,
                limit_ns=limit,
                tt=tt,
                move_ordering=ordering,
                per_position=True,
            )
        raise ValueError(f'unknown_suite: {suite}')

    return request, run


class _Context:
    """1ステージ実行で共有する固定資産・評価集合・チェックポイント。"""

    def __init__(self, root: Path, stage: str) -> None:
        self.root = root
        self.stage = stage
        self.stage_id = f'{STAGE_ID}:{stage}'
        self.config = _config()
        self.assets = common.verify_fixed_assets()
        self.sources = _sources()
        self.bundle = common.ModelBundle(verify_assets=False)
        validation, self.excluded = common.load_validation(2211)
        self.validation: Sequence[Any] = validation
        self.val_200 = validation[:200]
        self.val_144 = validation[:144]
        self.val_24 = validation[:24]
        self.val_357 = [
            item
            for item in validation
            if 64 - (item.example.board.black | item.example.board.white).bit_count() <= 8
        ]
        self.ck_dir = root / 'checkpoints'
        self.ck_dir.mkdir(parents=True, exist_ok=True)
        self._emit('stage_started', sources=self.sources, assets=self.assets)

    def _emit(self, kind: str, **state: object) -> None:
        _emit(self.root, self.stage, event=kind, **state)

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


def _search_task(
    context: _Context,
    candidate_id: str,
    tt_spec: dict[str, Any],
    ordering: str,
    suite: str,
) -> dict[str, Any]:
    """共有キーで1探索タスクを実行・再利用する。"""
    tt = _tt_from_spec(tt_spec)
    request, run = _suite_request(candidate_id, tt, ordering, suite)
    count = request['positions']
    key = f'{candidate_id}__{tt.name}__{ordering}__{suite}__n{count}'
    return context.task(key, request, lambda: run(context))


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


def _core_search(
    context: _Context,
    candidate_id: str,
    tt_spec: dict[str, Any],
    ordering: str,
    suites: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """複数スイートの探索結果を返す。"""
    results: dict[str, dict[str, Any]] = {}
    for suite in suites:
        results[suite] = _search_task(context, candidate_id, tt_spec, ordering, suite)
    return results


def _suite_setup(context: _Context, suite: str) -> tuple[Sequence[Any], Any, int | None]:
    """スイート名から評価集合・時間 policy・制限ns を返す。"""
    if suite == 'fixed_d4':
        return context.val_200, common.d4_policy(), None
    if suite == 'fixed_d6':
        return context.val_200, common.d6_policy(), None
    if suite == 'timed_6_5s':
        return context.val_24, common.time65_policy(), 6_500_000_000
    if suite == 'timed_9_0s':
        return context.val_24, common.time90_policy(), None
    if suite == 'timed_6_5s_val144':
        return context.val_144, common.time65_policy(), 6_500_000_000
    if suite == 'timed_9_0s_val144':
        return context.val_144, common.time90_policy(), None
    raise ValueError(f'unknown_suite: {suite}')


def _paired_task(
    context: _Context,
    key: str,
    conditions: Sequence[tuple[str, str, dict[str, Any], str]],
    suite: str,
) -> dict[str, Any]:
    """同一局面で条件を巡回交互実行し、再現可能なチェックポイントに保存する。"""
    positions, policy, limit_ns = _suite_setup(context, suite)
    request: dict[str, object] = {
        'kind': 'paired_search',
        'suite': suite,
        'positions': len(positions),
        'conditions': [
            {
                'label': label,
                'candidate_id': candidate_id,
                'tt': _tt_dict(_tt_from_spec(tt_spec)),
                'ordering': ordering,
            }
            for label, candidate_id, tt_spec, ordering in conditions
        ],
        'order_rotation': 'cyclic_by_position_index',
    }

    def run() -> dict[str, Any]:
        tasks = [
            (
                label,
                context.bundle.evaluator(candidate_id),
                _tt_from_spec(tt_spec),
                ordering,
            )
            for label, candidate_id, tt_spec, ordering in conditions
        ]
        return common.run_paired_search_suites(
            tasks,
            positions,
            policy=policy,
            limit_ns=limit_ns,
        )

    return context.task(key, request, run)


def _paired_eval_cost(
    context: _Context,
    evaluators: Sequence[common.CandidateEvaluator],
    *,
    rounds: int = 20,
    repeats: int = 3,
) -> dict[str, Any]:
    """評価器ごとの葉評価を短い交互ラウンドへ分割し、比の中央値を集計する。"""
    boards = [
        (item.example.board, 'B', item.example.board.legal_mask('B')) for item in context.val_200
    ]
    for evaluator in evaluators:
        for board, turn, mask in boards[:20]:
            evaluator.masked(board, turn, mask)
            evaluator.leaf(board, turn)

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

    raw: dict[str, dict[str, list[float]]] = {
        evaluator.candidate_id: {'masked_s': [], 'leaf_s': []} for evaluator in evaluators
    }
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
            'masked_us_per_eval_rounds': [
                value / total_evals * 1_000_000 for value in data['masked_s']
            ],
            'leaf_us_per_eval_rounds': [
                value / total_evals * 1_000_000 for value in data['leaf_s']
            ],
        }
        item['masked_us_median'] = float(statistics.median(item['masked_us_per_eval_rounds']))
        item['leaf_us_median'] = float(statistics.median(item['leaf_us_per_eval_rounds']))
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
            item['paired_masked_ratio_to_baseline'] = masked_ratios
            item['paired_masked_ratio_median'] = float(statistics.median(masked_ratios))
            item['paired_masked_ratio_geomean'] = math.exp(
                sum(math.log(value) for value in masked_ratios) / len(masked_ratios)
            )
            item['paired_leaf_ratio_to_baseline'] = leaf_ratios
            item['paired_leaf_ratio_median'] = float(statistics.median(leaf_ratios))
            item['paired_leaf_ratio_geomean'] = math.exp(
                sum(math.log(value) for value in leaf_ratios) / len(leaf_ratios)
            )
        summary[evaluator.candidate_id] = item
    return {'raw_seconds': raw, 'summary': summary, 'baseline': baseline}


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
    )
    out = {key: result.get(key) for key in keys if key in result}
    for key in (
        'candidate_id',
        'tt',
        'move_ordering',
        'positions',
        'oracle_regret',
        'oracle_top1',
        'played_move_match_rate',
        'exact_checked',
        'exact_optimal_rate',
    ):
        if key in result and key not in out:
            out[key] = result[key]
    return out


def _stage_a(root: Path) -> None:
    """固定資産・Candidate-E資産・L4係数条件を照合する。"""
    config = _config()
    assets = common.verify_fixed_assets()
    candidate_hashes: dict[str, str] = {}
    for name in ('candidate_e_65s_zip_sha256', 'candidate_e_90s_zip_sha256'):
        expected = str(config['baseline'][name])
        suffix = '65s' if '65s' in name else '90s'
        path = ROOT / f'submissions/candidate-e/ranger-candidate-e-{suffix}.zip'
        actual = common.sha256_file(path)
        if actual != expected:
            raise ValueError(f'candidate_e_zip_mismatch: {name}: {actual}')
        candidate_hashes[name] = actual
    raw = _load_json(common.L4_PATH)
    rows = cast(list[list[int]], raw['models']['l4'])
    nonzero = sum(1 for row in rows for value in row if value != 0)
    total = sum(len(row) for row in rows)
    if total != 780 or nonzero != 780:
        raise ValueError(f'l4_nonzero_check_failed: {nonzero}/{total}')
    payload = {
        'stage_id': f'{STAGE_ID}:a',
        'experiment_id': config['experiment_id'],
        'config_sha256': common.sha256_file(CONFIG_PATH),
        'assets': assets,
        'candidate_e_zip_sha256': candidate_hashes,
        'l4_rows': len(rows),
        'l4_coefficients': total,
        'l4_nonzero': nonzero,
        'sources': _sources(),
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'pinned_cpu_mask': common.pin_single_cpu(),
    }
    _write(root / 'stage_a.json', payload)


def _stage_b(root: Path) -> None:
    """L4のTT off/tt_s4を同一局面で交互実行して再検証する。"""
    context = _Context(root, 'b')
    config = context.config
    suites = ('fixed_d4', 'fixed_d6', 'timed_6_5s', 'timed_9_0s')
    tt_s4_spec = _tt_spec_for_config(config, 'tt_s4')
    results: dict[str, dict[str, dict[str, Any]]] = {'off': {}, 'tt_s4': {}}
    comparisons: dict[str, dict[str, Any]] = {}
    for suite in suites:
        paired = _paired_task(
            context,
            f'paired__b__{suite}',
            [
                ('off', 'eval1b_l4', {'name': 'off'}, 'adap-d3-ekh-m1'),
                ('tt_s4', 'eval1b_l4', tt_s4_spec, 'adap-d3-ekh-m1'),
            ],
            suite,
        )
        off = cast(dict[str, Any], paired['results']['off'])
        on = cast(dict[str, Any], paired['results']['tt_s4'])
        results['off'][suite] = off
        results['tt_s4'][suite] = on
        off_sel = cast(list[list[Any]], off['selection'])
        on_sel = cast(list[list[Any]], on['selection'])
        changed = [
            index
            for index, (left, right) in enumerate(zip(off_sel, on_sel, strict=True))
            if left[:3] != right[:3] or left[3] != right[3]
        ]
        comparisons[suite] = {
            'delta_elapsed_seconds': on['total_elapsed_seconds'] - off['total_elapsed_seconds'],
            'elapsed_ratio': on['total_elapsed_seconds'] / off['total_elapsed_seconds'],
            'delta_nodes': on['total_nodes'] - off['total_nodes'],
            'delta_leaves': on['total_leaves'] - off['total_leaves'],
            'delta_regret': on['regret'] - off['regret'],
            'delta_top1': on['top1_accuracy'] - off['top1_accuracy'],
            'delta_mean_depth': on['mean_depth'] - off['mean_depth'],
            'selection_changed_indices': changed,
            'selection_changed_count': len(changed),
            'paired_order_rotation': 'cyclic_by_position_index',
        }
    payload = {
        'stage_id': f'{STAGE_ID}:b',
        'experiment_id': config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'results': {
            tt: {suite: _compact(res) for suite, res in data.items()}
            for tt, data in results.items()
        },
        'comparisons': comparisons,
    }
    _write(root / 'stage_b.json', payload)


def _stage_c(root: Path) -> None:
    """L4専用完全同値高速化を検証する。"""
    context = _Context(root, 'c')
    evaluator_ref = context.bundle.evaluator('eval1b_l4')
    evaluator_fast = context.bundle.evaluator('eval1b_l4_fast')
    cost = common.measure_eval_cost(
        [evaluator_ref, evaluator_fast], context.val_200, repeats=25, rounds=3
    )
    boards = _exactness_boards(context)
    exactness = common.exactness_check(evaluator_ref, evaluator_fast, boards)
    # 既存SparseModelのゼロ係数省略挙動が汎用Modelと一致することを確認する。
    raw_l4 = _load_json(common.L4_PATH)
    weights = [
        [int(value) for value in row] for row in cast(list[list[int]], raw_l4['models']['l4'])
    ]
    sparse_weights = tuple(
        tuple(0 if index in (4, 9) else value for index, value in enumerate(row)) for row in weights
    )
    sparse = SparseModel(sparse_weights)
    generic = Model(sparse_weights)
    zero_mismatches = 0
    for item in context.val_200:
        board = item.example.board
        for turn in ('B', 'W'):
            mask = board.legal_mask(turn)
            if sparse(board, turn) != generic(board, turn) or sparse.unrolled(
                board, turn, mask
            ) != generic.unrolled(board, turn, mask):
                zero_mismatches += 1
    fast_suites = _core_search(
        context, 'eval1b_l4_fast', {'name': 'off'}, 'adap-d3-ekh-m1', ('fixed_d4', 'fixed_d6')
    )
    ref_results: dict[str, dict[str, Any]] = {}
    for suite in ('fixed_d4', 'fixed_d6'):
        request, run = _suite_request('eval1b_l4', common.TT_OFF, 'adap-d3-ekh-m1', suite)
        key = f'eval1b_l4__off__adap-d3-ekh-m1__{suite}__n200'
        ref_results[suite] = context.task(key, request, lambda: run(context))
    comparisons = {}
    for suite in ('fixed_d4', 'fixed_d6'):
        ref = ref_results[suite]
        fast = fast_suites[suite]
        comparisons[suite] = {
            'delta_elapsed_seconds': fast['total_elapsed_seconds'] - ref['total_elapsed_seconds'],
            'speedup_ratio': ref['total_elapsed_seconds'] / fast['total_elapsed_seconds'],
            'elapsed_reduction_fraction': 1.0
            - fast['total_elapsed_seconds'] / ref['total_elapsed_seconds'],
            'delta_regret': fast['regret'] - ref['regret'],
            'delta_top1': fast['top1_accuracy'] - ref['top1_accuracy'],
            'selection_same': fast.get('selection') == ref.get('selection'),
        }
    payload = {
        'stage_id': f'{STAGE_ID}:c',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'eval_cost': cost,
        'exactness': exactness,
        'exactness_board_count': len(boards),
        'zero_coefficient_check': {
            'positions': 200,
            'turns': 2,
            'mismatches': zero_mismatches,
            'preserved': zero_mismatches == 0,
        },
        'results': {
            'eval1b_l4': {suite: _compact(res) for suite, res in ref_results.items()},
            'eval1b_l4_fast': {suite: _compact(res) for suite, res in fast_suites.items()},
        },
        'comparisons': comparisons,
    }
    _write(root / 'stage_c.json', payload)


def _stage_c_paired(root: Path) -> None:
    """L4高速化の評価器費用と固定探索を交互順で再確認する。"""
    context = _Context(root, 'c_paired')
    evaluator_ref = context.bundle.evaluator('eval1b_l4')
    evaluator_fast = context.bundle.evaluator('eval1b_l4_fast')
    cost = _paired_eval_cost(context, [evaluator_ref, evaluator_fast])
    boards = _exactness_boards(context)
    exactness = common.exactness_check(evaluator_ref, evaluator_fast, boards)
    results: dict[str, dict[str, Any]] = {'eval1b_l4': {}, 'eval1b_l4_fast': {}}
    comparisons: dict[str, dict[str, Any]] = {}
    for suite in ('fixed_d4', 'fixed_d6'):
        paired = _paired_task(
            context,
            f'paired__c__{suite}',
            [
                ('eval1b_l4', 'eval1b_l4', {'name': 'off'}, 'adap-d3-ekh-m1'),
                ('eval1b_l4_fast', 'eval1b_l4_fast', {'name': 'off'}, 'adap-d3-ekh-m1'),
            ],
            suite,
        )
        ref = cast(dict[str, Any], paired['results']['eval1b_l4'])
        fast = cast(dict[str, Any], paired['results']['eval1b_l4_fast'])
        results['eval1b_l4'][suite] = ref
        results['eval1b_l4_fast'][suite] = fast
        times_ref = [int(row['elapsed_ns']) for row in ref['per_position']]
        times_fast = [int(row['elapsed_ns']) for row in fast['per_position']]
        ratios = [fast_ns / ref_ns for fast_ns, ref_ns in zip(times_fast, times_ref, strict=True)]
        comparisons[suite] = {
            'delta_elapsed_seconds': fast['total_elapsed_seconds'] - ref['total_elapsed_seconds'],
            'elapsed_reduction_fraction': 1.0
            - fast['total_elapsed_seconds'] / ref['total_elapsed_seconds'],
            'paired_ratio_geomean': math.exp(
                sum(math.log(ratio) for ratio in ratios) / len(ratios)
            ),
            'paired_ratio_median': float(statistics.median(ratios)),
            'paired_faster_positions': sum(ratio < 1.0 for ratio in ratios),
            'positions': len(ratios),
            'delta_nodes': fast['total_nodes'] - ref['total_nodes'],
            'delta_leaves': fast['total_leaves'] - ref['total_leaves'],
            'delta_regret': fast['regret'] - ref['regret'],
            'delta_top1': fast['top1_accuracy'] - ref['top1_accuracy'],
            'selection_same': fast['selection'] == ref['selection'],
        }
    payload = {
        'stage_id': f'{STAGE_ID}:c_paired',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'eval_cost_paired': cost,
        'exactness': exactness,
        'exactness_board_count': len(boards),
        'results': {
            candidate: {suite: _compact(result) for suite, result in data.items()}
            for candidate, data in results.items()
        },
        'comparisons': comparisons,
        'note': '同一局面で2条件を巡回交互実行し、実行順に伴う時間ドリフトを抑えた。',
    }
    _write(root / 'stage_c_paired.json', payload)


def _bootstrap_ratio(
    numerator: list[float],
    denominator: list[float],
    *,
    seed: int,
    resamples: int,
) -> dict[str, float]:
    """対応する正の時間比の対数平均をブートストラップする。"""
    logs = [math.log(num / den) for num, den in zip(numerator, denominator, strict=True)]
    rng = random.Random(seed)
    n = len(logs)
    estimates: list[float] = []
    for _ in range(resamples):
        sample = [logs[rng.randrange(n)] for _ in range(n)]
        estimates.append(math.exp(sum(sample) / n))
    estimates.sort()
    point = math.exp(sum(logs) / n)
    return {
        'point': point,
        'ci95_low': estimates[int(0.025 * resamples)],
        'ci95_high': estimates[min(resamples - 1, int(0.975 * resamples))],
        'mean_log': sum(logs) / n,
    }


def _stage_d(root: Path) -> None:
    """L4高速化×TT s4の2×2交互作用を同一局面の巡回交互実行で検証する。"""
    context = _Context(root, 'd')
    cells = {
        'A': ('eval1b_l4', {'name': 'off'}),
        'B': ('eval1b_l4_fast', {'name': 'off'}),
        'C': ('eval1b_l4', {'name': 'tt_s4'}),
        'D': ('eval1b_l4_fast', {'name': 'tt_s4'}),
    }
    results: dict[str, dict[str, dict[str, Any]]] = {cell: {} for cell in cells}
    for suite in ('fixed_d4', 'fixed_d6'):
        conditions = [
            (cell, candidate_id, tt_spec, 'adap-d3-ekh-m1')
            for cell, (candidate_id, tt_spec) in cells.items()
        ]
        paired = _paired_task(context, f'paired__d__{suite}', conditions, suite)
        for cell in cells:
            results[cell][suite] = cast(dict[str, Any], paired['results'][cell])
    interactions: dict[str, dict[str, Any]] = {}
    seed = int(context.config['seeds']['bootstrap_ci'])
    resamples = int(context.config['seeds']['bootstrap_resamples'])
    for suite in ('fixed_d4', 'fixed_d6'):
        times = {
            cell: [
                float(row['elapsed_ns'])
                for row in cast(list[dict[str, Any]], results[cell][suite]['per_position'])
            ]
            for cell in cells
        }
        ratio_d_b = _bootstrap_ratio(times['D'], times['B'], seed=seed, resamples=resamples)
        ratio_c_a = _bootstrap_ratio(times['C'], times['A'], seed=seed, resamples=resamples)
        log_terms = [
            math.log(td / tb) - math.log(tc / ta)
            for td, tb, tc, ta in zip(times['D'], times['B'], times['C'], times['A'], strict=True)
        ]
        rng = random.Random(seed)
        n = len(log_terms)
        estimates = []
        for _ in range(resamples):
            sample = [log_terms[rng.randrange(n)] for _ in range(n)]
            estimates.append(math.exp(sum(sample) / n))
        estimates.sort()
        total_ratio = (sum(times['D']) / sum(times['B'])) / (sum(times['C']) / sum(times['A']))
        interactions[suite] = {
            'positions': n,
            'tt_ratio_given_ref': ratio_c_a,
            'tt_ratio_given_fast': ratio_d_b,
            'interaction_ratio_geomean': math.exp(sum(log_terms) / n),
            'interaction_ci95_low': estimates[int(0.025 * resamples)],
            'interaction_ci95_high': estimates[min(resamples - 1, int(0.975 * resamples))],
            'interaction_ratio_of_sums': total_ratio,
            'bootstrap_seed': seed,
            'bootstrap_resamples': resamples,
            'paired_order_rotation': 'cyclic_by_position_index',
        }
    payload = {
        'stage_id': f'{STAGE_ID}:d',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'cells': cells,
        'results': {
            cell: {suite: _compact(res) for suite, res in data.items()}
            for cell, data in results.items()
        },
        'interactions': interactions,
    }
    _write(root / 'stage_d.json', payload)


def _stage_e1(root: Path) -> None:
    """TT併用時のAdaptive Orderingを固定D6交互実行で再最適化する。"""
    context = _Context(root, 'e1')
    base_tt = _tt_spec_for_config(context.config, 'tt_s4')
    orderings = [str(item) for item in context.config['stages']['E1']['orderings']]
    conditions = [(ordering, 'eval1b_l4', base_tt, ordering) for ordering in orderings]
    fixed_pair = _paired_task(context, 'paired__e1__fixed_d6', conditions, 'fixed_d6')
    fixed: dict[str, dict[str, Any]] = {
        ordering: cast(dict[str, Any], fixed_pair['results'][ordering]) for ordering in orderings
    }
    baseline_ordering = 'adap-d3-ekh-m1'
    baseline_regret = float(fixed[baseline_ordering]['regret'])
    baseline_top1 = float(fixed[baseline_ordering]['top1_accuracy'])
    eligible = [
        ordering
        for ordering, result in fixed.items()
        if int(result['timeouts_over_target']) == 0
        and int(result['timeouts_over_limit']) == 0
        and float(result['regret']) <= baseline_regret + 1e-12
        and float(result['top1_accuracy']) >= baseline_top1 - 1e-12
    ]
    ranked = sorted(eligible, key=lambda item: float(fixed[item]['total_elapsed_seconds']))
    promoted = ranked[:2]
    timed: dict[str, dict[str, dict[str, Any]]] = {ordering: {} for ordering in promoted}
    timed_conditions = [('base', 'eval1b_l4', base_tt, baseline_ordering)]
    label_for = {baseline_ordering: 'base'}
    for ordering in promoted:
        if ordering != baseline_ordering:
            timed_conditions.append((ordering, 'eval1b_l4', base_tt, ordering))
            label_for[ordering] = ordering
    for suite in ('timed_6_5s', 'timed_9_0s'):
        timed_pair = _paired_task(context, f'paired__e1__{suite}', timed_conditions, suite)
        for ordering in promoted:
            timed[ordering][suite] = cast(
                dict[str, Any], timed_pair['results'][label_for[ordering]]
            )
    payload = {
        'stage_id': f'{STAGE_ID}:e1',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'fixed_d6': {ordering: _compact(result) for ordering, result in fixed.items()},
        'eligible_ranked': ranked,
        'promoted': promoted,
        'promotion_rule': 'zero timeouts, regret/top1 not worse than adap-d3 baseline, top 2 elapsed',
        'timed': {
            ordering: {suite: _compact(result) for suite, result in data.items()}
            for ordering, data in timed.items()
        },
        'timed_conditions': [item[0] for item in timed_conditions],
    }
    _write(root / 'stage_e1.json', payload)


def _stage_e2(root: Path) -> None:
    """TT管理方式を固定D6の巡回交互実行でスクリーニングし上位2件を時間探索へ進める。"""
    context = _Context(root, 'e2')
    ordering = 'adap-d3-ekh-m1'
    specs = [cast(dict[str, Any], item) for item in context.config['stages']['E2']['candidates']]
    by_name = {str(spec['id']): spec for spec in specs}
    conditions = [
        (str(spec['id']), 'eval1b_l4', {**spec, 'name': str(spec['id'])}, ordering)
        for spec in specs
    ]
    fixed_pair = _paired_task(context, 'paired__e2__fixed_d6', conditions, 'fixed_d6')
    fixed: dict[str, dict[str, Any]] = {
        str(spec['id']): cast(dict[str, Any], fixed_pair['results'][str(spec['id'])])
        for spec in specs
    }
    baseline = fixed['tt_s4']
    baseline_regret = float(baseline['regret'])
    baseline_top1 = float(baseline['top1_accuracy'])
    eligible = [
        name
        for name, result in fixed.items()
        if int(result['timeouts_over_target']) == 0
        and int(result['timeouts_over_limit']) == 0
        and float(result['regret']) <= baseline_regret + 1e-12
        and float(result['top1_accuracy']) >= baseline_top1 - 1e-12
    ]
    ranked = sorted(eligible, key=lambda item: float(fixed[item]['total_elapsed_seconds']))
    promoted = ranked[:2]
    timed_names = ['tt_s4'] + [name for name in promoted if name != 'tt_s4']
    timed_conditions = [
        (name, 'eval1b_l4', {**by_name[name], 'name': name}, ordering) for name in timed_names
    ]
    timed: dict[str, dict[str, dict[str, Any]]] = {name: {} for name in promoted}
    for suite in ('timed_6_5s', 'timed_9_0s'):
        timed_pair = _paired_task(context, f'paired__e2__{suite}', timed_conditions, suite)
        for name in promoted:
            timed[name][suite] = cast(dict[str, Any], timed_pair['results'][name])
    payload = {
        'stage_id': f'{STAGE_ID}:e2',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'fixed_d6': {name: _compact(result) for name, result in fixed.items()},
        'eligible_ranked': ranked,
        'promoted': promoted,
        'promotion_rule': 'zero timeouts, regret/top1 not worse than tt_s4 baseline, top 2 elapsed',
        'timed': {
            name: {suite: _compact(result) for suite, result in data.items()}
            for name, data in timed.items()
        },
        'timed_conditions': timed_names,
    }
    _write(root / 'stage_e2.json', payload)


def _stage_e3(root: Path) -> None:
    """根ノード最適化を同一局面の交互実行で確認する。"""
    context = _Context(root, 'e3')
    base_tt = _tt_spec_for_config(context.config, 'tt_s4')
    ordering = str(context.config['stages']['E3']['candidate'])
    suites = ('fixed_d6', 'timed_6_5s', 'timed_9_0s')
    conditions = [
        ('baseline', 'eval1b_l4', base_tt, 'adap-d3-ekh-m1'),
        ('candidate', 'eval1b_l4', base_tt, ordering),
    ]
    results: dict[str, dict[str, Any]] = {}
    baseline: dict[str, dict[str, Any]] = {}
    comparisons: dict[str, dict[str, Any]] = {}
    for suite in suites:
        paired = _paired_task(context, f'paired__e3__{suite}', conditions, suite)
        left = cast(dict[str, Any], paired['results']['baseline'])
        right = cast(dict[str, Any], paired['results']['candidate'])
        baseline[suite] = left
        results[suite] = right
        left_sel = cast(list[list[Any]], left['selection'])
        right_sel = cast(list[list[Any]], right['selection'])
        mismatches = [
            index
            for index, (a, b) in enumerate(zip(left_sel, right_sel, strict=True))
            if a[:3] != b[:3]
        ]
        comparisons[suite] = {
            'delta_elapsed_seconds': right['total_elapsed_seconds'] - left['total_elapsed_seconds'],
            'elapsed_ratio': right['total_elapsed_seconds'] / left['total_elapsed_seconds'],
            'delta_nodes': right['total_nodes'] - left['total_nodes'],
            'delta_regret': right['regret'] - left['regret'],
            'delta_top1': right['top1_accuracy'] - left['top1_accuracy'],
            'delta_mean_depth': right['mean_depth'] - left['mean_depth'],
            'selection_value_move_changed_indices': mismatches,
        }
    payload = {
        'stage_id': f'{STAGE_ID}:e3',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'candidate_ordering': ordering,
        'results': {suite: _compact(result) for suite, result in results.items()},
        'baseline': {suite: _compact(result) for suite, result in baseline.items()},
        'comparisons': comparisons,
    }
    _write(root / 'stage_e3.json', payload)


def _stage_f_search(root: Path) -> None:
    """最終候補の探索系最終検証を実行する。"""
    context = _Context(root, 'f')
    finalist = _load_json(root / 'finalist.json')
    candidate_id = str(finalist['candidate_id'])
    tt_spec = cast(dict[str, Any], finalist['tt'])
    ordering = str(finalist['ordering'])
    tt = _tt_from_spec(tt_spec)
    ref = context.bundle.evaluator('eval1b_l4')
    candidate = context.bundle.evaluator(candidate_id)
    exactness = common.exactness_check(ref, candidate, _exactness_boards(context))
    search: dict[str, dict[str, Any]] = {}
    baseline_fixed: dict[str, dict[str, Any]] = {}
    fixed_conditions = [
        ('candidate', candidate_id, tt_spec, ordering),
        ('baseline', 'eval1b_l4', {'name': 'off'}, 'adap-d3-ekh-m1'),
    ]
    for suite in ('fixed_d4', 'fixed_d6'):
        paired = _paired_task(context, f'paired__f__{suite}', fixed_conditions, suite)
        search[suite] = cast(dict[str, Any], paired['results']['candidate'])
        baseline_fixed[suite] = cast(dict[str, Any], paired['results']['baseline'])
    for suite in ('timed_6_5s_val144', 'timed_9_0s_val144'):
        search[suite] = _search_task(context, candidate_id, tt_spec, ordering, suite)
    oracle_request: dict[str, object] = {
        'kind': 'endgame_oracle',
        'candidate_id': candidate_id,
        'tt': _tt_dict(tt),
        'ordering': ordering,
        'positions': len(context.val_357),
    }
    oracle = context.task(
        f'{candidate_id}__{tt.name}__{ordering}__endgame_oracle__n{len(context.val_357)}',
        oracle_request,
        lambda: common.run_endgame_oracle(
            context.bundle.evaluator(candidate_id),
            context.validation,
            tt,
            move_ordering=ordering,
        ),
    )
    ga_request: dict[str, object] = {
        'kind': 'game_analysis',
        'candidate_id': candidate_id,
        'tt': _tt_dict(tt),
        'ordering': ordering,
    }
    ga = context.task(
        f'{candidate_id}__{tt.name}__{ordering}__game_analysis',
        ga_request,
        lambda: common.run_ga_regression(
            context.bundle.evaluator(candidate_id), tt, move_ordering=ordering
        ),
    )
    comparisons: dict[str, dict[str, Any]] = {}
    for suite in ('fixed_d4', 'fixed_d6'):
        left = baseline_fixed[suite]
        right = search[suite]
        comparisons[suite] = {
            'delta_elapsed_seconds': right['total_elapsed_seconds'] - left['total_elapsed_seconds'],
            'elapsed_ratio': right['total_elapsed_seconds'] / left['total_elapsed_seconds'],
            'delta_nodes': right['total_nodes'] - left['total_nodes'],
            'delta_leaves': right['total_leaves'] - left['total_leaves'],
            'delta_regret': right['regret'] - left['regret'],
            'delta_top1': right['top1_accuracy'] - left['top1_accuracy'],
            'selection_changed_count': sum(
                a[:3] != b[:3]
                for a, b in zip(
                    cast(list[list[Any]], left['selection']),
                    cast(list[list[Any]], right['selection']),
                    strict=True,
                )
            ),
        }
    payload = {
        'stage_id': f'{STAGE_ID}:f',
        'experiment_id': context.config['experiment_id'],
        'sources': context.sources,
        'assets': context.assets,
        'argv': list(sys.argv),
        'environment': common.environment_sample(),
        'validation_excluded': context.excluded,
        'finalist': finalist,
        'exactness': exactness,
        'search': {suite: _compact(result) for suite, result in search.items()},
        'baseline_fixed': {suite: _compact(result) for suite, result in baseline_fixed.items()},
        'comparisons': comparisons,
        'endgame_oracle': oracle,
        'game_analysis': _compact(ga),
    }
    _write(root / 'stage_f_search.json', payload)


_STAGES: dict[str, Callable[[Path], None]] = {
    'a': _stage_a,
    'b': _stage_b,
    'c': _stage_c,
    'c_paired': _stage_c_paired,
    'd': _stage_d,
    'e1': _stage_e1,
    'e2': _stage_e2,
    'e3': _stage_e3,
    'f': _stage_f_search,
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
            'tools.integration_1', root, f'{STAGE_ID}:{args.stage}', extra_args=(args.stage,)
        )
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    common.run_stage_main(root, f'{STAGE_ID}:{args.stage}', lambda: _STAGES[args.stage](root))


if __name__ == '__main__':
    main()
