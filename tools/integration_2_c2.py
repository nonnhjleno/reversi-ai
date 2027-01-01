"""Integration-2 の高速混合評価を追加で検証する。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from reversi_player.eval_3_model import EvaluatorComponent, HybridEvaluator
from tools import eval_3_common as common
from tools import integration_2, integration_2_runtime
from tools.experiment_environment import Environment, PowerPolicy
from tools.phase7_longrun_os import replace_json

STAGE_ID = 'integration-2-20261231-01:c2-followup'
CONFIG = common.ROOT / 'configs/integration_2/20270101-c2-followup.json'
ORDERING = 'adap-tt-rootpv-d3-ekh-m1'


def _candidate(
    label: str, model: Any, pieces: list[common.CandidateEvaluator]
) -> common.CandidateEvaluator:
    """既存の評価器を共通の候補形式へ変換する。"""
    return common.CandidateEvaluator(
        label,
        model.leaf if isinstance(model, integration_2_runtime.SwitchController) else model,
        model.masked
        if isinstance(model, integration_2_runtime.SwitchController)
        else model.from_mask,
        model.stone
        if isinstance(model, integration_2_runtime.SwitchController)
        else model.black_value,
        sum(piece.table_bytes for piece in pieces),
        sum(piece.model_size_bytes for piece in pieces),
        tuple(source for piece in pieces for source in piece.source_models),
        common.canonical_digest({'label': label, 'weights': [1, 1], 'boundary': 49}),
        'L4 と高速 rich の等重み混合',
    )


def _models(bundle: common.ModelBundle) -> dict[str, common.CandidateEvaluator]:
    """完全精度・量子化・終盤限定の混合を既存実装から構築する。"""
    base = bundle.evaluator('eval1b_l4_fast')
    rich = bundle.evaluator('fast_array_rich')
    quant = bundle.evaluator('quant16_rich')

    def mix(label: str, other: common.CandidateEvaluator) -> common.CandidateEvaluator:
        components = [
            EvaluatorComponent(base.leaf, base.masked, base.stone),
            EvaluatorComponent(other.leaf, other.masked, other.stone),
        ]
        return _candidate(label, HybridEvaluator(components, weights=(1.0, 1.0)), [base, other])

    full = mix('fast_rich_equal', rich)
    quantized = mix('quant16_equal', quant)
    late = integration_2_runtime.SwitchController([base, full], [48], 'leaf')
    return {
        'baseline': base,
        'fast_rich_equal': full,
        'quant16_equal': quantized,
        'late_rich_equal': _candidate('late_rich_equal', late, [base, rich]),
    }


def _run(root: Path) -> None:
    """固定資産を照合し、固定深度から通過候補の時間探索まで記録する。"""
    config = json.loads(CONFIG.read_bytes())
    assets = common.verify_fixed_assets()
    finalist = integration_2._finalist()
    tt = integration_2._tt_from_spec(finalist['tt'])
    positions, excluded = common.load_validation(2211)
    models = _models(common.ModelBundle(verify_assets=False))
    base, rich, quant = (
        models['baseline'],
        common.ModelBundle(verify_assets=False).evaluator('fast_array_rich'),
        common.ModelBundle(verify_assets=False).evaluator('quant16_rich'),
    )
    for item in positions[:200]:
        board = item.example.board
        mask = board.legal_mask('B')
        for label, other in (('fast_rich_equal', rich), ('quant16_equal', quant)):
            expected = max(-1.0, min(1.0, (base.leaf(board, 'B') + other.leaf(board, 'B')) / 2))
            measured = models[label].leaf(board, 'B')
            if (
                abs(expected - measured) > 1e-12
                or abs(measured - models[label].masked(board, 'B', mask)) > 1e-12
            ):
                raise ValueError('mixed_evaluator_mismatch')
        expected_late = (
            models['fast_rich_equal'] if (board.black | board.white).bit_count() >= 49 else base
        )
        if abs(models['late_rich_equal'].leaf(board, 'B') - expected_late.leaf(board, 'B')) > 1e-12:
            raise ValueError('late_boundary_mismatch')

    def save(name: str, data: object) -> None:
        replace_json(root / (name + '.json'), data)

    sources = common.source_fingerprints(
        extra=[
            'tools/integration_2_c2.py',
            'tools/integration_2.py',
            'tools/integration_2_runtime.py',
        ]
    )
    save(
        'registration_observed',
        {
            'experiment': STAGE_ID,
            'config': config,
            'config_sha256': common.sha256_file(CONFIG),
            'sources': sources,
            'assets': assets,
            'argv': sys.argv,
            'excluded': excluded,
            'environment': common.environment_sample(),
        },
    )
    with Environment(root, PowerPolicy(require_ac=True), stage='c2-followup').hold():
        save(
            'eval_cost',
            common.measure_eval_cost(list(models.values()), positions[:200], repeats=3, rounds=3),
        )
        fixed: dict[str, dict[str, dict[str, Any]]] = {}
        for depth, policy in (('d4', common.d4_policy()), ('d6', common.d6_policy())):
            fixed[depth] = {}
            for start in range(0, 200, 20):
                tasks = [(name, model, tt, ORDERING) for name, model in models.items()]
                result = common.run_paired_search_suites(
                    tasks, positions[start : start + 20], policy=policy, limit_ns=None
                )
                fixed[depth][str(start)] = result['results']
                save(f'{depth}_{start:03}', result)
        totals: dict[str, dict[str, float]] = {}
        for label in models:
            rows = [v[label] for v in fixed['d6'].values()]
            totals[label] = {
                'seconds': sum(float(v['total_elapsed_seconds']) for v in rows),
                'target_timeouts': sum(float(v['timeouts_over_target']) for v in rows),
                'limit_timeouts': sum(float(v['timeouts_over_limit']) for v in rows),
            }
        baseline_seconds = totals['baseline']['seconds']
        selected = ['baseline'] + [
            name
            for name in models
            if name != 'baseline'
            and totals[name]['seconds'] <= 2 * baseline_seconds
            and totals[name]['target_timeouts'] == 0
            and totals[name]['limit_timeouts'] == 0
        ]
        save('selection', {'fixed_d6': totals, 'promoted': selected})
        for mode, policy, limit in (
            ('65', common.time65_policy(), 6_500_000_000),
            ('90', common.time90_policy(), None),
        ):
            for start in range(0, 24, 8):
                tasks = [(name, models[name], tt, ORDERING) for name in selected]
                result = common.run_paired_search_suites(
                    tasks, positions[start : start + 8], policy=policy, limit_ns=limit
                )
                save(f'timed_{mode}_{start:03}', result)
        save(
            'summary',
            {
                'experiment': STAGE_ID,
                'selection': selected,
                'fixed_d6': totals,
                'environment_after': common.environment_sample(),
            },
        )


def main() -> None:
    """既存の自律ランナーで起動し、正常・異常終了を記録する。"""
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('launch', 'run', 'status'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.action == 'launch':
        print(json.dumps(common.launch_detached('tools.integration_2_c2', root, STAGE_ID)))
    elif args.action == 'status':
        print(json.dumps(common.status_payload(root)))
    else:
        common.run_stage_main(root, STAGE_ID, lambda: _run(root))


if __name__ == '__main__':
    main()
