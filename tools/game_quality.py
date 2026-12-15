"""保存棋譜を独立refereeとManual W0で事後解析する。"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
import hashlib
import json
import math
from pathlib import Path
import random
import statistics
import time
from typing import TYPE_CHECKING, Any, cast

from harness import contracts, openings, referee
from tools import search_quality as sq
from tools.development_pairs import _lease
from tools.phase7_longrun_os import replace_json

if TYPE_CHECKING:
    from harness.contracts import _Game

ROOT = Path(__file__).resolve().parents[1]
THRESHOLDS = (0.14, 0.17, 0.20)
BLUNDER = 0.05


def profile(depth: int, exact: bool) -> dict[str, object]:
    """使用する探索条件・判定閾値と実装の指紋を固定する。"""
    return {
        'version': 1,
        'id': f'gq-w0-d{depth}' + ('-exact6' if exact else ''),
        'depth': depth,
        'exact_max_empties': 6 if exact else None,
        'weights': [100, 32, 5, -6, 25, -35, -12, 0],
        'evaluation': 'manual-mobility',
        'root': 'independent_full_window',
        'thresholds': THRESHOLDS,
        'lead_band': 2,
        'blunder': BLUNDER,
        'persistence': 2,
        'source_sha256': {
            file: sq._source_sha(ROOT / file)
            for file in (
                'tools/game_quality.py',
                'tools/search_quality.py',
                'harness/referee.py',
                'reversi_player/timed_search.py',
                'reversi_player/ai_engine.py',
                'reversi_player/bitboard.py',
                'reversi_player/manual_evaluation.py',
            )
        },
    }


def replay(game: dict[str, Any]) -> Iterator[tuple[tuple[str, ...], str, dict[str, Any]]]:
    """開始局面から再生し、正式ハーネスと同じ規則で証拠を照合する。"""
    if not contracts._replay_game(cast('_Game', game), None):
        raise ValueError('invalid_saved_game')
    colors = game['colors']
    if set(colors) != {'B', 'W'} or set(colors.values()) != {'A', 'B'}:
        raise ValueError('invalid_colors')
    board = tuple(game['opening_start_board'])
    turn = game['opening_to_move']
    for move in game['moves']:
        if referee.result(board) != 'NG':
            raise ValueError('move_after_terminal')
        yield board, turn, move
        board = tuple(move['board'])
        turn = sq._other(turn)
    if referee.result(board) != game['result'] or game['result'] not in ('B', 'W', 'D'):
        raise ValueError('invalid_final_result')


def band(value: float | None, thresholds: Sequence[float] = THRESHOLDS) -> int | None:
    """黒番視点のW0値を、対称な7段階へ分類する。"""
    if value is None:
        return None
    return (1 if value >= 0 else -1) * sum(abs(value) >= threshold for threshold in thresholds)


def events(
    positions: list[dict[str, Any]], thresholds: Sequence[float] = THRESHOLDS
) -> list[dict[str, Any]]:
    """優勢の成立を二局面で確認し、逆転の発生と確認を記録する。"""
    found: list[dict[str, Any]] = []
    stable = pending = length = last_leader = 0
    first = 0
    known = False
    for row in positions:
        ply = row['ply']
        for name in row['decision_events']:
            found.append(
                {
                    'kind': name,
                    'ply': ply,
                    'confirmed_ply': ply,
                    'certainty': 'exact' if name in ('missed_win', 'missed_draw') else 'estimate',
                    'color': row['turn'],
                }
            )
        value = band(row['black_value'], thresholds)
        if value is None:
            stable = pending = length = last_leader = 0
            known = False
            continue
        side = 1 if value >= 2 else -1 if value <= -2 else 0
        if side != pending:
            pending, length, first = side, 0, ply
        length += 1
        if length != 2:
            continue
        if known and stable == side:
            continue
        changes = []
        if known and stable:
            changes.extend([('lead_lost', stable), ('recovery', -stable)])
        if side:
            changes.append(('advantage_gained', side))
            if last_leader == -side:
                changes.append(('reversal', side))
            last_leader = side
        for kind, actor in changes:
            found.append(
                {
                    'kind': kind,
                    'ply': first,
                    'confirmed_ply': ply,
                    'certainty': 'estimate',
                    'color': 'B' if actor > 0 else 'W',
                }
            )
        stable, known = side, True
    return found


def analyze_game(game: dict[str, Any], depth: int, exact: bool) -> dict[str, Any]:
    """合法手ごとの全窓値と実着手を照合し、対局の補助評価を返す。"""
    rows = []
    started = time.perf_counter()
    for ply, (board, turn, played) in enumerate(replay(game), start=len(game['opening_moves']) + 1):
        legal = referee.legal_moves(board, turn)
        selected = sq._coord(played['position'])
        refs = sq.fixed_root_values(board, turn, max_depth=depth) if legal else []
        values = sq._depth_values(list(refs), depth)
        best = max(values.values()) if len(values) == len(legal) and values else None
        move_value = values.get(selected) if selected is not None else None
        regret = best - move_value if best is not None and move_value is not None else None
        # 終局ボーナスを含む探索値は形勢のW0尺度から外す。
        heuristic = best is not None and all(abs(value) < 1000 for value in values.values())
        black_value = (best if turn == 'B' else -best) if heuristic and best is not None else None
        ordered = sorted(values.values(), reverse=True)
        gap = ordered[0] - ordered[1] if best is not None and len(ordered) >= 2 else None
        names = []
        if heuristic and regret is not None and regret >= BLUNDER:
            names.append('blunder')
        if heuristic and gap is not None and ordered[0] - ordered[-1] >= BLUNDER:
            names.append('critical_decision')
        best_moves = sorted(key for key, value in values.items() if value == best)
        shallow = sq._depth_values(list(refs), 2) if depth > 2 else {}
        if (
            best_moves
            and len(shallow) == len(legal)
            and all(
                sum(value > shallow[key] for value in shallow.values()) >= 3 for key in best_moves
            )
        ):
            names.append('hidden_best')
        empties = sum(row.count('E') for row in board)
        proven = None
        exact_status = 'not_requested'
        if exact and empties <= 6:
            try:
                candidate = sq.exact_endgame(board, turn, max_empties=6)
                exact_status = 'unconfirmed'
                if sq._bitboard_oracle(board, turn) == (
                    candidate['move_values'],
                    candidate['margin'],
                ):
                    proven = candidate
                    exact_status = 'verified'
            except sq.ExactSearchLimit:
                exact_status = 'partial'
        margin = proven['move_values'].get(selected) if proven and selected is not None else None
        loss = sq.wdl_loss(proven['margin'], margin) if proven and margin is not None else None
        if loss:
            names.append('missed_draw' if loss == 'draw_to_loss' else 'missed_win')
        if proven and sum(value > 0 for value in proven['move_values'].values()) == 1:
            names.append('unique_win')
        rows.append(
            {
                'ply': ply,
                'board': board,
                'turn': turn,
                'player': played['player'],
                'empties': empties,
                'phase': 'early' if empties >= 44 else 'end' if empties <= 16 else 'middle',
                'legal': legal,
                'selected': selected,
                'depth': depth,
                'values': values,
                'status': 'pass' if not legal else 'partial' if best is None else 'estimate',
                'decision': 'pass' if not legal else 'forced' if len(legal) == 1 else 'choice',
                'scale': 'w0'
                if heuristic
                else 'terminal_bonus_or_mixed'
                if best is not None
                else None,
                'best_moves': best_moves,
                'best_value': best,
                'selected_value': move_value,
                'regret': regret,
                'best_gap': gap,
                'safe_moves': sum(best - value < BLUNDER for value in values.values())
                if heuristic and best is not None
                else None,
                'black_value': black_value,
                'band': band(black_value),
                'exact': proven,
                'exact_status': exact_status,
                'exact_selected_margin': margin,
                'wdl_loss': loss,
                'decision_events': names,
            }
        )
    return {
        'index': game['index'],
        'case_id': game.get('case_id'),
        'colors': game['colors'],
        'result': game['result'],
        'game_sha256': contracts.digest(game),
        'seconds': time.perf_counter() - started,
        'positions': rows,
        'events': events(rows),
    }


def rate(count: int, total: int) -> dict[str, object]:
    """分子と分母を保存し、空集合の率を欠測にする。"""
    return {'count': count, 'denominator': total, 'rate': count / total if total else None}


def distribution(values: list[float]) -> dict[str, object]:
    """連続値を件数・平均・分位点で要約する。"""
    values = sorted(values)
    result: dict[str, object] = {'count': len(values)}
    for key, q in (('p90', 0.90), ('p95', 0.95), ('max', 1.0)):
        result[key] = values[math.ceil(q * len(values)) - 1] if values else None
    return {
        **result,
        'mean': statistics.mean(values) if values else None,
        'median': statistics.median(values) if values else None,
    }


def move_summary(rows: list[dict[str, Any]]) -> dict[str, object]:
    """着手品質を尺度別および強制着手の有無で集計する。"""
    output: dict[str, object] = {
        'positions': len(rows),
        'coverage': dict(Counter(row['status'] for row in rows)),
        'events': dict(Counter(name for row in rows for name in row['decision_events'])),
    }
    for subset, moves in (
        ('all', rows),
        ('choices', [row for row in rows if row['decision'] == 'choice']),
    ):
        assessed = [row for row in moves if row['status'] == 'estimate']
        w0 = [row for row in assessed if row['scale'] == 'w0']
        valid_exact = [row for row in moves if row['exact_selected_margin'] is not None]
        data = {
            'best_move': rate(sum(row['regret'] == 0 for row in assessed), len(assessed)),
            'blunder': rate(sum('blunder' in row['decision_events'] for row in w0), len(w0)),
            'gap_w0': distribution([row['best_gap'] for row in w0 if row['best_gap'] is not None]),
            'safe_moves_w0': distribution([row['safe_moves'] for row in w0]),
            'regret_w0': distribution([row['regret'] for row in w0]),
            'regret_terminal_bonus_or_mixed': distribution(
                [row['regret'] for row in assessed if row['scale'] != 'w0']
            ),
        }
        win_eligible = [row for row in valid_exact if row['exact']['margin'] > 0]
        draw_eligible = [row for row in valid_exact if row['exact']['margin'] == 0]
        for key, eligible in (('missed_win', win_eligible), ('missed_draw', draw_eligible)):
            data[key] = rate(sum(key in row['decision_events'] for row in eligible), len(eligible))
        output[subset] = data
    return output


def game_side(game: dict[str, Any], color: str) -> dict[str, Any]:
    """ある側の優勢・回復と勝敗の分母を一局単位で得る。"""
    positions = game['positions']
    marks = [e for e in game['events'] if e['color'] == color]
    lead = next((e['ply'] for e in marks if e['kind'] == 'advantage_gained'), None)
    # 相手の優勢成立を自分の劣勢到達とする。
    behind = next(
        (
            e['ply']
            for e in game['events']
            if e['color'] != color and e['kind'] == 'advantage_gained'
        ),
        None,
    )
    assessed = [r for r in positions if r['band'] is not None]
    sign = 1 if color == 'B' else -1
    return {
        'lead': lead,
        'behind': behind,
        'win': game['result'] == color,
        'maintained': lead is not None
        and not any(e['kind'] == 'lead_lost' for e in marks)
        and all(r['band'] is not None for r in positions if r['ply'] >= lead),
        'recovered': behind is not None
        and any(e['kind'] == 'recovery' and e['ply'] >= behind for e in marks),
        'reversals': sum(e['kind'] == 'reversal' for e in marks),
        'advantage_positions': sum(r['band'] * sign >= 2 for r in assessed),
        'rated_positions': len(assessed),
    }


def summarize(games: list[dict[str, Any]]) -> dict[str, object]:
    """集計単位を保ち、対局・AI・色・相手・盤面段階を要約する。"""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    sides: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for game in games:
        for row in game['positions']:
            color = row['turn']
            player = row['player']
            opponent = game['colors'][sq._other(color)]
            for key in (
                'campaign',
                f'ai:{player}',
                f'ai:{player}:{color}:vs:{opponent}',
                f'phase:{row["phase"]}',
                f'ai:{player}:phase:{row["phase"]}',
                f'game:{game["index"]}',
            ):
                groups[key].append(row)
        for color, player in game['colors'].items():
            item = game_side(game, color)
            sides[player].append(item)
            sides[f'{player}:{color}'].append(item)
    game_metrics = {}
    for key, rows in sides.items():
        leading = [row for row in rows if row['lead'] is not None]
        behind = [row for row in rows if row['behind'] is not None]
        game_metrics[key] = {
            'games': len(rows),
            'advantage_reached': rate(len(leading), len(rows)),
            'first_advantage_ply': distribution([row['lead'] for row in leading]),
            'win_after_advantage': rate(sum(row['win'] for row in leading), len(leading)),
            'advantage_maintained': rate(sum(row['maintained'] for row in leading), len(leading)),
            'win_after_disadvantage': rate(sum(row['win'] for row in behind), len(behind)),
            'recovery': rate(sum(row['recovered'] for row in behind), len(behind)),
            'reversal_win': rate(
                sum(row['win'] and row['reversals'] > 0 for row in behind), len(behind)
            ),
            'mean_reversals': statistics.mean(row['reversals'] for row in rows),
            'advantage_occupancy': rate(
                sum(row['advantage_positions'] for row in rows),
                sum(row['rated_positions'] for row in rows),
            ),
        }
    return {
        'games': len(games),
        'moves': {key: move_summary(rows) for key, rows in groups.items()},
        'sides': game_metrics,
    }


def collect(source: Path, output: Path, depth: int, exact: bool, resume: bool) -> dict[str, object]:
    """原証拠を保全し、対局単位の封印を照合しながら実行する。"""
    raw = source.read_bytes()
    report = json.loads(raw)
    if (
        report.get('report_state', 'complete') != 'complete'
        or report.get('report_kind') != 'evaluation'
    ):
        raise ValueError('evaluation_not_finished')
    chosen = profile(depth, exact)
    identity = {
        'source_sha256': hashlib.sha256(raw).hexdigest(),
        'profile_sha256': contracts.digest(chosen),
        'run_id': report['run_id'],
    }
    conditions = report.get('conditions', {})
    evidence = report.get('evidence', {}).get('population', {})
    role = (
        'protected'
        if conditions.get('evaluation_profile') in ('confirmatory', 'confirmatory-time')
        else 'unknown'
    )
    population = source.parent / 'opening-population.json'
    if (
        role != 'protected'
        and population.is_file()
        and hashlib.sha256(population.read_bytes()).hexdigest() == evidence.get('sha256')
    ):
        registered = openings.load_population(population)
        if registered['purpose'] != 'development':
            role = 'protected'
        else:
            entries = {entry['case_id']: entry for entry in registered['entries']}
            if all(
                game.get('case_id') in entries
                and contracts._replay_game(game, entries[game['case_id']])
                for game in report['games']
            ):
                role = 'development'
    completed: list[dict[str, Any]] = []
    errors: list[dict[str, object]] = []
    state = output / 'state.json'
    output.mkdir(parents=True, exist_ok=True)
    with _lease(output / 'campaign.lock'):
        if state.exists() != resume:
            raise ValueError('use_analyze_for_new_output_or_resume_for_existing')
        if resume and sq._read_json(state)['identity'] != identity:
            raise ValueError('resume_identity_mismatch')
        replace_json(output / 'profile.json', chosen)
        games = report['games']
        game_ids = [game['index'] for game in games]
        if any(type(index) is not int or index < 0 for index in game_ids) or len(
            set(game_ids)
        ) != len(games):
            raise ValueError('invalid_game_ids')

        def checkpoint(status: str) -> None:
            replace_json(
                state,
                {
                    'identity': identity,
                    'dataset_role': role,
                    'status': status,
                    'scheduled': len(games),
                    'completed': len(completed),
                    'errors': errors,
                },
            )

        checkpoint('running')
        try:
            for game in games:
                index = game['index']
                if game['game_status'] != 'complete' or game['protocol_status'] != 'verified':
                    errors.append({'index': index, 'reason': 'unqualified_game'})
                    continue
                path = output / f'game-{index}.json'
                game_hash = contracts.digest(game)
                if path.exists():
                    receipt = json.loads(path.read_bytes())
                    row = receipt['row']
                    if (
                        receipt['identity'] != identity
                        or row['game_sha256'] != game_hash
                        or row['index'] != index
                        or receipt['sha256'] != contracts.digest(row)
                    ):
                        raise ValueError('invalid_game_receipt')
                else:
                    try:
                        row = analyze_game(game, depth, exact)
                    except (ValueError, KeyError, TypeError, RuntimeError) as error:
                        errors.append({'index': index, 'reason': str(error)})
                        continue
                    replace_json(
                        path, {'identity': identity, 'sha256': contracts.digest(row), 'row': row}
                    )
                completed.append(row)
                checkpoint('running')
        except (KeyboardInterrupt, Exception):
            checkpoint('interrupted')
            raise
        summary = {
            'identity': identity,
            'dataset_role': role,
            'scheduled': len(games),
            'analysis_seconds': sum(g['seconds'] for g in completed),
            'errors': errors,
            **summarize(completed),
        }
        replace_json(output / 'summary.json', summary)
        checkpoint('partial' if errors else 'complete')
        return summary


def export(output: Path, destination: Path, sample: int, seed: int, blocked: set[str]) -> int:
    """由来確認済みの開発局だけから、監査済み候補を抽出する。"""
    state = sq._read_json(output / 'state.json')
    if state.get('dataset_role') != 'development' or state.get('status') != 'complete':
        raise ValueError('export_requires_complete_verified_development')
    ordinary: list[dict[str, Any]] = []
    important: list[dict[str, Any]] = []
    for path in sorted(output.glob('game-*.json')):
        receipt = json.loads(path.read_bytes())
        game = receipt['row']
        if receipt['identity'] != state['identity'] or receipt['sha256'] != contracts.digest(game):
            raise ValueError('invalid_export_receipt')
        flags: dict[int, list[str]] = defaultdict(list)
        for event in game['events']:
            flags[event['ply']].append(event['kind'])
        for row in game['positions']:
            if row['status'] != 'estimate':
                continue
            orbit = openings.orbit_id(tuple(row['board']), row['turn'])
            if orbit in blocked:
                continue
            blocked.add(orbit)
            labels = sorted(set(flags[row['ply']] + row['decision_events']) - {'advantage_gained'})
            item = {
                'dataset_role': 'development',
                'identity': state['identity'],
                'game_sha256': game['game_sha256'],
                'case_id': game['case_id'],
                'orbit_id': orbit,
                'features': {'board': row['board'], 'turn': row['turn'], 'legal': row['legal']},
                'targets': {
                    'reference': row['values'],
                    'exact': row['exact'],
                    'result': game['result'],
                    'selected': row['selected'],
                    'events': labels,
                },
                'ply': row['ply'],
                'selection': 'important' if labels else 'random',
            }
            (important if labels else ordinary).append(item)
    selected = important + random.Random(seed).sample(ordinary, min(sample, len(ordinary)))
    with destination.open('x', encoding='utf-8') as stream:
        for item in selected:
            stream.write(contracts.canonical_json(item) + '\n')
    return len(selected)


def main(argv: list[str] | None = None) -> int:
    """保存棋譜の解析・再開・照会・exportを提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('analyze', 'resume', 'status', 'summary', 'export'):
        command = commands.add_parser(name)
        command.add_argument('--output', type=Path, required=True)
        if name in ('analyze', 'resume'):
            command.add_argument('--source', type=Path, required=True)
            command.add_argument('--depth', type=int, choices=(2, 4, 6, 8), default=4)
            command.add_argument('--exact', action='store_true')
        if name == 'export':
            command.add_argument('--destination', type=Path, required=True)
            command.add_argument(
                '--protected-population', type=Path, action='append', required=True
            )
            command.add_argument('--sample', type=int, default=16)
            command.add_argument('--seed', type=int, default=20261215)
    args = parser.parse_args(argv)
    if args.command in ('analyze', 'resume'):
        result = collect(args.source, args.output, args.depth, args.exact, args.command == 'resume')
        print(
            json.dumps(
                {key: result[key] for key in ('games', 'scheduled', 'analysis_seconds', 'errors')}
            )
        )
    elif args.command == 'export':
        if args.sample < 0:
            parser.error('sample must be nonnegative')
        blocked = {
            entry['orbit_id']
            for path in args.protected_population
            for entry in openings.load_population(path)['entries']
        }
        blocked.update(
            row['orbit_id']
            for row in openings.load_population(ROOT / 'benchmark_sets/phase0/held_out.json')[
                'entries'
            ]
        )
        fixed = ROOT / 'benchmark_sets/search_quality/20261215-01/held_out.json'
        blocked.update(
            openings.orbit_id(tuple(row['board']), row['to_move'])
            for row in json.loads(fixed.read_bytes())['positions']
        )
        print(export(args.output, args.destination, args.sample, args.seed, blocked))
    else:
        filename = 'state.json' if args.command == 'status' else 'summary.json'
        print((args.output / filename).read_text(encoding='utf-8'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
