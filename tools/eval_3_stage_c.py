"""Eval-3 Stage C: TT 無効と TT-3 s4 を L4・重い評価器・ハイブリッドで比較する。

候補は `research_data/eval-3-stage-c/candidates.json` に固定し、Stage B の
結果と選定理由を記録した後に実行する。結果は `research_data/eval-3-stage-c/`。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from tools import eval_3_common as common
from tools.phase7_longrun_os import replace_json

_STAGE_ID = 'eval-3-stage-c-20261227-01'
_SUITES: tuple[str, ...] = (
    'fixed_d4',
    'fixed_d6',
    'timed_6_5s',
    'timed_9_0s',
)


def _load_candidates_config(root: Path) -> dict[str, Any]:
    """候補固定ファイルを読み、必須項目を検証する。"""
    path = root / 'candidates.json'
    if not path.is_file():
        raise FileNotFoundError(f'Stage C candidates.json が必要です: {path}')
    raw = cast(dict[str, Any], json.loads(path.read_bytes()))
    candidates = raw.get('candidates')
    if (
        not isinstance(candidates, list)
        or not candidates
        or any(not isinstance(item, str) for item in candidates)
        or len(set(candidates)) != len(candidates)
    ):
        raise ValueError('invalid_stage_c_candidates')
    tts = raw.get('tt_modes', ['off', 'tt_s4'])
    if (
        not isinstance(tts, list)
        or any(item not in ('off', 'tt_s4') for item in tts)
        or 'off' not in tts
        or 'tt_s4' not in tts
    ):
        raise ValueError('invalid_stage_c_tt_modes')
    return raw


def _task_result(
    evaluator: common.CandidateEvaluator,
    val_200: Sequence[Any],
    val_24: Sequence[Any],
    suite_name: str,
    tt: common.TTParameters,
) -> dict[str, Any]:
    """1候補・1TT・1スイートの探索結果を返す。"""
    if suite_name == 'fixed_d4':
        return common.run_search_suite(
            evaluator,
            val_200,
            policy=common.d4_policy(),
            limit_ns=None,
            tt=tt,
        )
    if suite_name == 'fixed_d6':
        return common.run_search_suite(
            evaluator,
            val_200,
            policy=common.d6_policy(),
            limit_ns=None,
            tt=tt,
        )
    if suite_name == 'timed_6_5s':
        return common.run_search_suite(
            evaluator,
            val_24,
            policy=common.time65_policy(),
            limit_ns=6_500_000_000,
            tt=tt,
        )
    if suite_name == 'timed_9_0s':
        return common.run_search_suite(
            evaluator,
            val_24,
            policy=common.time90_policy(),
            limit_ns=None,
            tt=tt,
        )
    raise ValueError(f'unknown_stage_c_suite: {suite_name}')


def _compare_tt(off_result: dict[str, Any], tt_result: dict[str, Any]) -> dict[str, Any]:
    """同一候補・同一スイートの TT 無効 vs TT s4 の差を要約する。"""

    def maybe_number(value: object) -> float | None:
        return float(value) if isinstance(value, (int, float)) else None

    off_reg = maybe_number(off_result.get('regret'))
    tt_reg = maybe_number(tt_result.get('regret'))
    off_depth = maybe_number(off_result.get('mean_depth'))
    tt_depth = maybe_number(tt_result.get('mean_depth'))
    off_nps = maybe_number(off_result.get('nps'))
    tt_nps = maybe_number(tt_result.get('nps'))
    off_selection = cast(list[Any], off_result.get('selection', []))
    tt_selection = cast(list[Any], tt_result.get('selection', []))
    move_matches = sum(
        1
        for left, right in zip(off_selection, tt_selection, strict=False)
        if left and right and left[0] == right[0]
    )
    return {
        'delta_regret': (tt_reg - off_reg if tt_reg is not None and off_reg is not None else None),
        'delta_mean_depth': (
            tt_depth - off_depth if tt_depth is not None and off_depth is not None else None
        ),
        'delta_nps': tt_nps - off_nps if tt_nps is not None and off_nps is not None else None,
        'selection_matches': move_matches,
        'positions': len(off_selection),
        'selection_match_rate': (move_matches / len(off_selection) if off_selection else None),
        'safety': {
            'off_timeouts_over_target': off_result.get('timeouts_over_target'),
            'tt_timeouts_over_target': tt_result.get('timeouts_over_target'),
            'off_timeouts_over_limit': off_result.get('timeouts_over_limit'),
            'tt_timeouts_over_limit': tt_result.get('timeouts_over_limit'),
            'tt_peak_working_set_bytes': tt_result.get('peak_working_set_bytes'),
        },
    }


def _run(root: Path) -> None:
    """Stage C の全タスクを再開可能に実行する。"""
    root.mkdir(parents=True, exist_ok=True)
    ck_dir = root / 'checkpoints'
    ck_dir.mkdir(parents=True, exist_ok=True)
    assets = common.verify_fixed_assets()
    sources = common.source_fingerprints(extra=('tools/eval_3_stage_c.py',))
    pinned = common.pin_single_cpu()
    start = common.environment_sample()
    config = _load_candidates_config(root)
    config_sha = common.sha256_file(root / 'candidates.json')
    common.emit(
        root,
        _STAGE_ID,
        stage='started',
        assets=assets,
        sources=sources,
        candidates_config_sha256=config_sha,
        pinned_cpu_mask=pinned,
        environment=start,
    )
    failures: list[dict[str, str]] = []
    try:
        bundle = common.ModelBundle()
        validation, excluded = common.load_validation(2211)
        val_200 = validation[:200]
        val_24 = validation[:24]
        candidates = [str(item) for item in config['candidates']]
        tt_modes = [str(item) for item in config.get('tt_modes', ['off', 'tt_s4'])]
        # 候補の読み込みをタスク前に検証する（hybrid* は selection.json が必要）。
        evaluators = {candidate_id: bundle.evaluator(candidate_id) for candidate_id in candidates}
        total = len(candidates) * len(_SUITES) * len(tt_modes)
        completed = 0
        for candidate_id in candidates:
            evaluator = evaluators[candidate_id]
            for suite_name in _SUITES:
                for tt_mode in tt_modes:
                    path = ck_dir / f'{candidate_id}__{suite_name}__{tt_mode}.json'
                    if path.is_file():
                        completed += 1
                        continue
                    common.check_resources(root)
                    common.emit(
                        root,
                        _STAGE_ID,
                        stage='task_started',
                        candidate=candidate_id,
                        suite=suite_name,
                        tt_mode=tt_mode,
                        completed_tasks=completed,
                        total_tasks=total,
                        environment=common.environment_sample(),
                    )
                    try:
                        tt = common.tt_parameters(tt_mode)
                        result = _task_result(evaluator, val_200, val_24, suite_name, tt)
                    except Exception as failure:
                        failures.append(
                            {
                                'candidate': candidate_id,
                                'suite': suite_name,
                                'tt_mode': tt_mode,
                                'error': f'{type(failure).__name__}: {failure}',
                            }
                        )
                        raise
                    replace_json(
                        path,
                        {
                            'stage_id': _STAGE_ID,
                            'candidate_id': candidate_id,
                            'suite': suite_name,
                            'tt_mode': tt_mode,
                            'result': result,
                        },
                    )
                    completed += 1
                    common.emit(
                        root,
                        _STAGE_ID,
                        stage='checkpoint_saved',
                        candidate=candidate_id,
                        suite=suite_name,
                        tt_mode=tt_mode,
                        completed_tasks=completed,
                        total_tasks=total,
                    )

        # 集計と TT 差分。
        results: dict[str, Any] = {}
        for candidate_id in candidates:
            for suite_name in _SUITES:
                suite_results: dict[str, Any] = {}
                for tt_mode in tt_modes:
                    raw = json.loads(
                        (ck_dir / f'{candidate_id}__{suite_name}__{tt_mode}.json').read_bytes()
                    )['result']
                    suite_results[tt_mode] = raw
                entry: dict[str, Any] = {
                    'results': suite_results,
                }
                if 'off' in suite_results and 'tt_s4' in suite_results:
                    entry['comparison'] = _compare_tt(suite_results['off'], suite_results['tt_s4'])
                results.setdefault(candidate_id, {})[suite_name] = entry

        summary = {
            'stage_id': _STAGE_ID,
            'experiment': common.EXPERIMENT_ID,
            'assets': assets,
            'sources': sources,
            'argv': list(sys.argv),
            'pinned_cpu_mask': pinned,
            'candidates_config': config,
            'candidates_config_sha256': config_sha,
            'start_environment': start,
            'end_environment': common.environment_sample(),
            'validation_excluded': excluded,
            'results': results,
            'counts': {
                'completed_tasks': completed,
                'total_tasks': total,
                'failures': len(failures),
                'failure_details': failures,
            },
        }
        replace_json(root / 'stage_c.json', summary)
        common.write_inventory(root)
        common.emit(root, _STAGE_ID, stage='complete', counts=summary['counts'])
    except BaseException as failure:
        common.emit(
            root,
            _STAGE_ID,
            stage='failed',
            error=f'{type(failure).__name__}: {failure}',
        )
        raise


def _analyze(root: Path) -> dict[str, Any]:
    """Stage C の TT 差分を候補・スイート別に返す。"""
    data = json.loads((root / 'stage_c.json').read_bytes())
    compact: dict[str, Any] = {}
    for candidate_id, suites in data['results'].items():
        compact[candidate_id] = {}
        for suite_name, entry in suites.items():
            results = entry['results']
            compact[candidate_id][suite_name] = {
                tt_mode: {
                    key: result.get(key)
                    for key in (
                        'positions',
                        'regret',
                        'top1_accuracy',
                        'mean_depth',
                        'nps',
                        'mean_elapsed_ms',
                        'max_elapsed_ms',
                        'timeouts_over_target',
                        'timeouts_over_limit',
                        'tt_stats',
                    )
                }
                for tt_mode, result in results.items()
            }
            if 'comparison' in entry:
                compact[candidate_id][suite_name]['comparison'] = entry['comparison']
    return {
        'stage_id': _STAGE_ID,
        'candidates': list(data['results']),
        'results': compact,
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
        info = common.launch_detached('tools.eval_3_stage_c', root, _STAGE_ID)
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
