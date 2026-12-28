"""Eval-3 Stage D: 総合検証と開発対局（基準 L4 と最大2 challenger）。

- 固定 D4/D6（val_200）、終盤 oracle（空き8以下）、Game Analysis 回帰（56局面）、
  時間探索 6.5秒・9.0秒（val_48）を評価する。
- challenger vs eval1b_l4 を 6.5秒・9.0秒で各4ペア（8局、先後交換、1 worker）。
- 事前登録の候補E準備規則を適用し、正式採用・凍結・提出は行わない。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from time import process_time
from typing import Any, cast

from harness import evaluate, openings, referee, statistics
from harness.protocol import HarnessError, Player
from tools import development_pairs
from tools import eval_3_common as common
from tools.experiment_environment import PowerPolicy, _memory, read_power, stop_reason
from tools.phase7_longrun_os import replace_json

_STAGE_ID = 'eval-3-stage-d-20261227-01'
_RUNTIME_ROOT = (common.ROOT / 'evaluation_results/eval-3-stage-d-runtime').resolve()
_OPENING_SEED = 20261224
_PAIR_COUNT = 20
_SELECTED_PAIR_COUNT = 4
_DEFAULT_MIN_DISK = 8 * 1024**3
_DEFAULT_MIN_MEM = 2 * 1024**3


def _timed_suite_name(tag: str) -> str:
    """時間条件タグから時間探索スイート名を返す。"""
    if tag == '65':
        return 'timed_6_5s'
    if tag == '90':
        return 'timed_9_0s'
    raise ValueError(f'unknown_time_tag: {tag}')


_TIME_CONDITIONS: dict[str, dict[str, Any]] = {
    '6.5s': {
        'tag': '65',
        'target_seconds': 7.0,
        'external_seconds': 10.0,
        'policy': 'time65',
        'limit_ns': 6_500_000_000,
    },
    '9.0s': {
        'tag': '90',
        'target_seconds': 9.5,
        'external_seconds': 10.0,
        'policy': 'time90',
        'limit_ns': None,
    },
}


def _check_resources(root: Path) -> dict[str, Any]:
    """AC 電源・空きメモリ・空きディスクを確認する。"""
    power = read_power()
    mem = _memory()
    disk_free = shutil.disk_usage(root).free
    reason = stop_reason(power, PowerPolicy(battery_stop_percent=20, require_ac=True))
    if mem is None or int(mem['available_bytes']) < _DEFAULT_MIN_MEM:
        raise RuntimeError('resource_stop: low_memory')
    if reason is not None or disk_free < _DEFAULT_MIN_DISK:
        raise RuntimeError(f'resource_stop: {reason or "low_disk"}')
    return {
        'power': power,
        'available_memory_bytes': mem['available_bytes'],
        'disk_free_bytes': disk_free,
    }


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


def _load_plan(root: Path) -> dict[str, Any]:
    """Stage D の finalists.json を読み、候補と TT 条件を検証する。"""
    path = root / 'finalists.json'
    if not path.is_file():
        raise FileNotFoundError(f'Stage D finalists.json が必要です: {path}')
    raw = cast(dict[str, Any], json.loads(path.read_bytes()))
    baseline = cast(dict[str, Any], raw.get('baseline', {}))
    challengers_raw = raw.get('challengers', [])
    if baseline.get('candidate_id') != 'eval1b_l4' or baseline.get('tt_mode') != 'off':
        raise ValueError('invalid_stage_d_baseline')
    if not isinstance(challengers_raw, list) or not 1 <= len(challengers_raw) <= 2:
        raise ValueError('invalid_stage_d_challengers')
    challengers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item_raw in challengers_raw:
        item = cast(dict[str, Any], item_raw)
        cid = str(item.get('candidate_id', ''))
        if (
            not cid
            or cid == 'eval1b_l4'
            or cid in seen
            or item.get('tt_mode') not in ('off', 'tt_s4')
        ):
            raise ValueError(f'invalid_stage_d_challenger: {item}')
        seen.add(cid)
        challengers.append(
            {
                'candidate_id': cid,
                'tt_mode': str(item['tt_mode']),
                'selection_reason': str(item.get('selection_reason', '')),
            }
        )
    return {
        'baseline': {
            'candidate_id': 'eval1b_l4',
            'tt_mode': 'off',
            'selection_reason': 'unchanged Eval-1B L4 baseline',
        },
        'challengers': challengers,
        'pair_count': _SELECTED_PAIR_COUNT,
        'notes': str(raw.get('notes', '')),
    }


def _prepare_wrapper(candidate: str, time_mode: str, tt_mode: str) -> Path:
    """候補・時間・TT 条件を固定した対局ラッパースクリプトを生成する。"""
    wrappers_dir = _RUNTIME_ROOT / 'wrappers'
    wrappers_dir.mkdir(parents=True, exist_ok=True)
    safe_time = time_mode.replace('.', '')
    path = wrappers_dir / f'{candidate}_{safe_time}_{tt_mode}.py'
    content = (
        'from __future__ import annotations\n'
        'import sys\n'
        'from pathlib import Path\n\n'
        f'sys.path.insert(0, {str(common.ROOT)!r})\n'
        'from tools.eval_3_player import run_player\n\n'
        "if __name__ == '__main__':\n"
        f'    run_player({candidate!r}, {time_mode!r}, {tt_mode!r})\n'
    )
    if path.is_file():
        if path.read_text(encoding='utf-8') != content:
            raise ValueError(f'wrapper_tampered: {path.name}')
    else:
        path.write_text(content, encoding='utf-8')
    return path


def _load_openings() -> tuple[list[dict[str, Any]], str]:
    """development.json から 20 ペアの開局を固定 seed で選ぶ。"""
    if common.sha256_file(common.OPENINGS_PATH) != common.OPENINGS_SHA256:
        raise ValueError('development_openings_sha256_mismatch')
    pop = openings.load_population(common.OPENINGS_PATH)
    selected, manifest = openings.select_entries(pop, _PAIR_COUNT, _OPENING_SEED)
    return [dict(entry) for entry in selected], str(manifest['selection_hash'])


def _summarize_step_log(path: Path) -> dict[str, Any]:
    """探索ステップログから深さ・ノード・内部時間・TT 統計を集計する。"""
    if not path.is_file():
        return {
            'moves': 0,
            'depths': [],
            'nodes': 0,
            'leaves': 0,
            'elapsed_ns': 0,
            'tt_totals': {},
        }
    depths: list[int] = []
    nodes = 0
    leaves = 0
    elapsed_ns = 0
    tt_totals: dict[str, int] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        depths.append(int(item['completed_depth']))
        nodes += int(item['nodes'])
        leaves += int(item['leaves'])
        elapsed_ns += int(item['elapsed_ns'])
        stats = item.get('tt_stats')
        if isinstance(stats, dict):
            for key, value in cast(dict[str, object], stats).items():
                if not isinstance(value, int):
                    continue
                if key in ('capacity',):
                    tt_totals[key] = value
                elif key == 'peak_entries':
                    tt_totals[key] = max(tt_totals.get(key, 0), value)
                else:
                    tt_totals[key] = tt_totals.get(key, 0) + value
    return {
        'moves': len(depths),
        'depths': depths,
        'nodes': nodes,
        'leaves': leaves,
        'elapsed_ns': elapsed_ns,
        'tt_totals': tt_totals,
    }


def _play_one_game(
    script_a: Path,
    script_b: Path,
    *,
    leg: int,
    case: dict[str, Any],
    pair_id: str,
    seeds: dict[str, int],
    step_paths: dict[str, Path],
    peak_paths: dict[str, Path],
) -> dict[str, Any]:
    """通常プロトコルで1局を実行し、コマンド・ピークメモリを記録する。"""
    colors = {'B': 'A', 'W': 'B'} if leg % 2 == 0 else {'B': 'B', 'W': 'A'}
    rows: tuple[str, ...] = referee.INITIAL_ROWS
    players: dict[str, Player] = {}
    checkpoint = evaluate._game_checkpoint.get()
    game: dict[str, Any] = {
        'index': leg,
        'pair_id': pair_id,
        'case_id': case['case_id'],
        'leg': leg,
        'colors': colors,
        'seeds': seeds,
        'moves': [],
        'result': None,
        'winner': None,
        'score_a': None,
        'error': None,
        'game_status': 'incomplete',
        'protocol_status': 'not_checked',
        'players': {
            label: {
                'launch_status': 'not_started',
                'commands': [],
                'exit_code': None,
                'peak_working_set_bytes': None,
            }
            for label in ('A', 'B')
        },
    }
    try:
        if checkpoint is not None:
            checkpoint(leg, 'start')
        for label, script in (('A', script_a), ('B', script_b)):
            old_log = os.environ.get('EVAL3_STEP_LOG')
            old_peak = os.environ.get('EVAL3_PEAK_PATH')
            os.environ['EVAL3_STEP_LOG'] = str(step_paths[label])
            os.environ['EVAL3_PEAK_PATH'] = str(peak_paths[label])
            try:
                players[label] = Player(
                    script,
                    seed=seeds[label],
                    startup_timeout=5.0,
                    command_timeout=1.0,
                    genmove_timeout=10.0,
                )
            finally:
                if old_log is None:
                    os.environ.pop('EVAL3_STEP_LOG', None)
                else:
                    os.environ['EVAL3_STEP_LOG'] = old_log
                if old_peak is None:
                    os.environ.pop('EVAL3_PEAK_PATH', None)
                else:
                    os.environ['EVAL3_PEAK_PATH'] = old_peak
        for om in case['moves']:
            if checkpoint is not None:
                checkpoint(leg, 'turn')
            color = str(om['color'])
            pos = om['position']
            if pos is not None:
                move = (int(pos[0]), int(pos[1]))
                rows = referee.apply_move(rows, color, move)
                for label in ('A', 'B'):
                    resp = players[label].command(f'play {color} {move[0]} {move[1]}')[0]
                    if resp != 'OK':
                        raise HarnessError('protocol_error', f'{label} rejected opening play')
        if tuple(rows) != tuple(case['board']):
            raise HarnessError('board_mismatch', 'opening replay mismatch')

        color = str(case['to_move'])
        for _ in range(128):
            if referee.result(rows) != 'NG':
                break
            if checkpoint is not None:
                checkpoint(leg, 'turn')
            label = colors[color]
            other = 'B' if label == 'A' else 'A'
            possible = referee.legal_moves(rows, color)
            resp = players[label].command(f'genmove {color}')[0]
            cmd_rec = players[label].commands[-1]
            cmd_rec['phase'] = 'normal_move' if possible else 'pass_probe'
            if resp == 'NG':
                if possible:
                    raise HarnessError('illegal_move', f'{label} returned NG with legal moves')
                pos_out = None
            else:
                parts = resp.split()
                if len(parts) != 2:
                    raise HarnessError('illegal_move', f'{label} invalid move format: {resp}')
                move = (int(parts[0]), int(parts[1]))
                if move not in possible:
                    raise HarnessError('illegal_move', f'{label} illegal move: {resp}')
                rows = referee.apply_move(rows, color, move)
                ack = players[other].command(f'play {color} {move[0]} {move[1]}')[0]
                if ack != 'OK':
                    raise HarnessError('protocol_error', f'{other} rejected play')
                pos_out = list(move)
            game['moves'].append({'color': color, 'player': label, 'position': pos_out})
            color = 'W' if color == 'B' else 'B'

        final_result = referee.result(rows)
        if final_result == 'NG':
            raise HarnessError('protocol_error', 'game did not reach terminal state')
        for label in ('A', 'B'):
            if tuple(players[label].command('showboard')) != rows:
                raise HarnessError('board_mismatch', f'{label} showboard mismatch')
            if players[label].command('result')[0] != final_result:
                raise HarnessError('protocol_error', f'{label} result mismatch')
            try:
                players[label].finish()
            except HarnessError as quit_err:
                if 'quit' not in str(quit_err):
                    raise
                players[label].abort()

        black_count = sum(row.count('B') for row in rows)
        white_count = sum(row.count('W') for row in rows)
        a_color = 'B' if colors['B'] == 'A' else 'W'
        score_a = (black_count - white_count) if a_color == 'B' else (white_count - black_count)
        winner = 'draw' if score_a == 0 else ('A' if score_a > 0 else 'B')
        game['result'] = final_result
        game['winner'] = winner
        game['score_a'] = score_a
        game['game_status'] = 'complete'
        game['protocol_status'] = 'verified'
    except HarnessError as err:
        game['error'] = {'kind': err.kind, 'message': str(err)}
    finally:
        for label, player in players.items():
            if game['game_status'] != 'complete':
                try:
                    player.abort()
                except Exception:
                    pass
            ev = player.evidence()
            peak_value: int | None = None
            peak_path = peak_paths[label]
            if peak_path.is_file():
                try:
                    peak_data = json.loads(peak_path.read_bytes())
                    raw_peak = peak_data.get('peak_working_set_bytes')
                    if isinstance(raw_peak, int):
                        peak_value = raw_peak
                except (OSError, ValueError):
                    peak_value = None
            game['players'][label] = {
                'launch_status': 'started',
                'commands': player.commands,
                'exit_code': ev.get('exit_code'),
                'peak_working_set_bytes': peak_value,
            }
    if checkpoint is not None:
        checkpoint(leg, 'end')
    return game


def _collect_pair(attempt: Path, task: dict[str, Any]) -> dict[str, Any]:
    """1開局ペア（先後交換の2局）を実行して保存する。"""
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
        game = _play_one_game(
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
            raise RuntimeError(f'stage_d_game_incomplete: {game.get("error")}')
        games.append(game)
        step_logs_a.append(_summarize_step_log(step_paths['A']))
        step_logs_b.append(_summarize_step_log(step_paths['B']))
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
        total_pairs=_SELECTED_PAIR_COUNT,
        **_check_resources(root),
    )
    return payload


def _verify_pair(attempt: Path, task: dict[str, Any]) -> dict[str, Any]:
    """保存済みペアの証拠を検証して返す。"""
    data = json.loads((attempt / 'pair.json').read_bytes())
    games = data.get('games', [])
    if (
        data.get('pair_id') != task['pair_id']
        or data.get('case_id') != task['case']['case_id']
        or len(games) != 2
        or any(g.get('game_status') != 'complete' for g in games)
    ):
        raise ValueError(f'pair_verification_failed: {task["pair_id"]}')
    return cast(dict[str, Any], data)


def _aggregate_step_logs(logs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """1プレイヤー分のステップログ集計を返す。"""
    depths: list[int] = []
    nodes = 0
    leaves = 0
    elapsed_ns = 0
    tt_totals: dict[str, int] = {}
    moves = 0
    for entry in logs:
        entry_depths = [int(depth) for depth in cast(list[int], entry.get('depths', []))]
        depths.extend(entry_depths)
        moves += int(entry.get('moves', len(entry_depths)))
        nodes += int(entry.get('nodes', 0))
        leaves += int(entry.get('leaves', 0))
        elapsed_ns += int(entry.get('elapsed_ns', 0))
        raw_tt = cast(dict[str, int], entry.get('tt_totals', {}))
        for key, value in raw_tt.items():
            if key == 'capacity':
                tt_totals[key] = value
            elif key == 'peak_entries':
                tt_totals[key] = max(tt_totals.get(key, 0), value)
            else:
                tt_totals[key] = tt_totals.get(key, 0) + value
    return {
        'moves': moves,
        'mean_depth': sum(depths) / len(depths) if depths else None,
        'max_depth': max(depths) if depths else None,
        'nodes': nodes,
        'leaves': leaves,
        'internal_search_seconds': elapsed_ns / 1_000_000_000,
        'nps': nodes / (elapsed_ns / 1_000_000_000) if elapsed_ns > 0 else None,
        'tt_totals': tt_totals,
    }


def _analyze_condition(
    cond_dir: Path, target_seconds: float, external_seconds: float
) -> dict[str, Any]:
    """1条件の完了ペアから勝敗・安全・時間・内部探索を集計する。"""
    if not cond_dir.is_dir():
        return {'completed_pairs': 0}
    pair_records: list[dict[str, Any]] = []
    for pair_dir in sorted(cond_dir.glob('*-p*')):
        for marker in sorted(pair_dir.glob('*/complete.json')):
            attempt = marker.parent
            if json.loads(marker.read_bytes()) != development_pairs._inventory(attempt):
                continue
            pair_records.append(json.loads((attempt / 'pair.json').read_bytes()))
            break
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
        for g in rec['games']:
            games.append(g)
            if g.get('game_status') != 'complete' or g.get('protocol_status') != 'verified':
                abnormal_exits += 1
            if g.get('error') and 'illegal' in str(g['error']):
                illegal_moves += 1
            for label in ('A', 'B'):
                evidence = g['players'][label]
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
            a_color = 'B' if g['colors']['B'] == 'A' else 'W'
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
                for cmd in g['players'][label]['commands']:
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
        'internal_a': _aggregate_step_logs(step_logs_a),
        'internal_b': _aggregate_step_logs(step_logs_b),
    }


def _compact_search_result(result: dict[str, Any]) -> dict[str, Any]:
    """生の selection を除いた探索結果の要約を返す。"""
    return {key: value for key, value in result.items() if key != 'selection'}


def _run_search_task(
    suite_name: str,
    evaluator: common.CandidateEvaluator,
    validation: Sequence[Any],
    tt: common.TTParameters,
) -> dict[str, Any]:
    """Stage D の探索タスク1件を実行する。"""
    if suite_name == 'fixed_d4':
        return common.run_search_suite(
            evaluator,
            validation[:200],
            policy=common.d4_policy(),
            limit_ns=None,
            tt=tt,
        )
    if suite_name == 'fixed_d6':
        return common.run_search_suite(
            evaluator,
            validation[:200],
            policy=common.d6_policy(),
            limit_ns=None,
            tt=tt,
        )
    if suite_name == 'endgame_oracle':
        return common.run_endgame_oracle(evaluator, validation, tt)
    if suite_name == 'game_analysis':
        return common.run_ga_regression(evaluator, tt)
    if suite_name == 'timed_6_5s':
        return common.run_search_suite(
            evaluator,
            validation[:48],
            policy=common.time65_policy(),
            limit_ns=6_500_000_000,
            tt=tt,
        )
    if suite_name == 'timed_9_0s':
        return common.run_search_suite(
            evaluator,
            validation[:48],
            policy=common.time90_policy(),
            limit_ns=None,
            tt=tt,
        )
    raise ValueError(f'unknown_stage_d_suite: {suite_name}')


def _candidate_e_rule(
    plan: dict[str, Any],
    search: dict[str, dict[str, dict[str, Any]]],
    matches: dict[str, dict[str, Any]],
    time_conditions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """事前登録の候補E準備規則を適用し、準備候補だけを返す。"""
    baseline_id = 'eval1b_l4'
    baseline_search = search[baseline_id]
    verdicts: list[dict[str, Any]] = []
    passing: list[str] = []
    for challenger_cfg in plan['challengers']:
        cid = str(challenger_cfg['candidate_id'])
        direct_pass = True
        regret_pass = True
        violations = 0
        reasons: list[str] = []
        direct_rates: dict[str, Any] = {}
        timed_regrets: dict[str, Any] = {}
        for time_name, time_cfg in time_conditions.items():
            tag = str(time_cfg['tag'])
            cond_name = f'{cid}__{tag}'
            direct = matches.get(cond_name, {})
            point_rate = direct.get('point_rate')
            direct_rates[time_name] = point_rate
            if direct.get('completed_pairs') != _SELECTED_PAIR_COUNT:
                direct_pass = False
                reasons.append(f'{time_name}:direct_incomplete')
            elif point_rate is None or float(point_rate) < 0.50:
                direct_pass = False
                reasons.append(f'{time_name}:direct_point_rate_lt_0_50')
            suite_name = _timed_suite_name(tag)
            baseline_regret = baseline_search[suite_name]['regret']
            challenger_regret = search[cid][suite_name]['regret']
            timed_regrets[time_name] = {
                'challenger': challenger_regret,
                'baseline': baseline_regret,
            }
            if (
                challenger_regret is None
                or baseline_regret is None
                or float(challenger_regret) > float(baseline_regret)
            ):
                regret_pass = False
                reasons.append(f'{time_name}:timed_regret_worse')
            safety = cast(dict[str, int], direct.get('safety', {}))
            for key in (
                'illegal_moves',
                'abnormal_exits',
                'nonzero_exits',
                'timeouts_over_target_a',
                'timeouts_over_target_b',
                'timeouts_over_external_a',
                'timeouts_over_external_b',
            ):
                violations += int(safety.get(key, 0))
        for suite_name in ('fixed_d4', 'fixed_d6', 'game_analysis', 'timed_6_5s', 'timed_9_0s'):
            result = search[cid][suite_name]
            violations += int(result.get('timeouts_over_limit', 0) or 0)
            if suite_name in ('game_analysis', 'timed_6_5s', 'timed_9_0s'):
                violations += int(result.get('timeouts_over_target', 0) or 0)
        endgame = search[cid]['endgame_oracle']
        violations += int(endgame.get('timeouts_over_target', 0) or 0)
        if violations:
            reasons.append(f'safety_violations:{violations}')
        passed = direct_pass and regret_pass and violations == 0
        if passed:
            passing.append(cid)
        verdicts.append(
            {
                'candidate_id': cid,
                'tt_mode': challenger_cfg['tt_mode'],
                'direct_point_rates': direct_rates,
                'timed_regrets': timed_regrets,
                'direct_not_losing': direct_pass,
                'timed_regret_not_worse': regret_pass,
                'safety_violations': violations,
                'passes': passed,
                'reasons': reasons,
            }
        )
    if passing:

        def rank(cid: str) -> tuple[float, float, str]:
            rates = []
            regrets = []
            for time_name, time_cfg in time_conditions.items():
                tag = str(time_cfg['tag'])
                direct = matches.get(f'{cid}__{tag}', {})
                rate = direct.get('point_rate')
                rates.append(-float(rate) if rate is not None else 1_000_000.0)
                suite = _timed_suite_name(tag)
                regret = search[cid][suite].get('regret')
                regrets.append(float(regret) if regret is not None else 1_000_000.0)
            return (sum(rates) / len(rates), sum(regrets) / len(regrets), cid)

        selected = sorted(passing, key=rank)[0]
        return {
            'preparation_candidate': selected,
            'fallback_to_unchanged_l4': False,
            'verdicts': verdicts,
            'rule': 'non-L4 must satisfy direct >=0.50 both, timed regret <= L4 both, safety violations 0',
        }
    return {
        'preparation_candidate': 'eval1b_l4',
        'fallback_to_unchanged_l4': True,
        'verdicts': verdicts,
        'rule': 'non-L4 must satisfy direct >=0.50 both, timed regret <= L4 both, safety violations 0',
    }


def _run(root: Path) -> None:
    """Stage D の探索・終盤oracle・GA回帰・開発対局を実行する。"""
    root.mkdir(parents=True, exist_ok=True)
    ck_dir = root / 'checkpoints'
    ck_dir.mkdir(parents=True, exist_ok=True)
    plan = _load_plan(root)
    plan_sha = common.sha256_file(root / 'finalists.json')
    assets = common.verify_fixed_assets()
    sources = common.source_fingerprints(
        extra=(
            'tools/eval_3_stage_d.py',
            'tools/eval_3_player.py',
        )
    )
    pinned = common.pin_single_cpu()
    start = common.environment_sample()
    _emit(
        root,
        stage='started',
        assets=assets,
        sources=sources,
        plan_sha256=plan_sha,
        pinned_cpu_mask=pinned,
        environment=start,
    )
    failures: list[dict[str, str]] = []
    completed = 0
    try:
        bundle = common.ModelBundle()
        validation, excluded = common.load_validation(2211)
        configs: list[dict[str, Any]] = [
            *plan['challengers'],
            plan['baseline'],
        ]
        suites = (
            'fixed_d4',
            'fixed_d6',
            'endgame_oracle',
            'game_analysis',
            'timed_6_5s',
            'timed_9_0s',
        )
        search_results: dict[str, dict[str, dict[str, Any]]] = {}
        for cfg in configs:
            cid = str(cfg['candidate_id'])
            tt_mode = str(cfg['tt_mode'])
            evaluator = bundle.evaluator(cid)
            tt = common.tt_parameters(tt_mode)
            search_results[cid] = {}
            for suite_name in suites:
                path = ck_dir / f'{cid}__{tt_mode}__{suite_name}.json'
                if path.is_file():
                    raw = json.loads(path.read_bytes())['result']
                    search_results[cid][suite_name] = raw
                    completed += 1
                    continue
                _check_resources(root)
                _emit(
                    root,
                    stage='search_started',
                    candidate=cid,
                    tt_mode=tt_mode,
                    suite=suite_name,
                    completed_tasks=completed,
                    environment=common.environment_sample(),
                )
                try:
                    result = _run_search_task(suite_name, evaluator, validation, tt)
                except Exception as failure:
                    failures.append(
                        {
                            'candidate': cid,
                            'suite': suite_name,
                            'error': f'{type(failure).__name__}: {failure}',
                        }
                    )
                    raise
                replace_json(
                    path,
                    {
                        'stage_id': _STAGE_ID,
                        'candidate_id': cid,
                        'tt_mode': tt_mode,
                        'suite': suite_name,
                        'result': result,
                    },
                )
                search_results[cid][suite_name] = result
                completed += 1
                _emit(
                    root,
                    stage='search_checkpoint_saved',
                    candidate=cid,
                    suite=suite_name,
                    completed_tasks=completed,
                )

        entries, selection_hash = _load_openings()
        pair_entries = entries[:_SELECTED_PAIR_COUNT]
        if len(pair_entries) != _SELECTED_PAIR_COUNT:
            raise ValueError('development_openings_too_few')
        matches_root = root / 'matches'
        matches_root.mkdir(parents=True, exist_ok=True)
        matches: dict[str, dict[str, Any]] = {}
        for challenger_cfg in plan['challengers']:
            cid = str(challenger_cfg['candidate_id'])
            tt_a = str(challenger_cfg['tt_mode'])
            for time_name, time_cfg in _TIME_CONDITIONS.items():
                tag = str(time_cfg['tag'])
                cond_name = f'{cid}__{tag}'
                cond_dir = matches_root / cond_name
                script_a = _prepare_wrapper(cid, time_name, tt_a)
                script_b = _prepare_wrapper(plan['baseline']['candidate_id'], time_name, 'off')
                tasks: dict[str, dict[str, Any]] = {}
                for idx, case in enumerate(pair_entries):
                    key = f'{idx:02d}-p{idx:02d}'
                    tasks[key] = {
                        'root': str(root),
                        'stage_id': _STAGE_ID,
                        'condition': cond_name,
                        'pair_index': idx,
                        'pair_id': key,
                        'case': case,
                        'cand_a': cid,
                        'time_a': time_name,
                        'tt_a': tt_a,
                        'cand_b': 'eval1b_l4',
                        'time_b': time_name,
                        'tt_b': 'off',
                        'script_a': str(script_a),
                        'script_b': str(script_b),
                    }
                inputs = {
                    'stage_id': _STAGE_ID,
                    'condition': cond_name,
                    'selection_hash': selection_hash,
                    'openings_sha256': common.OPENINGS_SHA256,
                    'candidate_a': cid,
                    'time_a': time_name,
                    'tt_a': tt_a,
                    'candidate_b': 'eval1b_l4',
                    'time_b': time_name,
                    'tt_b': 'off',
                }
                _check_resources(root)
                _emit(
                    root,
                    stage='condition_started',
                    condition=cond_name,
                    candidate=cid,
                    time=time_name,
                    tt_a=tt_a,
                    **_check_resources(root),
                )
                development_pairs.run_pairs(
                    cond_dir,
                    tasks,
                    inputs,
                    _collect_pair,
                    _verify_pair,
                    workers=1,
                    resume=cond_dir.is_dir(),
                    environment=PowerPolicy(battery_stop_percent=20, require_ac=True),
                )
                matches[cond_name] = _analyze_condition(
                    cond_dir,
                    float(time_cfg['target_seconds']),
                    float(time_cfg['external_seconds']),
                )

        preparation = _candidate_e_rule(plan, search_results, matches, _TIME_CONDITIONS)
        summary = {
            'stage_id': _STAGE_ID,
            'experiment': common.EXPERIMENT_ID,
            'assets': assets,
            'sources': sources,
            'argv': list(sys.argv),
            'pinned_cpu_mask': pinned,
            'plan': plan,
            'plan_sha256': plan_sha,
            'openings_selection_hash': selection_hash,
            'start_environment': start,
            'end_environment': common.environment_sample(),
            'validation_excluded': excluded,
            'search': {
                cid: {
                    suite: _compact_search_result(result) for suite, result in suites_data.items()
                }
                for cid, suites_data in search_results.items()
            },
            'matches': matches,
            'candidate_e_preparation': preparation,
            'counts': {
                'search_tasks': sum(len(v) for v in search_results.values()),
                'match_conditions': len(matches),
                'match_games': sum(int(item.get('games', 0)) for item in matches.values()),
                'failures': len(failures),
                'failure_details': failures,
            },
        }
        replace_json(root / 'stage_d.json', summary)
        common.write_inventory(root)
        _emit(root, stage='complete', counts=summary['counts'])
    except BaseException as failure:
        _emit(
            root,
            stage='failed',
            error=f'{type(failure).__name__}: {failure}',
        )
        raise


def _analyze(root: Path) -> dict[str, Any]:
    """保存済み Stage D の要約と候補E準備判定を返す。"""
    data = json.loads((root / 'stage_d.json').read_bytes())
    compact_search: dict[str, Any] = {}
    for cid, suites in data['search'].items():
        compact_search[cid] = {}
        for suite_name, result in suites.items():
            compact_search[cid][suite_name] = {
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
                    'oracle_regret',
                    'oracle_top1',
                    'played_move_match_rate',
                    'exact_optimal_rate',
                    'peak_working_set_bytes',
                    'tt_stats',
                )
                if key in result
            }
    compact_matches: dict[str, Any] = {}
    for name, item in data['matches'].items():
        compact_matches[name] = {
            key: item.get(key)
            for key in (
                'completed_pairs',
                'games',
                'wins',
                'losses',
                'draws',
                'point_rate',
                'point_rate_ci95',
                'pair_points',
                'mean_margin_stones',
                'margin_ci95',
                'black',
                'white',
                'safety',
                'timing_a',
                'timing_b',
                'internal_a',
                'internal_b',
            )
        }
    return {
        'stage_id': _STAGE_ID,
        'search': compact_search,
        'matches': compact_matches,
        'candidate_e_preparation': data['candidate_e_preparation'],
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
        info = common.launch_detached('tools.eval_3_stage_d', root, _STAGE_ID)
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
