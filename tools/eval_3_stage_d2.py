"""Eval-3 Stage D2: 追補事前登録の拡張検証（時間探索144局面・対局20ペア）。

追補 `eval-3-20261227-02` に従い、Stage D の最有力 challenger と不変基準
`eval1b_l4` を対象に、時間探索を各条件144局面へ拡張し、直接開発対局を
各時間条件20ペア（40局）へ拡張する。Stage D の4ペア証拠は、固定した条件と
inventory 照合に合格した場合だけ再利用し、元の4ペア集計と拡張20ペア集計は
別々に保存する。正式独立評価・凍結・採用・提出は行わない。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from time import process_time
from typing import Any, cast

from harness import statistics
from tools import development_pairs
from tools import eval_3_common as common
from tools import eval_3_stage_d as stage_d
from tools.experiment_environment import PowerPolicy
from tools.phase7_longrun_os import replace_json

_STAGE_ID = 'eval-3-stage-d2-20261227-02'
_STAGE_D_ID = 'eval-3-stage-d-20261227-01'
_STAGE_D_ROOT = (common.ROOT / 'research_data/eval-3-stage-d').resolve()
_OPENING_SEED = 20261224
_EXTENDED_POSITIONS = 144
_EXTENDED_PAIR_COUNT = 20
_TIME_CONDITIONS = stage_d._TIME_CONDITIONS
_POWER_POLICY = PowerPolicy(battery_stop_percent=20, require_ac=True)
_EXCLUDED_INVENTORY_NAMES = frozenset(
    {
        'inventory.json',
        'state.json',
        'events.jsonl',
        'pending.json',
        'worker-exit.json',
    }
)


def _emit(root: Path, **state: object) -> None:
    """監視状態と履歴を原子的に保存する。"""
    row: dict[str, object] = {
        'experiment': _STAGE_ID,
        'pid': os.getpid(),
        'worker_cpu_seconds': process_time(),
        'utc': datetime.now(timezone.utc).isoformat(),
        **state,
    }
    replace_json(root / 'state.json', row)
    with (root / 'events.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')


def _inventory_excluded(path: Path, root: Path) -> bool:
    """共通 inventory と同じ実行制御・監視ファイルを除外する。"""
    if path.name in _EXCLUDED_INVENTORY_NAMES or path.suffix in ('.lock', '.log'):
        return True
    relative = path.relative_to(root).as_posix()
    return relative.startswith('__pycache__/')


def _verify_root_inventory(root: Path) -> bool:
    """保存済み inventory.json が現在の全証拠ファイルと一致するか返す。"""
    inventory_path = root / 'inventory.json'
    if not inventory_path.is_file():
        return False
    try:
        record = cast(dict[str, Any], json.loads(inventory_path.read_bytes()))
    except (OSError, ValueError):
        return False
    files = record.get('files')
    if not isinstance(files, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in files.items()
    ):
        return False
    actual: dict[str, str] = {}
    for path in sorted(root.rglob('*')):
        if not path.is_file() or _inventory_excluded(path, root):
            continue
        actual[path.relative_to(root).as_posix()] = common.sha256_file(path)
    return (
        actual == files
        and record.get('file_count') == len(actual)
        and record.get('combined_sha256') == common.canonical_digest(actual)
    )


def _load_stage_d_context() -> tuple[dict[str, Any], dict[str, Any], str, str]:
    """Stage D の完了証拠・計画・inventory を検証して読み込む。"""
    root = _STAGE_D_ROOT
    if not _verify_root_inventory(root):
        raise ValueError('stage_d_inventory_verification_failed')
    worker_exit_path = root / 'worker-exit.json'
    if not worker_exit_path.is_file():
        raise ValueError('stage_d_worker_exit_missing')
    worker_exit = cast(dict[str, Any], json.loads(worker_exit_path.read_bytes()))
    if worker_exit.get('status') != 'complete' or worker_exit.get('error') is not None:
        raise ValueError('stage_d_worker_not_complete')
    data = cast(dict[str, Any], json.loads((root / 'stage_d.json').read_bytes()))
    if data.get('stage_id') != _STAGE_D_ID:
        raise ValueError('stage_d_stage_id_mismatch')
    counts = cast(dict[str, Any], data.get('counts', {}))
    if int(counts.get('failures', 0)) != 0:
        raise ValueError('stage_d_has_failures')
    finalists_path = root / 'finalists.json'
    if not finalists_path.is_file():
        raise ValueError('stage_d_finalists_missing')
    finalists_sha = common.sha256_file(finalists_path)
    if finalists_sha != data.get('plan_sha256'):
        raise ValueError('stage_d_finalists_sha256_mismatch')
    plan = cast(dict[str, Any], data.get('plan', {}))
    if plan.get('baseline', {}).get('candidate_id') != 'eval1b_l4':
        raise ValueError('stage_d_baseline_invalid')
    return data, plan, finalists_sha, str(data.get('openings_selection_hash', ''))


def _select_top_challenger(
    data: dict[str, Any], plan: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    """Stage D の結果から追補で固定した規則で最有力 challenger を選ぶ。"""
    challengers = cast(list[dict[str, Any]], plan.get('challengers', []))
    if not challengers:
        raise ValueError('stage_d_challengers_missing')
    by_id = {str(item['candidate_id']): item for item in challengers}
    preparation = cast(dict[str, Any], data.get('candidate_e_preparation', {}))
    verdicts = cast(list[dict[str, Any]], preparation.get('verdicts', []))
    passing_ids = [
        str(item['candidate_id'])
        for item in verdicts
        if bool(item.get('passes')) and str(item.get('candidate_id')) in by_id
    ]
    if passing_ids and str(preparation.get('preparation_candidate')) not in by_id:
        raise ValueError('stage_d_preparation_candidate_invalid')

    def rank(cid: str) -> tuple[float, float, str]:
        rates: list[float] = []
        regrets: list[float] = []
        matches = cast(dict[str, Any], data.get('matches', {}))
        searches = cast(dict[str, Any], data.get('search', {}))
        for _time_name, time_cfg in _TIME_CONDITIONS.items():
            tag = str(time_cfg['tag'])
            direct = cast(dict[str, Any], matches.get(f'{cid}__{tag}', {}))
            rate = direct.get('point_rate')
            rates.append(float(rate) if isinstance(rate, (int, float)) else -1_000_000.0)
            suite = stage_d._timed_suite_name(tag)
            search_entry = cast(
                dict[str, Any], cast(dict[str, Any], searches.get(cid, {})).get(suite, {})
            )
            regret = search_entry.get('regret')
            regrets.append(float(regret) if isinstance(regret, (int, float)) else 1_000_000.0)
        return (
            -sum(rates) / len(rates),
            sum(regrets) / len(regrets),
            cid,
        )

    if passing_ids:
        selected = sorted(passing_ids, key=rank)[0]
        return dict(by_id[selected]), 'stage_d_passing_challenger_best_direct_rate'
    selected = sorted(by_id, key=rank)[0]
    return dict(by_id[selected]), 'stage_d_best_failed_challenger_exploratory'


def _check_resources(root: Path) -> dict[str, Any]:
    """Stage D と共通の AC 電源・メモリ・ディスク確認を返す。"""
    return stage_d._check_resources(root)


def _verify_attempt(attempt: Path) -> dict[str, Any] | None:
    """完了マーカー付き attempt を inventory 照合し、pair.json を返す。"""
    marker = attempt / 'complete.json'
    pair_path = attempt / 'pair.json'
    if not marker.is_file() or not pair_path.is_file():
        return None
    try:
        if json.loads(marker.read_bytes()) != development_pairs._inventory(attempt):
            return None
        return cast(dict[str, Any], json.loads(pair_path.read_bytes()))
    except (OSError, ValueError):
        return None


def _gather_valid_records(
    cond_dir: Path,
    expected_keys: Sequence[str],
    entries: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """条件ディレクトリから完了ペアを読み、不変条件を検証して返す。"""
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    for key in expected_keys:
        pair_idx = int(key[:2])
        key_errors: list[str] = []
        pair_dir = cond_dir / key
        if not pair_dir.is_dir():
            errors.append(f'{key}:missing_pair_dir')
            continue
        attempts: list[dict[str, Any]] = []
        for marker in sorted(pair_dir.glob('*/complete.json')):
            data = _verify_attempt(marker.parent)
            if data is not None:
                attempts.append(data)
        if len(attempts) != 1:
            key_errors.append(f'valid_attempts={len(attempts)}')
            errors.append(f'{key}:{",".join(key_errors)}')
            continue
        record = attempts[0]
        if (
            record.get('pair_index') != pair_idx
            or record.get('pair_id') != key
            or record.get('condition') != cond_dir.name
            or record.get('case_id') != entries[pair_idx]['case_id']
        ):
            key_errors.append('pair_metadata_mismatch')
        games = cast(list[dict[str, Any]], record.get('games', []))
        if len(games) != 2:
            key_errors.append('games_not_2')
        else:
            for leg, game in enumerate(games):
                base_seed = _OPENING_SEED * 100 + pair_idx * 4 + leg * 2
                expected_seeds = {'A': base_seed, 'B': base_seed + 1}
                if (
                    game.get('index') != leg
                    or game.get('leg') != leg
                    or game.get('pair_id') != key
                    or game.get('case_id') != entries[pair_idx]['case_id']
                    or game.get('seeds') != expected_seeds
                    or game.get('game_status') != 'complete'
                    or game.get('protocol_status') != 'verified'
                ):
                    key_errors.append(f'game_{leg}_metadata_mismatch')
        if key_errors:
            errors.append(f'{key}:{",".join(key_errors)}')
        else:
            records.append(record)
    return records, errors


def _stage_d_condition_reuse(
    stage_d_root: Path,
    data: dict[str, Any],
    entries: Sequence[dict[str, Any]],
    selection_hash: str,
    cid: str,
    tt_mode: str,
    time_name: str,
    time_cfg: dict[str, Any],
) -> tuple[bool, str, list[dict[str, Any]]]:
    """Stage D の4ペア証拠が D2 拡張集計へ再利用可能か検証する。"""
    tag = str(time_cfg['tag'])
    cond_name = f'{cid}__{tag}'
    cond_dir = stage_d_root / 'matches' / cond_name
    if not cond_dir.is_dir():
        return False, 'stage_d_condition_dir_missing', []
    expected_keys = [f'{idx:02d}-p{idx:02d}' for idx in range(4)]
    expected_inputs: dict[str, object] = {
        'stage_id': _STAGE_D_ID,
        'condition': cond_name,
        'selection_hash': selection_hash,
        'openings_sha256': common.OPENINGS_SHA256,
        'candidate_a': cid,
        'time_a': time_name,
        'tt_a': tt_mode,
        'candidate_b': 'eval1b_l4',
        'time_b': time_name,
        'tt_b': 'off',
    }
    expected_schedule = development_pairs.schedule_record(
        1, expected_keys, expected_inputs, _POWER_POLICY
    )
    schedule_path = cond_dir / 'schedule.json'
    if not schedule_path.is_file():
        return False, 'stage_d_schedule_missing', []
    try:
        actual_schedule = json.loads(schedule_path.read_bytes())
    except (OSError, ValueError):
        return False, 'stage_d_schedule_unreadable', []
    if actual_schedule != expected_schedule:
        return False, 'stage_d_schedule_mismatch', []
    if data.get('openings_selection_hash') != selection_hash:
        return False, 'stage_d_openings_selection_hash_mismatch', []
    records, errors = _gather_valid_records(cond_dir, expected_keys, entries)
    if errors or len(records) != 4:
        return False, f'stage_d_pair_validation_failed:{";".join(errors[:4])}', []
    return True, 'verified_stage_d_4_pairs', records


def _collect_pair(attempt: Path, task: dict[str, Any]) -> dict[str, Any]:
    """D2 の1開局ペア（先後交換2局）を実行して保存する。"""
    script_a = Path(str(task['script_a']))
    script_b = Path(str(task['script_b']))
    case = cast(dict[str, Any], task['case'])
    pair_idx = int(task['pair_index'])
    pair_id = str(task['pair_id'])
    cond_name = str(task['condition'])
    root = Path(str(task['root']))
    stage_id = str(task['stage_id'])
    games: list[dict[str, Any]] = []
    step_logs_a: list[dict[str, Any]] = []
    step_logs_b: list[dict[str, Any]] = []
    for leg in (0, 1):
        base_seed = _OPENING_SEED * 100 + pair_idx * 4 + leg * 2
        seeds = {'A': base_seed, 'B': base_seed + 1}
        step_paths = {
            'A': attempt / f'step_leg{leg}_A.jsonl',
            'B': attempt / f'step_leg{leg}_B.jsonl',
        }
        peak_paths = {
            'A': attempt / f'peak_leg{leg}_A.json',
            'B': attempt / f'peak_leg{leg}_B.json',
        }
        game = stage_d._play_one_game(
            script_a,
            script_b,
            leg=leg,
            case=case,
            pair_id=pair_id,
            seeds=seeds,
            step_paths=step_paths,
            peak_paths=peak_paths,
        )
        if game.get('game_status') != 'complete':
            raise RuntimeError(f'stage_d2_game_incomplete: {game.get("error")}')
        games.append(game)
        step_logs_a.append(stage_d._summarize_step_log(step_paths['A']))
        step_logs_b.append(stage_d._summarize_step_log(step_paths['B']))
    payload = {
        'stage_id': stage_id,
        'condition': cond_name,
        'pair_index': pair_idx,
        'pair_id': pair_id,
        'case_id': case['case_id'],
        'games': games,
        'step_logs_a': step_logs_a,
        'step_logs_b': step_logs_b,
    }
    replace_json(attempt / 'pair.json', payload)
    _emit(
        root,
        stage='running',
        condition=cond_name,
        pair_index=pair_idx,
        pair_id=pair_id,
        completed_pairs=pair_idx + 1,
        total_pairs=_EXTENDED_PAIR_COUNT,
        **_check_resources(root),
    )
    return payload


def _verify_pair(attempt: Path, task: dict[str, Any]) -> dict[str, Any]:
    """保存済み D2 ペアの証拠を検証して返す。"""
    data = cast(dict[str, Any], json.loads((attempt / 'pair.json').read_bytes()))
    games = cast(list[dict[str, Any]], data.get('games', []))
    pair_idx = int(task['pair_index'])
    if (
        data.get('pair_index') != pair_idx
        or data.get('pair_id') != task['pair_id']
        or data.get('condition') != task['condition']
        or data.get('case_id') != task['case']['case_id']
        or len(games) != 2
    ):
        raise ValueError(f'pair_verification_failed: {task["pair_id"]}')
    for leg, game in enumerate(games):
        base_seed = _OPENING_SEED * 100 + pair_idx * 4 + leg * 2
        expected_seeds = {'A': base_seed, 'B': base_seed + 1}
        if (
            game.get('index') != leg
            or game.get('leg') != leg
            or game.get('pair_id') != task['pair_id']
            or game.get('case_id') != task['case']['case_id']
            or game.get('seeds') != expected_seeds
            or game.get('game_status') != 'complete'
            or game.get('protocol_status') != 'verified'
        ):
            raise ValueError(f'pair_verification_failed: {task["pair_id"]}')
    return data


def _analyze_records(
    pair_records: Sequence[dict[str, Any]],
    target_seconds: float,
    external_seconds: float,
) -> dict[str, Any]:
    """D2 の完了ペア群から勝敗・安全・時間・内部探索を集計する。"""
    if not pair_records:
        return {'completed_pairs': 0}
    games: list[dict[str, Any]] = []
    wins = losses = draws = 0
    black_wins = black_losses = black_draws = 0
    white_wins = white_losses = white_draws = 0
    pair_points: list[float] = []
    pair_margins: list[float] = []
    all_margins: list[float] = []
    illegal_moves = abnormal_exits = nonzero_exits = 0
    timeouts_target_a = timeouts_ext_a = 0
    timeouts_target_b = timeouts_ext_b = 0
    gen_secs_a: list[float] = []
    gen_secs_b: list[float] = []
    peaks_a: list[int] = []
    peaks_b: list[int] = []
    step_logs_a: list[dict[str, Any]] = []
    step_logs_b: list[dict[str, Any]] = []

    for rec in pair_records:
        p_pts: list[float] = []
        p_mgn: list[float] = []
        for g in cast(list[dict[str, Any]], rec['games']):
            games.append(g)
            if g.get('game_status') != 'complete' or g.get('protocol_status') != 'verified':
                abnormal_exits += 1
            if g.get('error') and 'illegal' in str(g['error']):
                illegal_moves += 1
            for label in ('A', 'B'):
                evidence = cast(dict[str, Any], g['players'][label])
                exit_code = evidence.get('exit_code')
                if exit_code is not None and exit_code != 0:
                    nonzero_exits += 1
                peak = evidence.get('peak_working_set_bytes')
                if isinstance(peak, int):
                    (peaks_a if label == 'A' else peaks_b).append(peak)
            winner = g.get('winner')
            score_a = g.get('score_a')
            if isinstance(score_a, (int, float)):
                p_mgn.append(float(score_a))
                all_margins.append(float(score_a))
            colors = cast(dict[str, str], g['colors'])
            a_color = 'B' if colors['B'] == 'A' else 'W'
            if winner == 'A':
                wins += 1
                p_pts.append(1.0)
                if a_color == 'B':
                    black_wins += 1
                else:
                    white_wins += 1
            elif winner == 'B':
                losses += 1
                p_pts.append(0.0)
                if a_color == 'B':
                    black_losses += 1
                else:
                    white_losses += 1
            elif winner == 'draw':
                draws += 1
                p_pts.append(0.5)
                if a_color == 'B':
                    black_draws += 1
                else:
                    white_draws += 1
            for label, secs_list, is_a in (
                ('A', gen_secs_a, True),
                ('B', gen_secs_b, False),
            ):
                evidence = cast(dict[str, Any], g['players'][label])
                for cmd in cast(list[dict[str, Any]], evidence['commands']):
                    if cmd.get('phase') == 'normal_move':
                        sec = float(cmd['seconds'])
                        secs_list.append(sec)
                        if is_a:
                            if sec > target_seconds:
                                timeouts_target_a += 1
                            if sec > external_seconds:
                                timeouts_ext_a += 1
                        else:
                            if sec > target_seconds:
                                timeouts_target_b += 1
                            if sec > external_seconds:
                                timeouts_ext_b += 1
        if len(p_pts) == 2:
            pair_points.append(sum(p_pts) / 2.0)
        if len(p_mgn) == 2:
            pair_margins.append(sum(p_mgn) / 2.0)
        step_logs_a.extend(cast(list[dict[str, Any]], rec.get('step_logs_a', [])))
        step_logs_b.extend(cast(list[dict[str, Any]], rec.get('step_logs_b', [])))

    point_ci = (
        statistics.confidence_interval(
            pair_points, population_size=1000, confidence=0.95, value_range=(0.0, 1.0)
        )
        if pair_points
        else None
    )
    margin_ci = (
        statistics.confidence_interval(
            pair_margins, population_size=1000, confidence=0.95, value_range=(-64.0, 64.0)
        )
        if pair_margins
        else None
    )
    return {
        'completed_pairs': len(pair_records),
        'games': len(games),
        'pair_indices': sorted(int(rec['pair_index']) for rec in pair_records),
        'wins': wins,
        'losses': losses,
        'draws': draws,
        'pair_points': pair_points,
        'point_rate': sum(pair_points) / len(pair_points) if pair_points else None,
        'point_rate_ci95': ([point_ci['lower'], point_ci['upper']] if point_ci else None),
        'pair_margins': pair_margins,
        'mean_margin_stones': sum(all_margins) / len(all_margins) if all_margins else None,
        'margin_ci95': [margin_ci['lower'], margin_ci['upper']] if margin_ci else None,
        'black': {'wins': black_wins, 'losses': black_losses, 'draws': black_draws},
        'white': {'wins': white_wins, 'losses': white_losses, 'draws': white_draws},
        'safety': {
            'illegal_moves': illegal_moves,
            'abnormal_exits': abnormal_exits,
            'nonzero_exits': nonzero_exits,
            'timeouts_over_target_a': timeouts_target_a,
            'timeouts_over_external_a': timeouts_ext_a,
            'timeouts_over_target_b': timeouts_target_b,
            'timeouts_over_external_b': timeouts_ext_b,
        },
        'timing_a': {
            'moves': len(gen_secs_a),
            'mean_genmove_s': sum(gen_secs_a) / len(gen_secs_a) if gen_secs_a else None,
            'max_genmove_s': max(gen_secs_a) if gen_secs_a else None,
            'peak_working_set_bytes': max(peaks_a) if peaks_a else None,
        },
        'timing_b': {
            'moves': len(gen_secs_b),
            'mean_genmove_s': sum(gen_secs_b) / len(gen_secs_b) if gen_secs_b else None,
            'max_genmove_s': max(gen_secs_b) if gen_secs_b else None,
            'peak_working_set_bytes': max(peaks_b) if peaks_b else None,
        },
        'internal_a': stage_d._aggregate_step_logs(step_logs_a),
        'internal_b': stage_d._aggregate_step_logs(step_logs_b),
    }


def _run_search_task(
    time_name: str,
    evaluator: common.CandidateEvaluator,
    positions: Sequence[Any],
    tt: common.TTParameters,
) -> dict[str, Any]:
    """D2 の時間探索1件を実行する。"""
    if len(positions) < _EXTENDED_POSITIONS:
        raise ValueError('stage_d2_validation_positions_too_few')
    bounded = positions[:_EXTENDED_POSITIONS]
    if time_name == '6.5s':
        return common.run_search_suite(
            evaluator,
            bounded,
            policy=common.time65_policy(),
            limit_ns=6_500_000_000,
            tt=tt,
        )
    if time_name == '9.0s':
        return common.run_search_suite(
            evaluator,
            bounded,
            policy=common.time90_policy(),
            limit_ns=None,
            tt=tt,
        )
    raise ValueError(f'unknown_stage_d2_time: {time_name}')


def _extension_rule(
    top_cfg: dict[str, Any],
    stage_d_data: dict[str, Any],
    searches: dict[str, dict[str, Any]],
    extended_matches: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """追補事前登録の拡張判定を適用し、最終準備候補を返す。"""
    cid = str(top_cfg['candidate_id'])
    tt_mode = str(top_cfg['tt_mode'])
    preparation = cast(dict[str, Any], stage_d_data['candidate_e_preparation'])
    verdicts = cast(list[dict[str, Any]], preparation['verdicts'])
    stage_d_verdict = next(
        (item for item in verdicts if str(item.get('candidate_id')) == cid), None
    )
    stage_d_pass = bool(
        stage_d_verdict is not None
        and stage_d_verdict.get('passes') is True
        and preparation.get('preparation_candidate') == cid
        and preparation.get('fallback_to_unchanged_l4') is False
    )
    direct_pass = True
    regret_pass = True
    violations = 0
    reasons: list[str] = []
    if not stage_d_pass:
        reasons.append('stage_d_main_rule_not_passed')
    direct_rates: dict[str, Any] = {}
    timed_regrets: dict[str, Any] = {}
    condition_safety: dict[str, Any] = {}
    for time_name, time_cfg in _TIME_CONDITIONS.items():
        tag = str(time_cfg['tag'])
        cond_name = f'{cid}__{tag}'
        extended = extended_matches.get(cond_name, {})
        rate = extended.get('point_rate')
        direct_rates[time_name] = rate
        if (
            extended.get('completed_pairs') != _EXTENDED_PAIR_COUNT
            or extended.get('games') != _EXTENDED_PAIR_COUNT * 2
        ):
            direct_pass = False
            reasons.append(f'{time_name}:extended_direct_incomplete')
        elif rate is None or float(rate) < 0.50:
            direct_pass = False
            reasons.append(f'{time_name}:extended_direct_point_rate_lt_0_50')
        suite_name = stage_d._timed_suite_name(tag)
        challenger_result = searches[cid][suite_name]
        baseline_result = searches['eval1b_l4'][suite_name]
        challenger_regret = challenger_result.get('regret')
        baseline_regret = baseline_result.get('regret')
        timed_regrets[time_name] = {
            'challenger': challenger_regret,
            'baseline': baseline_regret,
        }
        if (
            challenger_result.get('positions') != _EXTENDED_POSITIONS
            or baseline_result.get('positions') != _EXTENDED_POSITIONS
        ):
            regret_pass = False
            reasons.append(f'{time_name}:extended_search_incomplete')
        elif (
            challenger_regret is None
            or baseline_regret is None
            or float(challenger_regret) > float(baseline_regret)
        ):
            regret_pass = False
            reasons.append(f'{time_name}:extended_timed_regret_worse')
        safety = cast(dict[str, int], extended.get('safety', {}))
        condition_violations = 0
        for key in (
            'illegal_moves',
            'abnormal_exits',
            'nonzero_exits',
            'timeouts_over_target_a',
            'timeouts_over_target_b',
            'timeouts_over_external_a',
            'timeouts_over_external_b',
        ):
            condition_violations += int(safety.get(key, 0))
        search_violations = 0
        for result in (challenger_result, baseline_result):
            search_violations += int(result.get('timeouts_over_limit', 0) or 0)
            search_violations += int(result.get('timeouts_over_target', 0) or 0)
        violations += condition_violations + search_violations
        condition_safety[time_name] = {
            'match_violations': condition_violations,
            'search_violations': search_violations,
        }
        if condition_violations or search_violations:
            reasons.append(
                f'{time_name}:safety_violations:{condition_violations + search_violations}'
            )
    passes = stage_d_pass and direct_pass and regret_pass and violations == 0
    return {
        'top_challenger': cid,
        'tt_mode': tt_mode,
        'stage_d_main_passed': stage_d_pass,
        'extended_direct_point_rates': direct_rates,
        'extended_timed_regrets': timed_regrets,
        'extended_direct_not_losing': direct_pass,
        'extended_timed_regret_not_worse': regret_pass,
        'safety_violations': violations,
        'condition_safety': condition_safety,
        'passes_extension': passes,
        'final_preparation_candidate': cid if passes else 'eval1b_l4',
        'fallback_to_unchanged_l4': not passes,
        'reasons': reasons,
        'rule': (
            'final non-L4 preparation candidate requires Stage D main pass and '
            'extended direct >=0.50 both (20 pairs each), extended val_144 timed '
            'regret <= L4 both, and zero extended safety violations'
        ),
    }


def _load_search_checkpoint(
    path: Path, candidate_id: str, tt_mode: str, suite_name: str
) -> dict[str, Any]:
    """保存済み D2 探索チェックポイントの条件と件数を検証して返す。"""
    raw = cast(dict[str, Any], json.loads(path.read_bytes()))
    result = raw.get('result')
    if (
        raw.get('stage_id') != _STAGE_ID
        or raw.get('candidate_id') != candidate_id
        or raw.get('tt_mode') != tt_mode
        or raw.get('suite') != suite_name
        or raw.get('positions') != _EXTENDED_POSITIONS
        or not isinstance(result, dict)
        or cast(dict[str, Any], result).get('positions') != _EXTENDED_POSITIONS
    ):
        raise ValueError(f'stage_d2_checkpoint_invalid: {path.name}')
    return cast(dict[str, Any], result)


def _run(root: Path) -> None:
    """Stage D2 の拡張時間探索と拡張直接対局を実行する。"""
    root.mkdir(parents=True, exist_ok=True)
    ck_dir = root / 'checkpoints'
    ck_dir.mkdir(parents=True, exist_ok=True)
    stage_d_data, plan, finalists_sha, selection_hash = _load_stage_d_context()
    top_cfg, top_selection_reason = _select_top_challenger(stage_d_data, plan)
    cid = str(top_cfg['candidate_id'])
    tt_mode = str(top_cfg['tt_mode'])
    baseline_cfg = cast(dict[str, Any], plan['baseline'])
    assets = common.verify_fixed_assets()
    sources = common.source_fingerprints(
        extra=(
            'tools/eval_3_stage_d.py',
            'tools/eval_3_stage_d2.py',
            'tools/eval_3_player.py',
        )
    )
    pinned = common.pin_single_cpu()
    start = common.environment_sample()
    entries, loaded_selection_hash = stage_d._load_openings()
    if loaded_selection_hash != selection_hash:
        raise ValueError('stage_d2_openings_selection_hash_mismatch')
    if len(entries) < _EXTENDED_PAIR_COUNT:
        raise ValueError('stage_d2_development_openings_too_few')
    _emit(
        root,
        stage='started',
        assets=assets,
        sources=sources,
        finalists_sha256=finalists_sha,
        top_challenger=cid,
        tt_mode=tt_mode,
        pinned_cpu_mask=pinned,
        environment=start,
    )
    failures: list[dict[str, str]] = []
    completed_search = 0
    try:
        bundle = common.ModelBundle()
        validation, excluded = common.load_validation(2211)
        if len(validation) < _EXTENDED_POSITIONS:
            raise ValueError('stage_d2_validation_too_few')
        configs: list[dict[str, Any]] = [top_cfg, baseline_cfg]
        search_results: dict[str, dict[str, dict[str, Any]]] = {}
        for cfg in configs:
            candidate_id = str(cfg['candidate_id'])
            cfg_tt = str(cfg['tt_mode'])
            evaluator = bundle.evaluator(candidate_id)
            tt = common.tt_parameters(cfg_tt)
            search_results[candidate_id] = {}
            for time_name in _TIME_CONDITIONS:
                suite_name = stage_d._timed_suite_name(str(_TIME_CONDITIONS[time_name]['tag']))
                path = ck_dir / f'{candidate_id}__{cfg_tt}__{suite_name}.json'
                if path.is_file():
                    raw = _load_search_checkpoint(path, candidate_id, cfg_tt, suite_name)
                    search_results[candidate_id][suite_name] = raw
                    completed_search += 1
                    continue
                _check_resources(root)
                _emit(
                    root,
                    stage='search_started',
                    candidate=candidate_id,
                    tt_mode=cfg_tt,
                    suite=suite_name,
                    positions=_EXTENDED_POSITIONS,
                    completed_search_tasks=completed_search,
                    total_search_tasks=4,
                    environment=common.environment_sample(),
                )
                try:
                    result = _run_search_task(time_name, evaluator, validation, tt)
                except Exception as failure:
                    failures.append(
                        {
                            'candidate': candidate_id,
                            'suite': suite_name,
                            'error': f'{type(failure).__name__}: {failure}',
                        }
                    )
                    raise
                replace_json(
                    path,
                    {
                        'stage_id': _STAGE_ID,
                        'candidate_id': candidate_id,
                        'tt_mode': cfg_tt,
                        'suite': suite_name,
                        'positions': _EXTENDED_POSITIONS,
                        'result': result,
                    },
                )
                search_results[candidate_id][suite_name] = result
                completed_search += 1
                _emit(
                    root,
                    stage='search_checkpoint_saved',
                    candidate=candidate_id,
                    tt_mode=cfg_tt,
                    suite=suite_name,
                    completed_search_tasks=completed_search,
                    total_search_tasks=4,
                )

        matches_root = root / 'matches'
        matches_root.mkdir(parents=True, exist_ok=True)
        extended_matches: dict[str, dict[str, Any]] = {}
        for time_name, time_cfg in _TIME_CONDITIONS.items():
            tag = str(time_cfg['tag'])
            target_seconds = float(time_cfg['target_seconds'])
            external_seconds = float(time_cfg['external_seconds'])
            base_cond_name = f'{cid}__{tag}'
            ext_cond_name = f'{cid}__{tag}-ext'
            reuse, reuse_reason, existing_records = _stage_d_condition_reuse(
                _STAGE_D_ROOT,
                stage_d_data,
                entries,
                selection_hash,
                cid,
                tt_mode,
                time_name,
                time_cfg,
            )
            if reuse:
                pair_indices = list(range(4, _EXTENDED_PAIR_COUNT))
            else:
                pair_indices = list(range(_EXTENDED_PAIR_COUNT))
            script_a = stage_d._prepare_wrapper(cid, time_name, tt_mode)
            script_b = stage_d._prepare_wrapper(str(baseline_cfg['candidate_id']), time_name, 'off')
            tasks: dict[str, dict[str, Any]] = {}
            for idx in pair_indices:
                key = f'{idx:02d}-p{idx:02d}'
                tasks[key] = {
                    'root': str(root),
                    'stage_id': _STAGE_ID,
                    'condition': ext_cond_name,
                    'pair_index': idx,
                    'pair_id': key,
                    'case': entries[idx],
                    'cand_a': cid,
                    'time_a': time_name,
                    'tt_a': tt_mode,
                    'cand_b': 'eval1b_l4',
                    'time_b': time_name,
                    'tt_b': 'off',
                    'script_a': str(script_a),
                    'script_b': str(script_b),
                }
            inputs: dict[str, object] = {
                'stage_id': _STAGE_ID,
                'condition': ext_cond_name,
                'selection_hash': selection_hash,
                'openings_sha256': common.OPENINGS_SHA256,
                'candidate_a': cid,
                'time_a': time_name,
                'tt_a': tt_mode,
                'candidate_b': 'eval1b_l4',
                'time_b': time_name,
                'tt_b': 'off',
            }
            ext_dir = matches_root / ext_cond_name
            _check_resources(root)
            _emit(
                root,
                stage='condition_started',
                condition=ext_cond_name,
                base_condition=base_cond_name,
                candidate=cid,
                time=time_name,
                tt_a=tt_mode,
                reuse_stage_d_pairs=reuse,
                reuse_reason=reuse_reason,
                new_pair_indices=pair_indices,
                **_check_resources(root),
            )
            new_records = development_pairs.run_pairs(
                ext_dir,
                tasks,
                inputs,
                _collect_pair,
                _verify_pair,
                workers=1,
                resume=ext_dir.is_dir(),
                environment=_POWER_POLICY,
            )
            if len(new_records) != len(pair_indices):
                raise RuntimeError('stage_d2_pair_result_count_mismatch')
            combined = [*existing_records, *new_records]
            summary = _analyze_records(combined, target_seconds, external_seconds)
            reused_summary: dict[str, Any] | None = None
            if reuse:
                reused_summary = _analyze_records(
                    existing_records, target_seconds, external_seconds
                )
                original_match = cast(
                    dict[str, Any],
                    cast(dict[str, Any], stage_d_data['matches'])[base_cond_name],
                )
                for key in (
                    'completed_pairs',
                    'games',
                    'wins',
                    'losses',
                    'draws',
                    'pair_points',
                    'point_rate',
                    'pair_margins',
                    'mean_margin_stones',
                    'black',
                    'white',
                    'safety',
                    'timing_a',
                    'timing_b',
                    'internal_a',
                    'internal_b',
                ):
                    if reused_summary.get(key) != original_match.get(key):
                        raise ValueError(
                            f'stage_d_original_aggregate_mismatch:{base_cond_name}:{key}'
                        )
            summary['reuse_stage_d_pairs'] = reuse
            summary['reuse_stage_d_reason'] = reuse_reason
            summary['stage_d_reused_pair_count'] = len(existing_records)
            summary['new_pair_count'] = len(new_records)
            summary['stage_d_reused_4pair_summary'] = reused_summary
            summary['condition_dir'] = str(ext_dir)
            extended_matches[base_cond_name] = summary
            _emit(
                root,
                stage='condition_complete',
                condition=ext_cond_name,
                completed_pairs=summary.get('completed_pairs'),
                point_rate=summary.get('point_rate'),
                reuse_stage_d_pairs=reuse,
                **_check_resources(root),
            )

        verdict = _extension_rule(top_cfg, stage_d_data, search_results, extended_matches)
        original_matches = cast(dict[str, Any], stage_d_data.get('matches', {}))
        compact_search: dict[str, dict[str, Any]] = {}
        for candidate_id, suites in search_results.items():
            compact_search[candidate_id] = {}
            for suite_name, result in suites.items():
                compact_search[candidate_id][suite_name] = {
                    key: result.get(key)
                    for key in (
                        'candidate_id',
                        'table_bytes',
                        'model_size_bytes',
                        'source_models',
                        'derived_config_sha256',
                        'note',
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
                        'peak_working_set_bytes',
                    )
                    if key in result
                }
        summary_payload = {
            'stage_id': _STAGE_ID,
            'experiment': common.EXPERIMENT_ID,
            'assets': assets,
            'sources': sources,
            'argv': list(sys.argv),
            'cwd': str(Path.cwd()),
            'pinned_cpu_mask': pinned,
            'start_environment': start,
            'end_environment': common.environment_sample(),
            'validation_excluded': excluded,
            'reference_stage_d': {
                'root': str(_STAGE_D_ROOT),
                'stage_d_sha256': common.sha256_file(_STAGE_D_ROOT / 'stage_d.json'),
                'inventory_combined_sha256': common.canonical_digest(
                    cast(
                        dict[str, Any],
                        json.loads((_STAGE_D_ROOT / 'inventory.json').read_bytes()),
                    )['files']
                ),
                'finalists_sha256': finalists_sha,
            },
            'top_selection': {
                'challenger': top_cfg,
                'reason': top_selection_reason,
            },
            'search': compact_search,
            'stage_d_original_matches': {
                f'{cid}__{tag}': original_matches.get(f'{cid}__{tag}', {})
                for tag in (str(cfg['tag']) for cfg in _TIME_CONDITIONS.values())
            },
            'extended_matches': extended_matches,
            'extension_verdict': verdict,
            'counts': {
                'search_tasks': sum(len(v) for v in search_results.values()),
                'extended_match_conditions': len(extended_matches),
                'extended_match_pairs_total': sum(
                    int(item.get('completed_pairs', 0)) for item in extended_matches.values()
                ),
                'extended_match_games_total': sum(
                    int(item.get('games', 0)) for item in extended_matches.values()
                ),
                'reused_stage_d_pairs_total': sum(
                    int(item.get('stage_d_reused_pair_count', 0))
                    for item in extended_matches.values()
                ),
                'failures': len(failures),
                'failure_details': failures,
            },
        }
        replace_json(root / 'stage_d2.json', summary_payload)
        common.write_inventory(root)
        _emit(
            root,
            stage='complete',
            counts=summary_payload['counts'],
            final_preparation_candidate=verdict['final_preparation_candidate'],
        )
    except BaseException as failure:
        _emit(
            root,
            stage='failed',
            error=f'{type(failure).__name__}: {failure}',
        )
        raise


def _analyze(root: Path) -> dict[str, Any]:
    """保存済み Stage D2 の要約と拡張判定を返す。"""
    data = cast(dict[str, Any], json.loads((root / 'stage_d2.json').read_bytes()))
    matches: dict[str, Any] = {}
    for name, item in cast(dict[str, Any], data['extended_matches']).items():
        matches[name] = {
            key: item.get(key)
            for key in (
                'completed_pairs',
                'games',
                'pair_indices',
                'wins',
                'losses',
                'draws',
                'point_rate',
                'point_rate_ci95',
                'mean_margin_stones',
                'margin_ci95',
                'black',
                'white',
                'safety',
                'timing_a',
                'timing_b',
                'internal_a',
                'internal_b',
                'reuse_stage_d_pairs',
                'reuse_stage_d_reason',
                'stage_d_reused_pair_count',
                'new_pair_count',
                'stage_d_reused_4pair_summary',
            )
            if key in item
        }
    return {
        'stage_id': _STAGE_ID,
        'top_selection': data['top_selection'],
        'search': data['search'],
        'extended_matches': matches,
        'stage_d_original_matches': data['stage_d_original_matches'],
        'extension_verdict': data['extension_verdict'],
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
        info = common.launch_detached('tools.eval_3_stage_d2', root, _STAGE_ID)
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
