"""Eval-3 Stage A2: 差分更新の追加方式と速度の再計測。

追補事前登録 `eval-3-20261227-02` に従い、逆差分更新・巻き戻しスタック・
遅延更新の完全一致と費用を確認する。あわせて速度候補の µs/eval を
Stage A と同じ条件で再計測し、結果を `research_data/eval-3-stage-a2/` に保存する。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter
from typing import Any, cast

from reversi_player.bitboard import BitPosition
from reversi_player.eval_3_model import IncrementalPatternModel
from tools import eval_3_common as common
from tools.phase7_longrun_os import replace_json

_STAGE_ID = 'eval-3-stage-a2-20261227-02'


def _json_dump(path: Path, value: object) -> None:
    """JSON を UTF-8 で原子的に保存する。"""
    replace_json(path, value)


def _trajectory_groups(
    steps: Sequence[tuple[BitPosition, BitPosition, str, str]],
) -> list[list[tuple[BitPosition, BitPosition, str, str]]]:
    """連続しない親子（別対局）で軌跡を区切る。"""
    groups: list[list[tuple[BitPosition, BitPosition, str, str]]] = []
    current: list[tuple[BitPosition, BitPosition, str, str]] = []
    previous: BitPosition | None = None
    for step in steps:
        parent, child, _turn, _child_turn = step
        if previous is not None and parent != previous:
            groups.append(current)
            current = []
        current.append(step)
        previous = child
    if current:
        groups.append(current)
    return groups


def _stats(values: Sequence[float]) -> dict[str, float | int]:
    """秒列を µs の代表値へ変換する。"""
    if not values:
        return {'samples': 0, 'median_us': 0.0, 'mean_us': 0.0, 'min_us': 0.0, 'max_us': 0.0}
    ordered = sorted(values)
    return {
        'samples': len(values),
        'median_us': statistics.median(ordered) * 1_000_000,
        'mean_us': sum(ordered) / len(ordered) * 1_000_000,
        'min_us': ordered[0] * 1_000_000,
        'max_us': ordered[-1] * 1_000_000,
    }


def _ratio(candidate: Sequence[float], reference: Sequence[float]) -> float | None:
    """中央値の比（候補/基準）を返す。"""
    if not candidate or not reference:
        return None
    denominator = statistics.median(reference)
    return statistics.median(candidate) / denominator if denominator else None


def _branch_pairs(
    steps: Sequence[tuple[BitPosition, BitPosition, str, str]],
) -> list[tuple[BitPosition, list[tuple[BitPosition, str]]]]:
    """軌跡の親局面から実際の兄弟盤面を作り、探索の兄弟切替を模す。"""
    result: list[tuple[BitPosition, list[tuple[BitPosition, str]]]] = []
    seen: set[tuple[int, int, str]] = set()
    for parent, _child, turn, _child_turn in steps:
        key = (parent.black, parent.white, turn)
        if key in seen:
            continue
        seen.add(key)
        moves = parent.legal_moves(turn)
        if len(moves) < 2:
            continue
        children: list[tuple[BitPosition, str]] = []
        for move in moves[:4]:
            child = parent.play(turn, move)
            if child.legal_mask('W' if turn == 'B' else 'B'):
                child_turn = 'W' if turn == 'B' else 'B'
            elif child.legal_mask(turn):
                child_turn = turn
            else:
                continue
            children.append((child, child_turn))
        if len(children) >= 2:
            result.append((parent, children))
        if len(result) >= 16:
            break
    return result


def _incremental_extensions(bundle: common.ModelBundle, family: str) -> dict[str, Any]:
    """逆差分・lazy・undo の完全一致と費用を測る。"""
    eager, base = bundle.incremental(family)
    lazy = IncrementalPatternModel(base, lazy=True)
    eager_undo = IncrementalPatternModel(base, keep_history=True)
    lazy_undo = IncrementalPatternModel(base, lazy=True, keep_history=True)
    steps = common.trajectory_steps(seed=20261227, games=4)
    groups = _trajectory_groups(steps)
    branches = _branch_pairs(steps)

    # 1. 完全一致: 軌跡の巻き戻しと分岐列を参照モデルと比較する。
    mismatches = 0
    lazy_mismatches = 0
    reverse_mismatches = 0
    for group in groups:
        parent0 = group[0][0]
        eager_undo.reset(parent0)
        lazy_undo.reset(parent0)
        lazy.reset(parent0)
        for _parent, child, _turn, child_turn in group:
            eager_undo.update(child)
            lazy.update(child)
            lazy_undo.update(child)
            for turn in ('B', 'W'):
                expected = base.black_value(child, turn)
                if eager_undo.black_value(turn) != expected:
                    mismatches += 1
                if lazy.black_value(turn) != expected:
                    lazy_mismatches += 1
                if lazy_undo.black_value(turn) != expected:
                    lazy_mismatches += 1
        # 履歴を逆順にたどり、各親盤面へ戻った値が参照と一致することを確かめる。
        for parent, _child, _turn, _child_turn in reversed(group):
            eager_undo.undo()
            lazy_undo.undo()
            for turn in ('B', 'W'):
                expected_parent = base.black_value(parent, turn)
                if eager_undo.black_value(turn) != expected_parent:
                    mismatches += 1
                if lazy_undo.black_value(turn) != expected_parent:
                    lazy_mismatches += 1
        # 逆差分更新は親盤面へ update し直して一致を確かめる。
        eager.reset(parent0)
        previous = parent0
        for _parent, child, _turn, _child_turn in group:
            eager.update(child)
            eager.update(previous)
            if eager.black_value('B') != base.black_value(previous, 'B'):
                reverse_mismatches += 1
            if eager.black_value('W') != base.black_value(previous, 'W'):
                reverse_mismatches += 1
            eager.update(child)
            previous = child
    branch_mismatches = 0
    for parent, children in branches:
        lazy_undo.reset(parent)
        for child, child_turn in children:
            lazy_undo.update(child)
            for turn in ('B', 'W'):
                if lazy_undo.black_value(turn) != base.black_value(child, turn):
                    branch_mismatches += 1
            lazy_undo.undo()
            for turn in ('B', 'W'):
                if lazy_undo.black_value(turn) != base.black_value(parent, turn):
                    branch_mismatches += 1

    # 2. 連続軌跡での費用（reset は別計測、update+参照を1手費用とする）。
    cycles = 7
    samples: dict[str, list[float]] = {
        'full_black': [],
        'eager_update_read': [],
        'lazy_update_read': [],
        'reverse_update': [],
    }
    reset_samples: dict[str, list[float]] = {'eager_reset': [], 'lazy_reset': []}
    for cycle in range(cycles):
        order = ['full_black', 'eager_update_read', 'lazy_update_read', 'reverse_update']
        if cycle % 2 == 1:
            order.reverse()
        for name in order:
            if name == 'full_black':
                started = perf_counter()
                for group in groups:
                    for _parent, child, _turn, child_turn in group:
                        _ = base.black_value(child, child_turn)
                samples[name].append(perf_counter() - started)
            elif name == 'eager_update_read':
                for group in groups:
                    started_reset = perf_counter()
                    eager.reset(group[0][0])
                    reset_samples['eager_reset'].append(perf_counter() - started_reset)
                    started = perf_counter()
                    for _parent, child, _turn, child_turn in group:
                        eager.update(child)
                        _ = eager.black_value(child_turn)
                    samples[name].append(perf_counter() - started)
            elif name == 'lazy_update_read':
                for group in groups:
                    started_reset = perf_counter()
                    lazy.reset(group[0][0])
                    reset_samples['lazy_reset'].append(perf_counter() - started_reset)
                    started = perf_counter()
                    for _parent, child, _turn, child_turn in group:
                        lazy.update(child)
                        _ = lazy.black_value(child_turn)
                    samples[name].append(perf_counter() - started)
            else:
                for group in groups:
                    eager.reset(group[0][0])
                    started = perf_counter()
                    for _parent, child, _turn, child_turn in group:
                        eager.update(child)
                        _ = eager.black_value(child_turn)
                        eager.update(group[0][0])
                    samples[name].append(perf_counter() - started)

    # 3. 兄弟切替（親→子→親へ戻る）と参照評価の比較。
    sibling: dict[str, list[float]] = {
        'full_black': [],
        'eager_undo_sibling': [],
        'lazy_undo_sibling': [],
        'reverse_sibling': [],
    }
    undo_only: dict[str, list[float]] = {'eager_undo': [], 'lazy_undo': []}
    for cycle in range(cycles):
        order = ['full_black', 'eager_undo_sibling', 'lazy_undo_sibling', 'reverse_sibling']
        if cycle % 2 == 1:
            order.reverse()
        for name in order:
            if name == 'full_black':
                started = perf_counter()
                for _parent, children in branches:
                    for child, child_turn in children:
                        _ = base.black_value(child, child_turn)
                sibling[name].append(perf_counter() - started)
            elif name == 'eager_undo_sibling':
                for parent, children in branches:
                    eager_undo.reset(parent)
                    for child, child_turn in children:
                        eager_undo.update(child)
                        _ = eager_undo.black_value(child_turn)
                        started = perf_counter()
                        eager_undo.undo()
                        undo_only['eager_undo'].append(perf_counter() - started)
                # 上記は合計時間に undo を含めないため、別途まとめて計時する。
                started = perf_counter()
                for parent, children in branches:
                    eager_undo.reset(parent)
                    for child, child_turn in children:
                        eager_undo.update(child)
                        _ = eager_undo.black_value(child_turn)
                        eager_undo.undo()
                sibling[name].append(perf_counter() - started)
            elif name == 'lazy_undo_sibling':
                for parent, children in branches:
                    lazy_undo.reset(parent)
                    for child, child_turn in children:
                        lazy_undo.update(child)
                        _ = lazy_undo.black_value(child_turn)
                        started = perf_counter()
                        lazy_undo.undo()
                        undo_only['lazy_undo'].append(perf_counter() - started)
                started = perf_counter()
                for parent, children in branches:
                    lazy_undo.reset(parent)
                    for child, child_turn in children:
                        lazy_undo.update(child)
                        _ = lazy_undo.black_value(child_turn)
                        lazy_undo.undo()
                sibling[name].append(perf_counter() - started)
            else:
                for parent, children in branches:
                    eager.reset(parent)
                    for child, child_turn in children:
                        eager.update(child)
                        _ = eager.black_value(child_turn)
                        eager.update(parent)
                started = perf_counter()
                for parent, children in branches:
                    eager.reset(parent)
                    for child, child_turn in children:
                        eager.update(child)
                        _ = eager.black_value(child_turn)
                        eager.update(parent)
                sibling[name].append(perf_counter() - started)

    def total_median_us(values: Sequence[float]) -> float:
        return statistics.median(values) * 1_000_000 if values else 0.0

    def per_operation(values: Sequence[float], count: int) -> list[float]:
        return [value / count for value in values] if count else []

    def count_children() -> int:
        return sum(len(children) for _parent, children in branches)

    def count_steps() -> int:
        return sum(len(group) for group in groups)

    step_count = count_steps()
    child_count = count_children()
    sequential = {
        name: _stats(per_operation(values, step_count)) for name, values in samples.items()
    }
    sequential_ratio = {
        name: _ratio(samples[name], samples['full_black'])
        for name in ('eager_update_read', 'lazy_update_read', 'reverse_update')
    }
    sibling_stats = {
        name: _stats(per_operation(values, child_count)) for name, values in sibling.items()
    }
    sibling_ratio = {
        name: _ratio(sibling[name], sibling['full_black'])
        for name in ('eager_undo_sibling', 'lazy_undo_sibling', 'reverse_sibling')
    }
    return {
        'family': family,
        'steps': len(steps),
        'groups': len(groups),
        'cycles': cycles,
        'branch_parents': len(branches),
        'branch_children': count_children(),
        'exactness': {
            'trajectory_mismatches_undo_eager': mismatches,
            'trajectory_mismatches_lazy': lazy_mismatches,
            'trajectory_mismatches_reverse': reverse_mismatches,
            'branch_mismatches_lazy_undo': branch_mismatches,
            'exact_match': (
                mismatches == 0
                and lazy_mismatches == 0
                and reverse_mismatches == 0
                and branch_mismatches == 0
            ),
        },
        'sequential': {
            'steps': count_steps(),
            'operation_stats': sequential,
            'ratio_over_full_black': sequential_ratio,
        },
        'reset': {name: _stats(values) for name, values in reset_samples.items()},
        'sibling_switch': {
            'children': count_children(),
            'operation_stats': sibling_stats,
            'ratio_over_full_black': sibling_ratio,
            'undo_only_stats': {name: _stats(v) for name, v in undo_only.items()},
        },
        'lazy_sequential_favorable': bool(
            sequential_ratio['lazy_update_read'] is not None
            and sequential_ratio['lazy_update_read'] < 1.0
        ),
        'lazy_sibling_favorable': bool(
            sibling_ratio['lazy_undo_sibling'] is not None
            and sibling_ratio['lazy_undo_sibling'] < 1.0
        ),
        'eager_sibling_favorable': bool(
            sibling_ratio['eager_undo_sibling'] is not None
            and sibling_ratio['eager_undo_sibling'] < 1.0
        ),
        'reverse_sibling_median_us': total_median_us(sibling['reverse_sibling']),
        'note': (
            '探索統合は兄弟切替または逐次更新の比が1.0未満かつ完全一致の場合のみ検討する。'
            '本結果は状態付き評価器を探索へ組み込む前の研究用プロトタイプ費用である。'
        ),
    }


def _speed_recheck(bundle: common.ModelBundle) -> dict[str, Any]:
    """Stage A と同じ条件で速度候補の µs/eval を再計測する。"""
    validation, _excluded = common.load_validation(200)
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
    measured = common.measure_eval_cost(evaluators, validation, repeats=25, rounds=3)
    ratios: dict[str, Any] = {}
    for family in ('lines', 'rich'):
        base = float(cast(float, measured[f'eval2_{family}']['masked_us_per_eval_median']))
        for variant in ('fast', 'fast_array', 'array', 'quant16', 'quant8'):
            cid = f'{variant}_{family}'
            cand = float(cast(float, measured[cid]['masked_us_per_eval_median']))
            ratio = cand / base if base else None
            ratios[cid] = {
                'original_masked_us': base,
                'candidate_masked_us': cand,
                'ratio': ratio,
                'speedup_percent': (1.0 - ratio) * 100.0 if ratio is not None else None,
            }
    return {'measured': measured, 'ratios': ratios}


def _run(root: Path) -> None:
    """Stage A2 の全タスクを実行し、原証拠と inventory を保存する。"""
    root.mkdir(parents=True, exist_ok=True)
    ck_dir = root / 'checkpoints'
    ck_dir.mkdir(parents=True, exist_ok=True)
    assets = common.verify_fixed_assets()
    sources = common.source_fingerprints(
        extra=('tools/eval_3_stage_a2.py', 'reversi_player/eval_3_model.py')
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
    total = 2
    try:
        bundle = common.ModelBundle()
        tasks: list[tuple[str, Any]] = [
            (
                'incremental_extensions',
                lambda: {
                    family: _incremental_extensions(bundle, family) for family in ('lines', 'rich')
                },
            ),
            ('speed_recheck', lambda: _speed_recheck(bundle)),
        ]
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
        summary = {
            'stage_id': _STAGE_ID,
            'experiment': common.EXPERIMENT_ID,
            'assets': assets,
            'sources': sources,
            'argv': list(sys.argv),
            'pinned_cpu_mask': pinned,
            'start_environment': start,
            'end_environment': common.environment_sample(),
            'counts': {
                'completed_tasks': completed,
                'total_tasks': total,
                'failures': len(failures),
                'failure_details': failures,
            },
            'incremental_extensions': results['incremental_extensions'],
            'speed_recheck': results['speed_recheck'],
        }
        _json_dump(root / 'stage_a2.json', summary)
        common.write_inventory(root)
        common.emit(
            root,
            _STAGE_ID,
            stage='complete',
            completed_tasks=completed,
            total_tasks=total,
            failures=0,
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


def _analyze(root: Path) -> dict[str, Any]:
    """保存済み Stage A2 の要約を返す。"""
    data = json.loads((root / 'stage_a2.json').read_bytes())
    return {
        'stage_id': _STAGE_ID,
        'counts': data['counts'],
        'incremental_extensions': data['incremental_extensions'],
        'speed_ratios': data['speed_recheck']['ratios'],
    }


def main(argv: Sequence[str] | None = None) -> None:
    """launch / run / status / analyze を提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('launch', 'run', 'status', 'analyze'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args(argv)
    root = args.directory.resolve()
    if args.action == 'launch':
        info = common.launch_detached('tools.eval_3_stage_a2', root, _STAGE_ID)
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
