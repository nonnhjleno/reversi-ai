"""Eval-3 Stage B: 軽量化・射影・三位一体ハイブリッドの教師指標と固定探索。

ハイブリッドの境界・重みは `tune` 分割だけで順位付けし、`holdout_validation`
は選択に使わず検証値として保存する。結果は `research_data/eval-3-stage-b/`。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

from tools import eval_3_common as common
from tools.phase7_longrun_os import replace_json

_STAGE_ID = 'eval-3-stage-b-20261227-01'

_BASE_CANDIDATES: tuple[str, ...] = (
    'eval1b_l4',
    'eval2_lines',
    'fast_lines',
    'fast_array_lines',
    'array_lines',
    'quant16_lines',
    'quant8_lines',
    'lines_min4',
    'lines_nocorner',
    'eval2_rich',
    'fast_rich',
    'fast_array_rich',
    'array_rich',
    'quant16_rich',
    'quant8_rich',
    'rich_core6',
    'rich_nocorner',
    'hybrid_phase',
    'hybrid_blend',
    'hybrid_tuned',
)

_HYBRID_PHASE: tuple[int, ...] = (20, 40)
_HYBRID_BLEND: tuple[float, ...] = (1.0, 1.0, 1.0)

_WEIGHT_GRID: tuple[tuple[float, float, float], ...] = (
    (1.0, 0.0, 0.0),
    (0.0, 1.0, 0.0),
    (0.0, 0.0, 1.0),
    (0.5, 0.5, 0.0),
    (0.5, 0.0, 0.5),
    (0.0, 0.5, 0.5),
    (1.0, 1.0, 1.0),
    (0.5, 0.25, 0.25),
    (0.25, 0.5, 0.25),
    (0.25, 0.25, 0.5),
    (0.2, 0.4, 0.4),
    (0.4, 0.2, 0.4),
    (0.4, 0.4, 0.2),
)


def _bounds_grid() -> tuple[tuple[int, int], ...]:
    """左16〜32・右36〜56の4刻み境界候補を固定順で返す。"""
    return tuple(
        (left, right) for left in range(16, 33, 4) for right in range(36, 57, 4) if left < right
    )


def _grid_specs() -> list[dict[str, object]]:
    """ハイブリッド探索グリッドの全設定を決定的順序で返す。"""
    specs: list[dict[str, object]] = []
    for left, right in _bounds_grid():
        specs.append(
            {
                'grid_id': f'bounds-{left}-{right}',
                'kind': 'bounds',
                'bounds': [left, right],
                'weights': None,
            }
        )
    for index, weights in enumerate(_WEIGHT_GRID):
        specs.append(
            {
                'grid_id': f'weights-{index:02d}',
                'kind': 'weights',
                'bounds': None,
                'weights': list(weights),
            }
        )
    return specs


def _config_from_grid(spec: dict[str, object]) -> dict[str, object]:
    """グリッド設定を selection.json 用のハイブリッド設定へ変換する。"""
    return {
        'bounds': spec['bounds'],
        'weights': spec['weights'],
        'grid_id': spec['grid_id'],
        'kind': spec['kind'],
    }


def _hybrid_from_config(
    bundle: common.ModelBundle,
    candidate_id: str,
    config: dict[str, object],
) -> common.CandidateEvaluator:
    """selection 設定からハイブリッド評価器を構築する。"""
    bounds_raw = config.get('bounds')
    weights_raw = config.get('weights')
    bounds = tuple(cast(Sequence[int], bounds_raw)) if bounds_raw is not None else None
    weights = tuple(cast(Sequence[float], weights_raw)) if weights_raw is not None else None
    return bundle.make_hybrid(candidate_id, bounds=bounds, weights=weights)


def _ensure_selection(
    root: Path,
    bundle: common.ModelBundle,
    grid_results: Sequence[dict[str, object]],
) -> dict[str, object]:
    """チューニング分割の結果だけで hybrid_tuned を固定し selection を保存する。"""

    def tune_key(item: dict[str, object]) -> tuple[float, float, int]:
        tune = cast(dict[str, object], item['tune'])
        return (
            float(cast(float, tune['regret'])),
            float(cast(float, tune['rmse'])),
            int(cast(int, item['order'])),
        )

    ranked = sorted(grid_results, key=tune_key)
    best = ranked[0]
    selection: dict[str, object] = {
        'experiment': common.EXPERIMENT_ID,
        'selection_rule': (
            'minimum tune regret, then tune RMSE, then fixed grid order; '
            'holdout_validation is not used for selection'
        ),
        'hybrids': {
            'hybrid_phase': {
                'bounds': list(_HYBRID_PHASE),
                'weights': None,
                'kind': 'fixed_phase_baseline',
            },
            'hybrid_blend': {
                'bounds': None,
                'weights': list(_HYBRID_BLEND),
                'kind': 'fixed_blend_baseline',
            },
            'hybrid_tuned': {
                **_config_from_grid(best),
                'kind': 'tuned_by_tune_regret_then_rmse',
            },
        },
        'grid_count': len(grid_results),
        'bounds_grid': [list(item) for item in _bounds_grid()],
        'weight_grid': [list(item) for item in _WEIGHT_GRID],
        'ranking_top10': [
            {
                'grid_id': item['grid_id'],
                'bounds': item['bounds'],
                'weights': item['weights'],
                'tune': item['tune'],
                'holdout_validation': item['holdout_validation'],
            }
            for item in ranked[:10]
        ],
        'best': {
            'grid_id': best['grid_id'],
            'bounds': best['bounds'],
            'weights': best['weights'],
            'tune': best['tune'],
            'holdout_validation': best['holdout_validation'],
        },
    }
    replace_json(root / 'selection.json', selection)
    replace_json(common.STAGE_B_SELECTION, selection)
    return selection


def _run(root: Path) -> None:
    """Stage B の全タスクを再開可能なチェックポイント付きで実行する。"""
    root.mkdir(parents=True, exist_ok=True)
    ck_dir = root / 'checkpoints'
    ck_dir.mkdir(parents=True, exist_ok=True)
    assets = common.verify_fixed_assets()
    sources = common.source_fingerprints(extra=('tools/eval_3_stage_b.py',))
    pinned = common.pin_single_cpu()
    start = common.environment_sample()
    common.emit(
        root,
        _STAGE_ID,
        stage='started',
        assets=assets,
        sources=sources,
        pinned_cpu_mask=pinned,
        environment=start,
    )
    failures: list[dict[str, str]] = []
    try:
        bundle = common.ModelBundle()
        validation, excluded = common.load_validation(2211)
        prepared = common.prepare_positions(validation)
        val_200 = validation[:200]
        tune_games = {
            item.example.game
            for item in validation
            if common.split_name(item.example.game) == 'tune'
        }
        holdout_games = {
            item.example.game
            for item in validation
            if common.split_name(item.example.game) == 'holdout_validation'
        }
        overlap = sorted(tune_games & holdout_games)
        if overlap:
            raise ValueError(f'split_overlap: {overlap[:3]}')
        split_info = {
            'rule': 'SHA-256(game_id) lowest bit: even=tune, odd=holdout_validation',
            'tune_positions': sum(p.split == 'tune' for p in prepared),
            'holdout_positions': sum(p.split == 'holdout_validation' for p in prepared),
            'tune_games': len(tune_games),
            'holdout_games': len(holdout_games),
            'overlap_games': 0,
            'validation_excluded': excluded,
        }

        grid_specs = _grid_specs()
        grid_dir = ck_dir / 'hybrid_grid'
        grid_dir.mkdir(parents=True, exist_ok=True)

        # ハイブリッド選択はグリッド評価を先に完了させてから固定する。
        grid_results: list[dict[str, object]] = []
        for order, spec in enumerate(grid_specs):
            grid_id = str(spec['grid_id'])
            path = grid_dir / f'{grid_id}.json'
            if path.is_file():
                row = cast(dict[str, object], json.loads(path.read_bytes())['result'])
            else:
                common.check_resources(root)
                common.emit(
                    root,
                    _STAGE_ID,
                    stage='grid_started',
                    grid_id=grid_id,
                    order=order,
                    total_grid=len(grid_specs),
                    environment=common.environment_sample(),
                )
                bounds = (
                    tuple(cast(Sequence[int], spec['bounds']))
                    if spec['bounds'] is not None
                    else None
                )
                weights = (
                    tuple(cast(Sequence[float], spec['weights']))
                    if spec['weights'] is not None
                    else None
                )
                evaluator = bundle.make_hybrid(f'grid_{grid_id}', bounds=bounds, weights=weights)
                metrics = common.teacher_metrics(evaluator, prepared)
                row = {
                    'order': order,
                    'grid_id': grid_id,
                    'kind': spec['kind'],
                    'bounds': spec['bounds'],
                    'weights': spec['weights'],
                    'tune': metrics['tune'],
                    'holdout_validation': metrics['holdout_validation'],
                    'all': metrics['all'],
                    'table_bytes': evaluator.table_bytes,
                }
                replace_json(
                    path,
                    {'stage_id': _STAGE_ID, 'grid_id': grid_id, 'result': row},
                )
            grid_results.append(row)

        selection = _ensure_selection(root, bundle, grid_results)
        selection_sha = common.sha256_file(common.STAGE_B_SELECTION)
        tuned_config = cast(
            dict[str, object],
            cast(dict[str, object], selection['hybrids'])['hybrid_tuned'],
        )

        def candidate_evaluator(candidate_id: str) -> common.CandidateEvaluator:
            if candidate_id == 'hybrid_phase':
                return _hybrid_from_config(
                    bundle,
                    candidate_id,
                    {'bounds': list(_HYBRID_PHASE), 'weights': None},
                )
            if candidate_id == 'hybrid_blend':
                return _hybrid_from_config(
                    bundle,
                    candidate_id,
                    {'bounds': None, 'weights': list(_HYBRID_BLEND)},
                )
            if candidate_id == 'hybrid_tuned':
                return _hybrid_from_config(bundle, candidate_id, tuned_config)
            return bundle.evaluator(candidate_id)

        # 固定候補の教師指標（tune / holdout_validation / all）。
        for candidate_id in _BASE_CANDIDATES:
            path = ck_dir / f'teacher-{candidate_id}.json'
            if path.is_file():
                continue
            common.check_resources(root)
            common.emit(
                root,
                _STAGE_ID,
                stage='teacher_started',
                candidate=candidate_id,
                environment=common.environment_sample(),
            )
            evaluator = candidate_evaluator(candidate_id)
            metrics = common.teacher_metrics(evaluator, prepared)
            replace_json(
                path,
                {
                    'stage_id': _STAGE_ID,
                    'candidate_id': candidate_id,
                    'result': {
                        **evaluator.metadata(),
                        'metrics': metrics,
                    },
                },
            )

        # 固定 D4 / D6 を全候補で val_200 に実行。
        policies: dict[str, tuple[Callable[[], Any], int | None]] = {
            'fixed_d4': (common.d4_policy, None),
            'fixed_d6': (common.d6_policy, None),
        }
        for suite_name, (policy_fn, limit_ns) in policies.items():
            for candidate_id in _BASE_CANDIDATES:
                path = ck_dir / f'{suite_name}-{candidate_id}.json'
                if path.is_file():
                    continue
                common.check_resources(root)
                common.emit(
                    root,
                    _STAGE_ID,
                    stage='search_started',
                    suite=suite_name,
                    candidate=candidate_id,
                    environment=common.environment_sample(),
                )
                evaluator = candidate_evaluator(candidate_id)
                result = common.run_search_suite(
                    evaluator,
                    val_200,
                    policy=policy_fn(),
                    limit_ns=limit_ns,
                    tt=common.TT_OFF,
                )
                replace_json(
                    path,
                    {
                        'stage_id': _STAGE_ID,
                        'suite': suite_name,
                        'candidate_id': candidate_id,
                        'result': result,
                    },
                )

        # 集計と同一モデル内・同意味論候補の選択一致確認。
        teacher: dict[str, Any] = {}
        for candidate_id in _BASE_CANDIDATES:
            raw = json.loads((ck_dir / f'teacher-{candidate_id}.json').read_bytes())['result']
            teacher[candidate_id] = raw
        searches: dict[str, dict[str, Any]] = {'fixed_d4': {}, 'fixed_d6': {}}
        for suite_name in ('fixed_d4', 'fixed_d6'):
            for candidate_id in _BASE_CANDIDATES:
                raw = json.loads((ck_dir / f'{suite_name}-{candidate_id}.json').read_bytes())[
                    'result'
                ]
                searches[suite_name][candidate_id] = {
                    k: v for k, v in raw.items() if k != 'selection'
                } | {'selection': raw['selection']}
        consistency: dict[str, Any] = {}
        for family in ('lines', 'rich'):
            base_id = f'eval2_{family}'
            for suite_name in ('fixed_d4', 'fixed_d6'):
                base_sel = searches[suite_name][base_id]['selection_sha256']
                for variant in ('fast', 'fast_array', 'array'):
                    cid = f'{variant}_{family}'
                    consistency[f'{suite_name}:{cid}'] = {
                        'matches_eval2_selection': (
                            searches[suite_name][cid]['selection_sha256'] == base_sel
                        ),
                        'base_selection_sha256': base_sel,
                        'candidate_selection_sha256': searches[suite_name][cid]['selection_sha256'],
                    }
        # 固定 D4/D6 の同一候補における決定的な再実行一致（先頭20局面）。
        repeat_checks: dict[str, dict[str, object]] = {}
        repeat_positions = val_200[:20]
        for suite_name, (policy_fn, limit_ns) in policies.items():
            for candidate_id in (
                'eval1b_l4',
                'eval2_lines',
                'eval2_rich',
                'hybrid_tuned',
            ):
                evaluator = candidate_evaluator(candidate_id)
                repeated = common.run_search_suite(
                    evaluator,
                    repeat_positions,
                    policy=policy_fn(),
                    limit_ns=limit_ns,
                    tt=common.TT_OFF,
                )
                full_selection = searches[suite_name][candidate_id]['selection'][
                    : len(repeat_positions)
                ]
                repeat_checks[f'{suite_name}:{candidate_id}'] = {
                    'positions': len(repeat_positions),
                    'repeat_selection_sha256': repeated['selection_sha256'],
                    'matches_first_slice': repeated['selection'] == full_selection,
                }

        non_l4_ranking = sorted(
            (
                {
                    'candidate_id': candidate_id,
                    'holdout_validation': teacher[candidate_id]['metrics']['holdout_validation'],
                    'tune': teacher[candidate_id]['metrics']['tune'],
                    'all': teacher[candidate_id]['metrics']['all'],
                    'table_bytes': teacher[candidate_id]['table_bytes'],
                }
                for candidate_id in _BASE_CANDIDATES
                if candidate_id != 'eval1b_l4'
            ),
            key=lambda row: (
                float(cast(float, row['holdout_validation']['regret'])),
                float(cast(float, row['holdout_validation']['rmse'])),
                str(row['candidate_id']),
            ),
        )
        summary = {
            'stage_id': _STAGE_ID,
            'experiment': common.EXPERIMENT_ID,
            'assets': assets,
            'sources': sources,
            'argv': list(sys.argv),
            'pinned_cpu_mask': pinned,
            'start_environment': start,
            'end_environment': common.environment_sample(),
            'split': split_info,
            'candidates': list(_BASE_CANDIDATES),
            'selection_sha256': selection_sha,
            'selection': selection,
            'teacher': teacher,
            'searches': searches,
            'speed_only_selection_consistency': consistency,
            'fixed_depth_repeat_checks': repeat_checks,
            'non_l4_ranking_by_holdout_regret': non_l4_ranking,
            'counts': {
                'teacher_candidates': len(teacher),
                'grid_configs': len(grid_results),
                'search_results': sum(len(v) for v in searches.values()),
                'failures': len(failures),
                'failure_details': failures,
            },
        }
        replace_json(root / 'stage_b.json', summary)
        common.write_inventory(root)
        common.emit(
            root,
            _STAGE_ID,
            stage='complete',
            counts=summary['counts'],
        )
    except BaseException as failure:
        common.emit(
            root,
            _STAGE_ID,
            stage='failed',
            error=f'{type(failure).__name__}: {failure}',
        )
        raise


def _analyze(root: Path) -> dict[str, Any]:
    """保存済み Stage B 結果の要点を返す。"""
    data = json.loads((root / 'stage_b.json').read_bytes())
    return {
        'stage_id': _STAGE_ID,
        'split': data['split'],
        'selection': data['selection']['best'],
        'non_l4_ranking_by_holdout_regret': data['non_l4_ranking_by_holdout_regret'][:8],
        'speed_only_selection_consistency': data['speed_only_selection_consistency'],
        'fixed_depth_repeat_checks': data['fixed_depth_repeat_checks'],
        'counts': data['counts'],
    }


def main(argv: Sequence[str] | None = None) -> None:
    """launch / run / status / analyze を提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('launch', 'run', 'status', 'analyze'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args(argv)
    root = args.directory.resolve()
    if args.action == 'launch':
        info = common.launch_detached('tools.eval_3_stage_b', root, _STAGE_ID)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    if args.action == 'status':
        print(json.dumps(common.status_payload(root), ensure_ascii=False))
        return
    if args.action == 'analyze':
        print(json.dumps(_analyze(root), ensure_ascii=False, indent=2))
        return
    common.run_stage_main(root, _STAGE_ID, lambda: _run(root))


if __name__ == '__main__':
    main()
