"""Eval-3 Stage A: 評価器内部・表現の完全一致、単体費用、差分更新、量子化を測る。

実行結果は `research_data/eval-3-stage-a/` に保存する。固定資産と Eval-2 以前の
原証拠は読み取りのみで変更しない。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter
from typing import Any, cast

from reversi_player.bitboard import BitPosition
from tools import eval_3_common as common
from tools.phase7_longrun_os import replace_json

_STAGE_ID = 'eval-3-stage-a-20261227-01'
_ROOT = common.STAGE_A_DIR


def _json_dump(path: Path, value: object) -> None:
    """JSON を UTF-8・インデント付きで原子的に保存する。"""
    replace_json(path, value)


def _trajectory_groups(
    steps: Sequence[tuple[BitPosition, BitPosition, str, str]],
) -> list[list[tuple[BitPosition, BitPosition, str, str]]]:
    """連続しない親子（別対局）で軌跡を区切る。"""
    groups: list[list[tuple[BitPosition, BitPosition, str, str]]] = []
    current: list[tuple[BitPosition, BitPosition, str, str]] = []
    previous: BitPosition | None = None
    for step in steps:
        parent, child, turn, child_turn = step
        if previous is not None and parent != previous:
            groups.append(current)
            current = []
        current.append(step)
        previous = child
    if current:
        groups.append(current)
    return groups


def _incremental_task(bundle: common.ModelBundle, family: str) -> dict[str, Any]:
    """固定軌跡で差分更新の完全一致と更新費用を測る。"""
    model, base = bundle.incremental(family)
    steps = common.trajectory_steps(seed=20261227, games=4)
    groups = _trajectory_groups(steps)
    mismatches = 0
    first_mismatch: dict[str, object] | None = None
    updated_counts: list[int] = []
    # 完全一致の確認: 各対局の先頭を reset し、以降を update でたどる。
    for group in groups:
        first = group[0]
        model.reset(first[0])
        updated_counts.append(model.update(first[1]))
        for parent, child, _turn, child_turn in group:
            if parent != first[0] or child != first[1]:
                updated_counts.append(model.update(child))
            expected_black = base.black_value(child, child_turn)
            expected_leaf = base(child, child_turn)
            got_black = model.black_value(child_turn)
            got_leaf = model.leaf_value(child_turn)
            if got_black != expected_black or got_leaf != expected_leaf:
                mismatches += 1
                if first_mismatch is None:
                    first_mismatch = {
                        'black': child.black,
                        'white': child.white,
                        'turn': child_turn,
                        'expected_black': expected_black,
                        'got_black': got_black,
                        'expected_leaf': expected_leaf,
                        'got_leaf': got_leaf,
                    }
    # 費用: 各対局で reset した後、連続する子へ update し、値を読む。
    # 交互ラウンドで差分更新と全評価の順序を入れ替える。
    cycles = 5
    inc_ns: list[float] = []
    full_ns: list[float] = []
    cold_ns: list[float] = []
    reset_ns: list[float] = []
    for cycle in range(cycles):
        if cycle % 2 == 0:
            # 差分更新（reset は別計測、update+参照を1手費用とする）。
            for group in groups:
                started = perf_counter()
                model.reset(group[0][0])
                reset_ns.append(perf_counter() - started)
                for _parent, child, _turn, child_turn in group:
                    started = perf_counter()
                    model.update(child)
                    _ = model.black_value(child_turn)
                    inc_ns.append(perf_counter() - started)
            for group in groups:
                for _parent, child, _turn, child_turn in group:
                    started = perf_counter()
                    _ = base.black_value(child, child_turn)
                    full_ns.append(perf_counter() - started)
                    started = perf_counter()
                    _ = base(child, child_turn)
                    cold_ns.append(perf_counter() - started)
        else:
            for group in groups:
                for _parent, child, _turn, child_turn in group:
                    started = perf_counter()
                    _ = base.black_value(child, child_turn)
                    full_ns.append(perf_counter() - started)
                    started = perf_counter()
                    _ = base(child, child_turn)
                    cold_ns.append(perf_counter() - started)
            for group in groups:
                started = perf_counter()
                model.reset(group[0][0])
                reset_ns.append(perf_counter() - started)
                for _parent, child, _turn, child_turn in group:
                    started = perf_counter()
                    model.update(child)
                    _ = model.black_value(child_turn)
                    inc_ns.append(perf_counter() - started)

    def stats(values: Sequence[float]) -> dict[str, float]:
        ordered = sorted(values)
        return {
            'mean_us': sum(values) / len(values) * 1_000_000,
            'median_us': ordered[len(ordered) // 2] * 1_000_000,
            'min_us': ordered[0] * 1_000_000,
            'max_us': ordered[-1] * 1_000_000,
            'samples': len(values),
        }

    inc = stats(inc_ns)
    full = stats(full_ns)
    reset = stats(reset_ns)
    ratio = inc['median_us'] / full['median_us'] if full['median_us'] else None
    cold_plus_update = reset['median_us'] + inc['median_us']
    cold_ratio = cold_plus_update / full['median_us'] if full['median_us'] else None
    return {
        'family': family,
        'model_variants': model.variant_count,
        'games': len(groups),
        'steps': len(steps),
        'cycles': cycles,
        'exact_match': mismatches == 0,
        'mismatches': mismatches,
        'first_mismatch': first_mismatch,
        'updated_variants_per_step': {
            'min': min(updated_counts),
            'median': sorted(updated_counts)[len(updated_counts) // 2],
            'max': max(updated_counts),
        },
        'update_plus_read': inc,
        'full_black_value': full,
        'full_leaf_call': stats(cold_ns),
        'reset_cost': reset,
        'ratio_update_plus_read_over_full_black': ratio,
        'cold_reset_plus_update_us': cold_plus_update,
        'ratio_cold_reset_plus_update_over_full_black': cold_ratio,
        'sequential_update_plus_read_favorable': bool(ratio is not None and ratio < 1.0),
        # 探索統合にはリセットなしの親子更新と巻き戻しが必要。現実装は reset で
        # 経路を戻すため、1ノードあたりの冷リセット費用を含めると不利になる。
        'favorable_for_search': bool(cold_ratio is not None and cold_ratio < 1.0),
        'not_integrated_reason': (
            'resetなしの逐次更新は全評価より軽いが、探索で兄弟へ戻るための'
            '巻き戻しAPIがなく、冷リセット込みでは全評価より高費用'
        ),
    }


def _exactness_task(
    bundle: common.ModelBundle,
    family: str,
    validation_boards: Sequence[BitPosition],
    random_boards: Sequence[BitPosition],
) -> dict[str, Any]:
    """速度変更候補の完全一致を検証する。"""
    reference = bundle.evaluator(f'eval2_{family}')
    validation_pairs = [(board, turn) for board in validation_boards for turn in ('B', 'W')]
    random_pairs = [(board, turn) for board in random_boards for turn in ('B', 'W')]
    candidates = (
        f'fast_{family}',
        f'fast_array_{family}',
        f'array_{family}',
    )
    results: dict[str, Any] = {}
    all_exact = True
    for candidate_id in candidates:
        candidate = bundle.evaluator(candidate_id)
        on_validation = common.exactness_check(reference, candidate, validation_pairs)
        on_random = common.exactness_check(reference, candidate, random_pairs)
        exact = bool(on_validation['exact_match'] and on_random['exact_match'])
        all_exact = all_exact and exact
        results[candidate_id] = {
            'table_bytes': candidate.table_bytes,
            'validation': on_validation,
            'random': on_random,
            'exact_match': exact,
        }
    return {
        'family': family,
        'validation_positions': len(validation_boards),
        'validation_cases_per_turn': len(validation_pairs),
        'random_positions': len(random_boards),
        'random_cases_per_turn': len(random_pairs),
        'candidates': results,
        'all_exact': all_exact,
    }


def _quantization_task(
    bundle: common.ModelBundle,
    prepared: Sequence[common.PreparedPosition],
) -> dict[str, Any]:
    """量子化候補と元モデルの教師指標（誤差最大・平均を含む）を測る。"""
    result: dict[str, Any] = {}
    for family in ('lines', 'rich'):
        family_result: dict[str, Any] = {}
        for variant in ('eval2', 'quant16', 'quant8'):
            candidate_id = f'{variant}_{family}'
            evaluator = bundle.evaluator(candidate_id)
            metrics = common.teacher_metrics(evaluator, prepared)
            family_result[candidate_id] = {
                **evaluator.metadata(),
                'metrics': metrics,
            }
        result[family] = family_result
    return result


def _run(root: Path) -> None:
    """Stage A の全タスクを実行し、チェックポイントと集計を保存する。"""
    root.mkdir(parents=True, exist_ok=True)
    ck_dir = root / 'checkpoints'
    ck_dir.mkdir(parents=True, exist_ok=True)
    assets = common.verify_fixed_assets()
    sources = common.source_fingerprints(
        extra=(
            'tools/eval_3_stage_a.py',
            'tools/eval_3_common.py',
        )
    )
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
    completed = 0
    total = 7

    try:
        bundle = common.ModelBundle()
        validation, excluded = common.load_validation(2211)
        prepared = common.prepare_positions(validation)
        validation_boards = [item.example.board for item in validation]
        random_boards = common.synthetic_boards(2048, seed=20261227)
        val_200 = validation[:200]

        tasks: list[tuple[str, Any]] = []

        def exactness_all() -> dict[str, Any]:
            return {
                'families': {
                    family: _exactness_task(bundle, family, validation_boards, random_boards)
                    for family in ('lines', 'rich')
                },
                'validation_excluded': excluded,
                'split_positions': {
                    'tune': sum(p.split == 'tune' for p in prepared),
                    'holdout_validation': sum(p.split == 'holdout_validation' for p in prepared),
                },
            }

        def speed_all() -> dict[str, Any]:
            ids = (
                'eval1b_l4',
                'eval2_lines',
                'fast_lines',
                'fast_array_lines',
                'array_lines',
                'quant16_lines',
                'quant8_lines',
                'eval2_rich',
                'fast_rich',
                'fast_array_rich',
                'array_rich',
                'quant16_rich',
                'quant8_rich',
            )
            evaluators = [bundle.evaluator(candidate_id) for candidate_id in ids]
            measured = common.measure_eval_cost(evaluators, val_200, repeats=25, rounds=3)
            promotions: dict[str, Any] = {}
            for family in ('lines', 'rich'):
                base = float(
                    cast(
                        float,
                        measured[f'eval2_{family}']['masked_us_per_eval_median'],
                    )
                )
                for variant in ('fast', 'fast_array', 'array'):
                    cid = f'{variant}_{family}'
                    cand = float(
                        cast(
                            float,
                            measured[cid]['masked_us_per_eval_median'],
                        )
                    )
                    promotions[cid] = {
                        'original_masked_us': base,
                        'candidate_masked_us': cand,
                        'missing_ratio': cand / base if base else None,
                        'speed_ratio_le_0_85': bool(base and cand / base <= 0.85),
                        'exactness_recorded_separately': True,
                    }
            return {'measured': measured, 'speed_ratios': promotions}

        def incremental_all() -> dict[str, Any]:
            return {family: _incremental_task(bundle, family) for family in ('lines', 'rich')}

        tasks = [
            ('exactness', exactness_all),
            ('speed', speed_all),
            ('incremental', incremental_all),
            ('quantization', lambda: _quantization_task(bundle, prepared)),
        ]
        total = len(tasks)
        results: dict[str, Any] = {}
        for name, fn in tasks:
            ck = ck_dir / f'{name}.json'
            if ck.is_file():
                results[name] = json.loads(ck.read_bytes())['result']
                completed += 1
                continue
            common.emit(
                root,
                _STAGE_ID,
                stage='task_started',
                task=name,
                completed_tasks=completed,
                total_tasks=total,
            )
            try:
                result = fn()
            except Exception as failure:
                failures.append({'task': name, 'error': f'{type(failure).__name__}: {failure}'})
                common.emit(
                    root,
                    _STAGE_ID,
                    stage='task_failed',
                    task=name,
                    error=f'{type(failure).__name__}: {failure}',
                )
                raise
            _json_dump(ck, {'stage_id': _STAGE_ID, 'task': name, 'result': result})
            results[name] = result
            completed += 1
            common.emit(
                root,
                _STAGE_ID,
                stage='checkpoint_saved',
                task=name,
                completed_tasks=completed,
                total_tasks=total,
            )

        exactness = results['exactness']
        speed = results['speed']
        promoted: list[str] = []
        for family in ('lines', 'rich'):
            family_exact = exactness['families'][family]
            for variant in ('fast', 'fast_array', 'array'):
                cid = f'{variant}_{family}'
                exact = bool(family_exact['candidates'][cid]['exact_match'])
                ratio = speed['speed_ratios'][cid]['missing_ratio']
                passes = bool(exact and ratio is not None and ratio <= 0.85)
                speed['speed_ratios'][cid]['exact_match'] = exact
                speed['speed_ratios'][cid]['promoted'] = passes
                if passes:
                    promoted.append(cid)
        quantization = results['quantization']
        quant_eval = {
            family: {cid: data['metrics']['all'] for cid, data in family_data.items()}
            for family, family_data in quantization.items()
        }
        summary = {
            'stage_id': _STAGE_ID,
            'experiment': common.EXPERIMENT_ID,
            'assets': assets,
            'sources': sources,
            'argv': list(sys.argv),
            'cwd': str(Path.cwd()),
            'pinned_cpu_mask': pinned,
            'start_environment': start,
            'end_environment': common.environment_sample(),
            'counts': {
                'completed_tasks': completed,
                'total_tasks': total,
                'failures': len(failures),
                'failure_details': failures,
            },
            'exactness': exactness,
            'speed': speed,
            'promoted_fast_candidates': promoted,
            'incremental': results['incremental'],
            'quantization': {
                'details': quantization,
                'summary_all': quant_eval,
            },
        }
        _json_dump(root / 'stage_a.json', summary)
        common.write_inventory(root)
        common.emit(
            root,
            _STAGE_ID,
            stage='complete',
            completed_tasks=completed,
            total_tasks=total,
            failures=len(failures),
        )
    except BaseException as failure:
        common.emit(
            root,
            _STAGE_ID,
            stage='failed',
            completed_tasks=completed,
            total_tasks=total,
            failures=len(failures) + 1,
            error=f'{type(failure).__name__}: {failure}',
        )
        raise
    finally:
        pass


def _analyze(root: Path) -> dict[str, Any]:
    """保存済み Stage A 集計を返す。"""
    path = root / 'stage_a.json'
    if not path.is_file():
        raise FileNotFoundError(path)
    data = json.loads(path.read_bytes())
    return {
        'stage_id': _STAGE_ID,
        'counts': data['counts'],
        'promoted_fast_candidates': data['promoted_fast_candidates'],
        'speed_ratios': data['speed']['speed_ratios'],
        'incremental': data['incremental'],
    }


def main(argv: Sequence[str] | None = None) -> None:
    """launch / run / status / analyze を提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('launch', 'run', 'status', 'analyze'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args(argv)
    root = args.directory.resolve()
    if args.action == 'launch':
        info = common.launch_detached('tools.eval_3_stage_a', root, _STAGE_ID)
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
