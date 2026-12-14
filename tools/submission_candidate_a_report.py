"""Submission Candidate-Aの対局原証拠と候補選出を再計算する。"""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from statistics import fmean
from typing import TYPE_CHECKING

from harness import referee
from tools.experiment_environment import CPU_RATIO
from tools.manual_b_backend import Raw, sha

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from types import ModuleType
    from harness.contracts import _Game, _Inspection, _SourceReport
    from harness.openings import _OpeningEntry
    from harness.protocol import _CommandRecord


def _responses(game: _Game, role: str) -> list[float]:
    """通常着手・パス・終局のgenmove外部応答を同じ秒単位で取得する。"""
    return [
        float(command['seconds'])
        for command in game['players'].get(role, {}).get('commands', [])
        if command['command'].startswith('genmove ') and command['seconds'] is not None
    ]


def _search(
    attempt: Path,
    game: _Game,
    slot: str,
    arm: str,
) -> tuple[Iterator[Raw], Iterator[_CommandRecord]]:
    """MT/R6の既存診断ログを対局通信の通常着手と突き合わせる。"""
    commands = iter(c for c in game['players'][slot]['commands'] if c.get('phase') == 'normal_move')
    paths = sorted(attempt.glob(f'search-game-{game["leg"]}-{slot}-*.jsonl'))
    if arm == 'F':
        if paths:
            raise ValueError('unexpected private search trace for F')
        return iter(()), commands
    if len(paths) > 1:
        raise ValueError('multiple Depth diagnostic files for one leg and role')
    return iter(_records(paths)), commands


def _records(paths: Sequence[Path]) -> list[Raw]:
    """指定した対局のJSONL診断を取得順に復元する。"""
    return [json.loads(line) for path in paths for line in path.read_bytes().splitlines()]


def _leg(attempt: Path, job: Raw, opening: _OpeningEntry, game: _Game, depth: ModuleType) -> Raw:
    """独立審判で初期局面・合法手・着手後盤面・終局・得点を再生する。"""
    board = tuple(opening['board'])
    turn = opening['to_move']
    if (
        game['case_id'] != opening['case_id']
        or tuple(game['opening_start_board']) != board
        or game['opening_to_move'] != turn
    ):
        raise ValueError('opening position or side differs from registration')
    arms = {'A': job['a'], 'B': job['b']}
    streams = {role: _search(attempt, game, role, arm) for role, arm in arms.items()}
    moves = []
    for move in game['moves']:
        if move['color'] != turn or move['player'] != game['colors'][turn]:
            raise ValueError('side-to-move evidence differs')
        legal = referee.legal_moves(board, turn)
        other = 'W' if turn == 'B' else 'B'
        if move['position'] is None:
            if legal or not referee.legal_moves(board, other):
                raise ValueError('illegal pass')
        else:
            x, y = move['position']
            if (x, y) not in legal:
                raise ValueError('illegal move in saved pair')
            role = move['player']
            observations, commands = streams[role]
            command = next(commands, None)
            if (
                command is None
                or command['command'] != f'genmove {turn}'
                or command['response'] != [f'{x} {y}']
            ):
                raise ValueError('saved wire does not match move')
            if arms[role] != 'F':
                observed = next(observations, None)
                if observed is None:
                    raise ValueError('missing Depth search record')
                metrics = depth.assert_diagnostic(
                    observed, board, turn, (x, y), command, arms[role]
                )
                moves.append({**observed, **metrics, 'role': role, 'legal': len(legal)})
            board = referee.apply_move(board, turn, (x, y))
        if tuple(move['board']) != board:
            raise ValueError('saved position after move differs')
        turn = other
    if any(
        next(it, None) is not None
        for streams_for_role in streams.values()
        for it in streams_for_role
    ):
        raise ValueError('unmatched command or Depth diagnostic')
    outcome = referee.result(board)
    if outcome == 'NG' or game['result'] != outcome or tuple(game['final_board']) != board:
        raise ValueError('terminal result differs from referee')
    color = 'B' if game['colors']['B'] == 'A' else 'W'
    margin = sum(row.count(color) - row.count('W' if color == 'B' else 'B') for row in board)
    point = (1 + (margin > 0) - (margin < 0)) / 2
    if game['score_a'] != point:
        raise ValueError('saved score differs from terminal board')
    return {'a_color': color, 'point': point, 'margin': margin, 'moves': moves, 'leg': game['leg']}


def pair_result(
    attempt: Path,
    job: Raw,
    opening: _OpeningEntry,
    report: _SourceReport,
    inspection: _Inspection,
    wall: float,
    depth: ModuleType,
) -> Raw:
    """対戦失敗を勝敗に換算せず、全局の応答・異常と正常ペア成績を残す。"""
    faults = list(inspection['integrity_errors'])
    if inspection['gameplay']['status'] != 'verified':
        faults.append('gameplay_not_verified')
    if inspection['coverage']['status'] != 'verified':
        faults.append('coverage_not_verified')
    errors = []
    legs = []
    responses: dict[str, list[float]] = {'A': [], 'B': []}
    for game in report['games']:
        if game['case_id'] != opening['case_id']:
            raise ValueError('pair case identity differs')
        for role in ('A', 'B'):
            responses[role].extend(_responses(game, role))
        bad_exit = {
            r: p.get('exit_code')
            for r, p in game['players'].items()
            if p.get('exit_code') not in (0, None)
        }
        if (
            game['game_status'] != 'complete'
            or game['protocol_status'] != 'verified'
            or game['error']
            or bad_exit
        ):
            errors.append(
                {
                    'leg': game['leg'],
                    'game_status': game['game_status'],
                    'protocol': game['protocol_status'],
                    'error': game['error'],
                    'abnormal_exit_codes': bad_exit,
                }
            )
        else:
            legs.append(_leg(attempt, job, opening, game, depth))
    if errors:
        faults.append('game_protocol_or_exit_failure')
    if (
        len(legs) != 2
        or [leg['leg'] for leg in legs] != [0, 1]
        or {leg['a_color'] for leg in legs} != {'B', 'W'}
    ):
        faults.append('complete_color_pair_required')
    rss = json.loads((attempt / 'rss.json').read_bytes())
    good_rss = [row for row in rss if row['rss'] is not None]
    return {
        'status': 'diagnostic' if faults else 'eligible',
        'faults': faults,
        'errors': errors,
        'job': {**job, 'opening': {'case': opening['case_id']}},
        'legs': legs,
        'rss': good_rss,
        'rss_unavailable': len(rss) - len(good_rss),
        'wall_s': wall,
        'responses': responses,
        'over7': sum(s > 7 for values in responses.values() for s in values),
        'report_sha256': sha(attempt / 'report.json'),
        'attempt': attempt.name,
    }


def _search_stats(depth: ModuleType, rows: list[Raw], role: str, arm: str) -> Raw:
    """凍結Fの取得不能値とMT/R6の実計測を区別する。"""
    responses = [n for row in rows for n in row['responses'][role]]
    external: Raw = {'genmove_external_s': depth.quantiles(responses)}
    if arm == 'F':
        return {**external, 'internal': None, 'reason': 'frozen_submission_has_no_search_trace'}
    moves = [m for row in rows for leg in row['legs'] for m in leg['moves'] if m['role'] == role]
    stats: Raw = depth.depth_stats(moves)
    by_iteration: dict[str, list[float]] = {}
    for move in moves:
        for iteration in move['iterations']:
            by_iteration.setdefault(str(iteration['depth']), []).append(
                iteration['elapsed_ns'] / 1e9
            )
    stats['iteration_s'] = {name: depth.quantiles(values) for name, values in by_iteration.items()}
    stats['below_d6_count'] = sum(m['completed_depth'] < 6 for m in moves) if arm == 'R6' else None
    stats['early_stops'] = sum(
        m['stop_reason'] in ('new_depth_deadline', 'time_limit') for m in moves
    )
    stats['leaf_time_in_match'] = None
    return {**external, 'internal': stats}


def _failure_label(error: Raw) -> str:
    """個々の異常を外部期限・通信・終了の区分に対応づける。"""
    detail = error['error'] or {}
    kind = detail.get('kind', 'abnormal_exit' if error['abnormal_exit_codes'] else 'protocol')
    if kind != 'timeout':
        return str(kind)
    command = detail.get('command') or ''
    diagnostics = detail.get('diagnostics') or {}
    if command == 'name' and diagnostics.get('startup_end_ns') is None:
        return 'startup_timeout'
    if command.startswith('genmove '):
        return 'genmove_timeout'
    return 'routine_timeout'


def _metrics(depth: ModuleType, rows: list[Raw], arms: tuple[str, str]) -> Raw:
    """Depthの集計器を使い、開発用ペアを標本単位として集計する。"""
    valid = [row for row in rows if row['status'] == 'eligible']
    raw: Raw = depth.group_stats(valid)
    raw.update(
        scheduled_pairs=len(rows),
        attempted_games=sum(len(r['legs']) + len(r['errors']) for r in rows),
        over7=sum(r['over7'] for r in rows),
        faults=[item for r in rows for item in r['faults']],
        errors=[{'key': r['job']['key'], **e} for r in rows for e in r['errors']],
        roles={
            role: _search_stats(depth, rows, role, arm)
            for role, arm in zip(('A', 'B'), arms, strict=True)
        },
        margin_distribution=dict(Counter(str(leg['margin']) for r in valid for leg in r['legs'])),
        unavailable_rss=sum(r['rss_unavailable'] for r in rows),
        failure_counts=dict(Counter(_failure_label(e) for r in rows for e in r['errors'])),
    )
    return raw


def _conditions(rows: list[Raw]) -> tuple[dict[str, list[Raw]], Counter[str]]:
    """ペア内の環境変動を棋譜から切り離し、性能比較の電源層を決める。"""
    grouped: dict[str, list[Raw]] = {}
    blockers: Counter[str] = Counter()
    for row in rows:
        facts = row['environment']
        if facts['blockers']:
            blockers.update(facts['blockers'])
        else:
            grouped.setdefault(facts['stratum'], []).append(row)
    return grouped, blockers


def _stratum(depth: ModuleType, rows: list[Raw], arms: tuple[str, str]) -> Raw:
    """安定電源層内のCPU変動と対局・性能を計算する。"""
    cpu = [r['environment'][key]['cpu_median_ns'] for r in rows for key in ('before', 'after')]
    load = [r['environment']['cpu_load'] for r in rows]
    ratio = max(cpu) / min(cpu)
    return {
        'cpu_ratio': ratio,
        'cpu_stable': ratio <= CPU_RATIO,
        'load': [min(load), max(load)],
        'metrics': _metrics(depth, rows, arms),
    }


def select_candidate(series: dict[str, Raw], production_complete: bool) -> Raw:
    """登録条件を満たす構成だけを比較し、全同点と得点方向の不一致を明示する。"""
    if not production_complete:
        return {'status': 'pending', 'advancers': [], 'first': None}

    def qualifies(row: Raw) -> bool:
        """24局の適格性・安全と55%境界を確認する。"""
        score = row.get('point_rate')
        margin = row.get('mean_margin')
        return bool(
            row['advance_eligible']
            and score is not None
            and score >= 0.55
            and margin is not None
            and margin > 0
        )

    left, right, direct = (series[name] for name in ('S1', 'S2', 'S3'))
    eligible = [arm for arm, row in (('MT', left), ('R6', right)) if qualifies(row)]
    if not eligible:
        return {'status': 'keep_frozen', 'advancers': [], 'first': 'F'}
    if len(eligible) == 1:
        return {'status': 'one_advances', 'advancers': eligible, 'first': eligible[0]}
    left_point, right_point = left['point_rate'], right['point_rate']
    direct_point = direct['point_rate'] if direct['advance_eligible'] else None
    f_direction = (left_point > right_point) - (left_point < right_point)
    direct_direction = None if direct_point is None else (direct_point > 0.5) - (direct_point < 0.5)
    if direct_point is None and f_direction == 0:
        return {'status': 'review_direct_comparison', 'advancers': eligible, 'first': None}
    if direct_direction is None:
        direct_direction = 0
    margin_f = (left['mean_margin'] > right['mean_margin']) - (
        left['mean_margin'] < right['mean_margin']
    )
    margin_direct = direct['mean_margin'] if direct['advance_eligible'] else 0
    direct_margin_direction = (margin_direct > 0) - (margin_direct < 0)
    conflict = (f_direction or margin_f) * (direct_direction or direct_margin_direction) < 0
    directions = (f_direction, direct_direction, margin_f, direct_margin_direction)
    direction = next((value for value in directions if value), 0)
    winner = 'MT' if direction > 0 else 'R6' if direction < 0 else None
    return {
        'status': 'two_advance' if winner else 'tie_for_review',
        'advancers': eligible,
        'first': winner,
        'head_to_head_conflict': conflict,
    }


def summarize(
    rows: dict[str, Raw], jobs: dict[str, Raw], mode: str, seed: int, depth: ModuleType
) -> Raw:
    """原証拠から決定的な比較集計を作り、Smokeでは選出を確定しない。"""
    arm_pairs = {'S1': ('MT', 'F'), 'S2': ('R6', 'F'), 'S3': ('MT', 'R6')}
    series = {}
    from unittest.mock import patch

    with (
        patch.object(depth, 'SEED', {'bootstrap': seed}),
        patch.object(
            depth,
            'REGISTER',
            {'bootstrap': {'iterations': 20_000}},
        ),
    ):
        for name, arms in arm_pairs.items():
            group = [row for key, row in rows.items() if jobs[key]['comparison'] == name]
            result = _metrics(depth, group, arms)
            strata, blockers = _conditions(group)
            result['power_strata'] = {
                stratum: _stratum(depth, items, arms) for stratum, items in sorted(strata.items())
            }
            result['performance_blockers'] = dict(sorted(blockers.items()))
            result['stable_pair_sensitivity'] = _metrics(
                depth,
                [r for group in strata.values() for r in group],
                arms,
            )
            eligible = (
                result['pairs'] == 12
                and result['games'] == 24
                and not result['faults']
                and result['over7'] == 0
            )
            result['advance_eligible'] = bool(eligible and not blockers)
            result['pair_wall_mean_s'] = fmean(r['wall_s'] for r in group) if group else None
            series[name] = result
    complete = len(rows) == len(jobs)
    return {
        'mode': mode,
        'qualification': 'descriptive',
        'planned_pairs': len(jobs),
        'recorded_pairs': len(rows),
        'comparisons': series,
        'pair_records': [
            {
                'key': k,
                'attempt': row['attempt'],
                'report_sha256': row['report_sha256'],
                'wall_s': row['wall_s'],
                'status': row['status'],
                'environment': row['environment'],
            }
            for k, row in rows.items()
        ],
        'decision': select_candidate(series, mode == 'production' and complete),
    }
