"""Eval-2 Stage C / C2: 開発用対局（6.5秒・9.0秒 各20ペア40局）の自律ランナー。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import zipfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from time import process_time, sleep
from typing import Any, cast

from harness import openings, referee, statistics
from harness.protocol import HarnessError, Player
from tools import development_pairs
from tools.experiment_environment import PowerPolicy, _memory, read_power, stop_reason
from tools.phase7_longrun_os import Busy, child, identity, lease, replace_json

_REPO_ROOT = Path(__file__).resolve().parents[1]
_OPENINGS_PATH = Path('benchmark_sets/phase0/development.json')
_OPENINGS_SHA256 = '59dcc82a4365dfbad5403a834558fe66d8522c3e9d8d3a4cfaee7f388db34c13'
_CANDIDATE_C_ZIP = Path(
    'submissions/candidate-c/ranger-candidate-c-adap-d3-ekh-m1-20261218-2a891a8.zip'
)
_CANDIDATE_C_SHA256 = '0e0ac3ce5604684b50ca7b0dbfc5b82575e36c1a80a72c844f95593349c48d91'
_OPENING_SEED = 20261224
_PAIR_COUNT = 20
_DEFAULT_MIN_DISK = 8 * 1024**3
_DEFAULT_MIN_MEM = 2 * 1024**3

_STAGES: dict[str, dict[str, Any]] = {
    'c': {
        'stage_id': 'eval-2-stage-c-match-20261224-01',
        'conditions': {
            'c65': {
                'candidate_a': ('eval2_lines', '6.5s'),
                'candidate_b': ('frozen_candidate_c', '6.5s'),
                'target_seconds': 7.0,
                'external_seconds': 10.0,
            },
            'c90': {
                'candidate_a': ('eval2_lines', '9.0s'),
                'candidate_b': ('w0_s5', '9.0s'),
                'target_seconds': 9.5,
                'external_seconds': 10.0,
            },
        },
    },
    'c2': {
        'stage_id': 'eval-2-stage-c2-l4-20261224-01',
        'conditions': {
            'c65_l4': {
                'candidate_a': ('eval1b_l4', '6.5s'),
                'candidate_b': ('frozen_candidate_c', '6.5s'),
                'target_seconds': 7.0,
                'external_seconds': 10.0,
            },
            'c90_l4': {
                'candidate_a': ('eval1b_l4', '9.0s'),
                'candidate_b': ('w0_s5', '9.0s'),
                'target_seconds': 9.5,
                'external_seconds': 10.0,
            },
        },
    },
}


def _digest(path: Path) -> str:
    """ファイル実bytesのSHA-256を返す。"""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _check_resources(root: Path) -> dict[str, Any]:
    """AC電源・空きメモリ・空きディスクを検証する。"""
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


def _emit(root: Path, stage_id: str, **state: object) -> None:
    """監視状態と履歴を原子的に保存する。"""
    row: dict[str, object] = {
        'experiment': stage_id,
        'pid': os.getpid(),
        'worker_cpu_seconds': process_time(),
        'utc': datetime.now(timezone.utc).isoformat(),
        **state,
    }
    replace_json(root / 'state.json', row)
    with (root / 'events.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')


def _prepare_frozen_candidate_c(root: Path) -> Path:
    """凍結Candidate-C ZIPを検証し、展開済み reversi.py のパスを返す。"""
    if _digest(_CANDIDATE_C_ZIP) != _CANDIDATE_C_SHA256:
        raise ValueError('frozen_candidate_c_zip_sha256_mismatch')
    runtime_root = Path('evaluation_results/eval-2-stage-c-runtime').resolve()
    frozen_dir = runtime_root / 'candidate-c-frozen'
    frozen_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(_CANDIDATE_C_ZIP) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            target = frozen_dir / member.filename
            expected = archive.read(member)
            if target.is_file():
                if target.read_bytes() != expected:
                    raise ValueError(f'frozen_file_tampered: {member.filename}')
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(expected)
    reversi_path = frozen_dir / 'reversi.py'
    if not reversi_path.is_file():
        raise ValueError('frozen_reversi_py_missing')
    return reversi_path


def _prepare_wrapper(root: Path, candidate: str, time_mode: str) -> Path:
    """候補AI起動用の薄いラッパースクリプトを生成する。"""
    if candidate == 'frozen_candidate_c':
        return _prepare_frozen_candidate_c(root)
    runtime_root = Path('evaluation_results/eval-2-stage-c-runtime').resolve()
    wrappers_dir = runtime_root / 'wrappers'
    wrappers_dir.mkdir(parents=True, exist_ok=True)
    safe_time = time_mode.replace('.', '')
    path = wrappers_dir / f'{candidate}_{safe_time}.py'
    content = (
        'from __future__ import annotations\n'
        'import sys\n'
        'from pathlib import Path\n\n'
        f'sys.path.insert(0, {str(_REPO_ROOT)!r})\n'
        'from tools.eval_2_stage_c_player import run_player\n\n'
        "if __name__ == '__main__':\n"
        f'    run_player({candidate!r}, {time_mode!r})\n'
    )
    if path.is_file():
        if path.read_text(encoding='utf-8') != content:
            raise ValueError(f'wrapper_tampered: {path.name}')
    else:
        path.write_text(content, encoding='utf-8')
    return path


def _load_openings() -> tuple[list[dict[str, Any]], str]:
    """development.jsonを検証し、20ペア分の開局を抽出する。"""
    if _digest(_OPENINGS_PATH) != _OPENINGS_SHA256:
        raise ValueError('development_openings_sha256_mismatch')
    pop = openings.load_population(_OPENINGS_PATH)
    selected, manifest = openings.select_entries(pop, _PAIR_COUNT, _OPENING_SEED)
    return [dict(entry) for entry in selected], str(manifest['selection_hash'])


def _summarize_step_log(path: Path) -> dict[str, Any]:
    """候補AIのステップログから深度・ノード・NPSを集計する。"""
    if not path.is_file():
        return {'moves': 0, 'depths': [], 'nodes': 0, 'leaves': 0, 'elapsed_ns': 0}
    depths: list[int] = []
    nodes = 0
    leaves = 0
    elapsed_ns = 0
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        depths.append(int(item['completed_depth']))
        nodes += int(item['nodes'])
        leaves += int(item['leaves'])
        elapsed_ns += int(item['elapsed_ns'])
    return {
        'moves': len(depths),
        'depths': depths,
        'nodes': nodes,
        'leaves': leaves,
        'elapsed_ns': elapsed_ns,
    }


def _play_one_game(
    script_a: Path,
    script_b: Path,
    *,
    leg: int,
    case: dict[str, Any],
    pair_id: str,
    seeds: dict[str, int],
) -> dict[str, Any]:
    """evaluation_context を使わず通常プロトコルで 1 局を対局する。"""
    colors = {'B': 'A', 'W': 'B'} if leg % 2 == 0 else {'B': 'B', 'W': 'A'}
    rows: tuple[str, ...] = referee.INITIAL_ROWS
    players: dict[str, Player] = {}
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
            label: {'launch_status': 'not_started', 'commands': [], 'exit_code': None}
            for label in ('A', 'B')
        },
    }
    try:
        for label, script in (('A', script_a), ('B', script_b)):
            players[label] = Player(
                script,
                seed=seeds[label],
                startup_timeout=5.0,
                command_timeout=1.0,
                genmove_timeout=10.0,
            )
        for om in case['moves']:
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
            game['players'][label] = {
                'launch_status': 'started',
                'commands': player.commands,
                'exit_code': ev.get('exit_code'),
            }
    return game


def _collect_pair(attempt: Path, task: dict[str, Any]) -> dict[str, Any]:
    """1開局ペア（先後交換2局）を実行して保存する。"""
    script_a = Path(str(task['script_a']))
    script_b = Path(str(task['script_b']))
    case = cast(dict[str, Any], task['case'])
    pair_idx = int(task['pair_index'])
    pair_id = str(task['pair_id'])
    cond_name = str(task['condition'])
    root = Path(str(task['root']))
    stage_id = str(task['stage_id'])

    games: list[dict[str, Any]] = []
    step_logs: list[dict[str, Any]] = []
    for leg in (0, 1):
        base_seed = _OPENING_SEED * 100 + pair_idx * 4 + leg * 2
        seeds = {'A': base_seed, 'B': base_seed + 1}
        step_path = attempt / f'step_leg{leg}_A.jsonl'
        prev_env = os.environ.get('EVAL2_STEP_LOG')
        os.environ['EVAL2_STEP_LOG'] = str(step_path)
        try:
            game = _play_one_game(
                script_a,
                script_b,
                leg=leg,
                case=case,
                pair_id=pair_id,
                seeds=seeds,
            )
        finally:
            if prev_env is None:
                os.environ.pop('EVAL2_STEP_LOG', None)
            else:
                os.environ['EVAL2_STEP_LOG'] = prev_env
        if game.get('game_status') != 'complete':
            raise RuntimeError(f'stage_c_game_incomplete: {game.get("error")}')
        games.append(game)
        step_logs.append(_summarize_step_log(step_path))

    payload = {
        'stage_id': stage_id,
        'condition': cond_name,
        'pair_index': pair_idx,
        'pair_id': pair_id,
        'case_id': case['case_id'],
        'games': games,
        'step_logs_a': step_logs,
    }
    replace_json(attempt / 'pair.json', payload)
    _emit(
        root,
        stage_id,
        stage='running',
        condition=cond_name,
        pair_index=pair_idx,
        pair_id=pair_id,
        completed_pairs=pair_idx + 1,
        total_pairs=_PAIR_COUNT,
        **_check_resources(root),
    )
    return payload


def _verify_pair(attempt: Path, task: dict[str, Any]) -> dict[str, Any]:
    """完了済みペアの記録を検証して返す。"""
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


def _run_stage(root: Path, stage_key: str, cond_filter: str | None) -> None:
    """指定Stage（c または c2）の対局を安全に実行する。"""
    root.mkdir(parents=True, exist_ok=True)
    spec = _STAGES[stage_key]
    stage_id = str(spec['stage_id'])
    entries, selection_hash = _load_openings()
    conditions = cast(dict[str, dict[str, Any]], spec['conditions'])

    for cond_name, cfg in conditions.items():
        if cond_filter is not None and cond_name != cond_filter:
            continue
        _check_resources(root)
        cand_a, time_a = cfg['candidate_a']
        cand_b, time_b = cfg['candidate_b']
        script_a = _prepare_wrapper(root, cand_a, time_a)
        script_b = _prepare_wrapper(root, cand_b, time_b)
        cond_dir = root / cond_name
        tasks: dict[str, dict[str, Any]] = {}
        for idx, case in enumerate(entries):
            key = f'{idx:02d}-p{idx:02d}'
            tasks[key] = {
                'root': str(root),
                'stage_id': stage_id,
                'condition': cond_name,
                'pair_index': idx,
                'pair_id': key,
                'case': case,
                'cand_a': cand_a,
                'time_a': time_a,
                'cand_b': cand_b,
                'time_b': time_b,
                'script_a': str(script_a),
                'script_b': str(script_b),
            }
        inputs = {
            'stage_id': stage_id,
            'condition': cond_name,
            'selection_hash': selection_hash,
            'openings_sha256': _OPENINGS_SHA256,
            'candidate_a': list(cfg['candidate_a']),
            'candidate_b': list(cfg['candidate_b']),
        }
        _emit(
            root,
            stage_id,
            stage='condition_started',
            condition=cond_name,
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

    _emit(root, stage_id, stage='review', condition=cond_filter or 'all')


def _analyze_condition(
    cond_dir: Path, target_seconds: float, external_seconds: float
) -> dict[str, Any]:
    """1条件分の完了ペアを集計する。"""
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
    b_wins = b_losses = b_draws = 0
    w_wins = w_losses = w_draws = 0
    pair_points: list[float] = []
    pair_margins: list[float] = []
    all_margins: list[float] = []
    illegal_moves = abnormal_exits = 0
    timeouts_target_a = timeouts_ext_a = 0
    timeouts_target_b = timeouts_ext_b = 0
    gen_secs_a: list[float] = []
    gen_secs_b: list[float] = []
    depths_a: list[int] = []
    total_nodes_a = 0
    total_search_ns_a = 0

    for rec in pair_records:
        p_pts: list[float] = []
        p_mgn: list[float] = []
        for g in rec['games']:
            games.append(g)
            if g.get('game_status') != 'complete' or g.get('protocol_status') != 'verified':
                abnormal_exits += 1
            if g.get('error') and 'illegal' in str(g['error']):
                illegal_moves += 1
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
                    b_wins += 1
                else:
                    w_wins += 1
            elif winner == 'B':
                losses += 1
                p_pts.append(0.0)
                if a_color == 'B':
                    b_losses += 1
                else:
                    w_losses += 1
            elif winner == 'draw':
                draws += 1
                p_pts.append(0.5)
                if a_color == 'B':
                    b_draws += 1
                else:
                    w_draws += 1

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

        for sl in rec.get('step_logs_a', []):
            depths_a.extend(int(d) for d in sl.get('depths', []))
            total_nodes_a += int(sl.get('nodes', 0))
            total_search_ns_a += int(sl.get('elapsed_ns', 0))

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
        'point_rate': sum(pair_points) / len(pair_points) if pair_points else None,
        'point_rate_ci95': [point_ci['lower'], point_ci['upper']] if point_ci else None,
        'mean_margin_stones': sum(all_margins) / len(all_margins) if all_margins else None,
        'margin_ci95': [margin_ci['lower'], margin_ci['upper']] if margin_ci else None,
        'black': {'wins': b_wins, 'losses': b_losses, 'draws': b_draws},
        'white': {'wins': w_wins, 'losses': w_losses, 'draws': w_draws},
        'safety': {
            'illegal_moves': illegal_moves,
            'abnormal_exits': abnormal_exits,
            'timeouts_over_target_a': timeouts_target_a,
            'timeouts_over_external_a': timeouts_ext_a,
            'timeouts_over_target_b': timeouts_target_b,
            'timeouts_over_external_b': timeouts_ext_b,
        },
        'timing_a': {
            'moves': len(gen_secs_a),
            'mean_genmove_s': sum(gen_secs_a) / len(gen_secs_a) if gen_secs_a else None,
            'max_genmove_s': max(gen_secs_a) if gen_secs_a else None,
            'mean_depth': sum(depths_a) / len(depths_a) if depths_a else None,
            'nps': total_nodes_a / (total_search_ns_a / 1e9) if total_search_ns_a > 0 else None,
        },
        'timing_b': {
            'moves': len(gen_secs_b),
            'mean_genmove_s': sum(gen_secs_b) / len(gen_secs_b) if gen_secs_b else None,
            'max_genmove_s': max(gen_secs_b) if gen_secs_b else None,
        },
    }


def _analyze(root: Path, stage_key: str) -> dict[str, Any]:
    """Stage C / C2 の全条件を集計する。"""
    spec = _STAGES[stage_key]
    out: dict[str, Any] = {'stage_id': spec['stage_id'], 'conditions': {}}
    for cond_name, cfg in cast(dict[str, dict[str, Any]], spec['conditions']).items():
        out['conditions'][cond_name] = _analyze_condition(
            root / cond_name,
            float(cfg['target_seconds']),
            float(cfg['external_seconds']),
        )
    return out


def main(argv: Sequence[str] | None = None) -> None:
    """launch / run / status / analyze を提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('launch', 'run', 'status', 'analyze'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('--stage', choices=('c', 'c2'), default='c')
    parser.add_argument('--condition', default=None)
    args = parser.parse_args(argv)
    root = args.directory.resolve()

    if args.action == 'analyze':
        print(json.dumps(_analyze(root, args.stage), ensure_ascii=False, indent=2))
        return

    if args.action == 'status':
        state_path = root / 'state.json'
        if not state_path.is_file():
            print(json.dumps({'status': 'not_started'}, ensure_ascii=False))
            return
        state = json.loads(state_path.read_bytes())
        pid = int(state['pid'])
        print(json.dumps({**state, 'alive': identity(pid) is not None}, ensure_ascii=False))
        return

    if args.action == 'launch':
        root.mkdir(parents=True, exist_ok=True)
        with lease(root / 'launch.lock'), lease(root / 'worker.lock'):
            state_path = root / 'state.json'
            if state_path.is_file():
                state = json.loads(state_path.read_bytes())
                pid = int(state['pid'])
                if identity(pid) is not None:
                    raise RuntimeError(f'stage_c_already_running: pid={pid}')
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            log_path = root / f'worker-{stamp}-{os.getpid()}.log'
            cmd = [
                sys.executable,
                '-B',
                '-m',
                'tools.eval_2_stage_c',
                'run',
                str(root),
                '--stage',
                args.stage,
            ]
            if args.condition:
                cmd.extend(['--condition', args.condition])
            handle = child(cmd, _REPO_ROOT, log_path, detached=True)
            info = {
                'stage_id': _STAGES[args.stage]['stage_id'],
                'pid': handle.pid,
                'identity': identity(handle.pid),
                'log_file': str(log_path),
                'utc': datetime.now(timezone.utc).isoformat(),
            }
            replace_json(root / 'pending.json', info)
            print(json.dumps(info, ensure_ascii=False))
        return

    root.mkdir(parents=True, exist_ok=True)
    for attempt in range(100):
        try:
            with lease(root / 'launch.lock'):
                break
        except Busy:
            if attempt == 99:
                raise
            sleep(0.05)

    with lease(root / 'worker.lock'):
        try:
            _run_stage(root, args.stage, args.condition)
        finally:
            replace_json(
                root / 'worker-exit.json',
                {
                    'experiment': _STAGES[args.stage]['stage_id'],
                    'pid': os.getpid(),
                    'utc': datetime.now(timezone.utc).isoformat(),
                },
            )


if __name__ == '__main__':
    main()
