"""凍結候補の計測を、開発序盤1ペアで正式評価契約に照合する。"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import sys
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

if TYPE_CHECKING:
    from collections.abc import Callable

    from harness.contracts import _Probe, _SourceReport
    from tools.manual_b_backend import Raw


def run_child(runtime: Path, role: str) -> None:
    """凍結側のコントローラーとコマンド処理に、同一プロセスの観測を接続する。"""
    sys.path.insert(0, str(runtime))
    engine = runpy.run_path(str(runtime / 'reversi.py'))
    trace_module = engine['search_trace']
    context = json.loads(os.environ['REVERSI_EVAL_TRACE_CONTEXT'])
    config = json.loads(Path(os.environ['REVERSI_EVAL_CONFIG']).read_bytes())
    trace_path = Path(os.environ['REVERSI_EVAL_TRACE'])
    if context['player'] != role or context['purpose'] not in ('game', 'probe'):
        raise ValueError('preflight_role_or_purpose_mismatch')
    if (
        context['host_clock'] != trace_module.clock_descriptor()
        or context['requested_config_sha256']
        != sha256(trace_module._canonical(config).encode()).hexdigest()
    ):
        raise ValueError('preflight_clock_or_config_identity_mismatch')

    legal, apply = engine['legal_moves_for'], engine['apply_move']
    timed = engine['timed_search']
    if role == 'A':
        if config['budget'] != {'kind': 'time', 'limit_ns': timed.MAX_TIME_BUDGET_NS} or config[
            'search'
        ] != {'deterministic': False}:
            raise ValueError('preflight_mt_budget_mismatch')
        # 凍結MTのresearch_depth=time経路と同じ評価器・探索制御を使う。
        controller = timed.TimedSelector(
            legal,
            apply,
            timed.load_policy(research_depth='time'),
            limit_ns=timed.MAX_TIME_BUDGET_NS,
            board_backend='bitboard',
            move_ordering='static',
            tt_capacity=0,
            bitboard_evaluator=trace_module.direct_evaluator(
                'rows', 'bitboard', None, manual='manual-mobility'
            ),
        )
    elif role == 'B':
        if config['budget']['kind'] != 'none' or config['search']:
            raise ValueError('preflight_f_budget_mismatch')
        controller = engine['_submission_controller']()
        if controller is None:
            raise ValueError('preflight_f_submission_profile_missing')
    else:
        raise ValueError('preflight_unknown_role')

    trace = trace_module.SearchTrace(
        config, context, trace_path, engine['_CHILD_ENTRY_NS'], 0, 'iterative', True, legal, apply
    )
    trace._timed = controller
    # 元のMT研究ログと同様に、反復ごとの探索診断も収集する。
    trace._measure_iterations = role == 'A'
    if role == 'A':
        with patch.object(trace_module, 'load', return_value=trace):
            engine['main']()
    elif context['purpose'] == 'probe':
        engine['_run_commands'](trace, None)
    else:
        emit = trace._emit

        def emit_command(event: Raw) -> None:
            """F対局では着手要求も通信時刻のみ残す。"""
            if event['type'] == 'genmove':
                event = {
                    key: event[key]
                    for key in (
                        'command',
                        'command_index',
                        'command_id',
                        'command_received_ns',
                        'process_session_id',
                        'process_generation',
                        'measurement_thread_id',
                        'response_ready_ns',
                    )
                }
                event['type'] = 'command'
            emit(event)

        with patch.object(trace, '_emit', emit_command):
            engine['_run_commands'](trace, None)


def preflight(name: str) -> Raw:
    """開発序盤2局の収集後、通常の検証器で保存原証拠を読み直す。"""
    from harness import analysis, contracts, evaluate
    from tools import experiment_environment as environment
    from tools.manual_b_backend import legacy, read, sha
    from tools.phase7_longrun_os import replace_json
    from tools.submission_candidate_b import (
        LIMITS,
        POWER,
        RAW_EVIDENCE,
        Campaign,
        _config_pair,
        _report_eligible,
    )
    from tools.submission_candidate_b_setup import A2_CONFIG, ASSETS

    campaign = Campaign(smoke=True)
    # 通常Smokeの登録と出力を再利用せず、開始前に凍結バイトの照合だけを共用する。
    output = ASSETS / 'sb' / 'candidate-b-preflight' / name
    output.mkdir(parents=True, exist_ok=False)
    campaign.frozen = output / 'frozen'
    inputs = campaign.inputs()
    f_assets = list(campaign._frozen_members().values())
    mt_assets = [campaign.runtime / name for name in read(A2_CONFIG)['depth']['runtime_files']]
    adapter = Path(__file__).resolve()
    entrypoints = [output / 'MT.py', output / 'F.py']
    for role, runtime, entry in zip(
        ('A', 'B'), (campaign.runtime, campaign.frozen), entrypoints, strict=True
    ):
        entry.write_text(
            'from pathlib import Path\n'
            'import runpy\n'
            f"runpy.run_path({str(adapter)!r})['run_child'](Path({str(runtime)!r}), {role!r})\n",
            encoding='utf-8',
        )
    config_a, config_b = _config_pair(sha(entrypoints[1]))
    audit = read(ASSETS / str(campaign.config['audit_path']))
    replace_json(
        output / 'inputs.json',
        {
            'purpose': 'development_preflight',
            'inputs': inputs,
            'preflight_adapter_sha256': sha(adapter),
            'entrypoint_sha256': [sha(path) for path in entrypoints],
            'budget_configs': [config_a, config_b],
            'argv': sys.orig_argv,
        },
    )
    process_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith('REVERSI_') and key != 'PYTHONPATH'
    }
    process_env.update(PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
    old = legacy(ASSETS)
    original_probe = evaluate._verify_determinism

    def require_probe[**P](probe_function: Callable[P, _Probe]) -> Callable[P, _Probe]:
        """probeが取得不能なら診断を保存して開局前に止める。"""

        def check(*args: P.args, **kwargs: P.kwargs) -> _Probe:
            """取得したprobeの結果を独立ファイルへ保存する。"""
            probe = probe_function(*args, **kwargs)
            label = args[1]
            replace_json(output / f'probe-{label}.json', probe)
            if probe['status'] != 'verified':
                raise ValueError(f'preflight_probe_failed:{label}:{probe.get("reason")}')
            return probe

        return check

    guard = environment.Environment(output, POWER, stage='candidate-b-preflight')
    with (
        guard.hold(),
        environment.observe_pair(output, POWER, workers=1),
        patch.dict(os.environ, process_env, clear=True),
        patch.object(old.depth, '_peak_bytes', old.native_peak_bytes),
        old.depth.observe_rss() as rss,
        patch.object(evaluate, '_verify_determinism', require_probe(original_probe)),
    ):
        report = evaluate.evaluate(
            entrypoints[0],
            entrypoints[1],
            games=2,
            seed=int(campaign.config['match_seed']),
            startup_timeout=LIMITS['startup'],
            command_timeout=LIMITS['routine'],
            genmove_timeout=LIMITS['genmove'],
            assets_a=[*mt_assets, adapter],
            assets_b=[*f_assets, adapter],
            openings_file=campaign.population_path,
            selection_seed=int(audit['smoke_selection_seed']),
            config_a=config_a,
            config_b=config_b,
            budget_policy='baseline-asymmetric',
            evaluation_profile='confirmatory-time',
            require_budget_verification=True,
            evidence_dir=RAW_EVIDENCE,
            bootstrap_seed=int(campaign.config['bootstrap_seed']),
        )
        replace_json(output / 'report.json', report)
        replace_json(output / 'rss.json', rss)
    saved = cast('_SourceReport', read(output / 'report.json'))
    inspection = contracts.inspect_evaluation(saved)
    eligible, reason = analysis.statistical_eligibility(saved)
    pair_eligible, pair_reason = _report_eligible(
        cast('Raw', saved), read(output / 'environment.json')
    )
    summary = {
        'purpose': 'development_preflight',
        'report_sha256': sha(output / 'report.json'),
        'source_schema': inspection['decoded']['source_schema'],
        'status': inspection['status'],
        'formal_evidence_eligible': eligible,
        'reason': reason,
        'pair_eligible': pair_eligible,
        'pair_reason': pair_reason,
        'axes': {
            key: inspection[key]['status']
            for key in (
                'population',
                'selection',
                'coverage',
                'gameplay',
                'budget',
                'timing',
                'metrics',
                'source_consistency',
            )
        },
        'reasons': inspection['reasons'],
        'games': [
            {
                'leg': g['leg'],
                'game_status': g['game_status'],
                'protocol_status': g['protocol_status'],
            }
            for g in report['games']
        ],
        'output': str(output),
    }
    replace_json(output / 'verification.json', summary)
    return summary


def main() -> int:
    """出力先を毎回指定し、既存の開発・本番原証拠を上書きさせない。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('name')
    args = parser.parse_args()
    if not args.name.isascii() or not args.name.isalnum():
        parser.error('name must consist of ASCII letters and digits')
    summary = preflight(args.name)
    print(json.dumps({key: value for key, value in summary.items() if key != 'reasons'}, indent=2))
    return 0 if summary['pair_eligible'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
