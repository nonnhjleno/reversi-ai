"""Search Qualityの固定局面を保存済み研究・教師データと照合する。"""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import file_digest
import json
from pathlib import Path
import random
from typing import Any

from harness import openings, referee
from reversi_player.bitboard import BitPosition
from tools.phase11_data import RECORD, canonical
from tools.search_quality import _load_population, _other, _position_from_record


def digest(path: Path) -> str:
    """元ファイルのSHA-256を計算する。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def key(rows: tuple[str, ...], turn: str) -> tuple[int, int]:
    """手番視点のD4キーを返す。"""
    pos = BitPosition.from_rows(rows)
    return canonical(pos.black, pos.white) if turn == 'B' else canonical(pos.white, pos.black)


def board_entries(value: Any) -> Any:
    """保存済み盤面と64桁のorbit台帳を列挙する。"""
    if isinstance(value, dict):
        board = value.get('board', value.get('rows'))
        turn = value.get('to_move', value.get('color', value.get('turn')))
        if (
            isinstance(board, list)
            and len(board) == 8
            and all(isinstance(x, str) and len(x) == 8 and set(x) <= set('BWE') for x in board)
            and turn in ('B', 'W')
        ):
            yield tuple(board), turn
        for attr in ('orbit_id', 'orbit'):
            item = value.get(attr)
            if isinstance(item, str) and len(item) == 64:
                yield item
        for item in value.values():
            if isinstance(item, (dict, list)):
                yield from board_entries(item)
    elif isinstance(value, list):
        for item in value:
            yield from board_entries(item)


def replay(moves: Any, expanded: set[tuple[int, int]], strata: set[int]) -> bool:
    """棋譜を再生し、対象の石数で対称・手番等価性を照合する。"""
    pos = BitPosition.from_rows(referee.INITIAL_ROWS)
    turn = 'B'
    occupied = 4
    for move in moves:
        if move is not None and move not in (64, [-1, -1]):
            coordinate = (move % 8, move // 8) if isinstance(move, int) else tuple(move)
            pos = pos.play(turn, coordinate)
            occupied += 1
        turn = _other(turn)
        if occupied in strata:
            pair = (pos.black, pos.white) if turn == 'B' else (pos.white, pos.black)
            if pair in expanded:
                return True
    return False


def audit(root: Path, workspace: Path) -> dict[str, object]:
    """原本の指紋、重複検査の範囲、照合件数を保存用にまとめる。"""
    registered = [
        record
        for split in ('development', 'held_out')
        for record in _load_population(root / f'{split}.json', split)
    ]
    if len(registered) != 96:
        raise ValueError('expected_96_positions')
    candidates = {key(*_position_from_record(record)) for record in registered}
    if len(candidates) != len(registered):
        raise ValueError('duplicate_registered_orbit')
    expanded = set()
    orbit_ids = set()
    strata = set()
    for record in registered:
        board, turn = _position_from_record(record)
        strata.add(sum(8 - row.count('E') for row in board))
        orbit_ids.add(openings.orbit_id(board, turn))
        for symmetric in openings._transforms(board):
            pos = BitPosition.from_rows(symmetric)
            expanded.add((pos.black, pos.white) if turn == 'B' else (pos.white, pos.black))
        # 登録された独立の乱数系列をその局面まで再生する。
        seed, target = record['generation_seed'], record['placed']
        if type(seed) is not int or type(target) is not int:
            raise ValueError('invalid_generation_record')
        rng = random.Random(seed)
        current, mover, placed = tuple(referee.INITIAL_ROWS), 'B', 0
        while placed < target and referee.result(current) == 'NG':
            legal = referee.legal_moves(current, mover)
            if legal:
                current = referee.apply_move(current, mover, rng.choice(legal))
                placed += 1
            mover = _other(mover)
        if (current, mover) != (board, turn):
            raise ValueError('registered_game_replay_mismatch:' + str(record['id']))

    repo = Path(__file__).resolve().parents[1]
    recovery = repo / 'evaluation_results/search-quality/recovery-20261215/historical-inputs.json'
    receipt = json.loads(recovery.read_bytes())
    pinned = {
        workspace / row['path']: row['sha256']
        for kind in ('teacher_sources', 'protected_sources')
        for row in receipt[kind]
    }
    historical = workspace / 'evaluation_results'
    populations = set(repo.glob('benchmark_sets/**/*.json')) | set(
        historical.glob('**/opening-population.json')
    )
    populations |= set(repo.glob('docs/reports/**/*.json'))
    for name in (
        'depth',
        'manual-a',
        'manual-b',
        'manual-c',
        'submission-a',
        'submission-b',
        'phase11',
        'environment-reliability',
        'environment-calibration',
    ):
        area = historical / name
        populations.update(area.glob('**/*opening*.json'))
        populations.update(area.glob('**/*position*.json'))
    populations |= {path for path in pinned if path.suffix == '.json'}
    inventories: list[dict[str, object]] = []
    totals: Counter[str] = Counter()
    for path in sorted(populations):
        if root in path.parents:
            continue
        data = json.loads(path.read_bytes())
        count = 0
        for entry in board_entries(data):
            count += 1
            if entry in orbit_ids if isinstance(entry, str) else key(*entry) in candidates:
                raise ValueError(f'historical_position_overlap:{path}')
        if count or path in pinned:
            sha = digest(path)
            if path in pinned and sha != pinned[path]:
                raise ValueError(f'protected_source_hash_mismatch:{path}')
            inventories.append(
                {
                    'path': path.relative_to(workspace).as_posix(),
                    'sha256': sha,
                    'board_or_orbit_records': count,
                }
            )
            totals['historical_records'] += count

    teachers = {path for path in pinned if path.suffix != '.json'}
    for name in (
        'phase7-td0-20261119',
        'phase7-longrun-100k',
        'phase7-longrun-100k-rerun-20261120',
        'phase7-zero-500k-20261121',
    ):
        teachers.update((historical / name).rglob('games.jsonl'))
    seen_files: set[str] = set()
    for path in sorted(teachers):
        sha = digest(path)
        if path in pinned and sha != pinned[path]:
            raise ValueError(f'teacher_source_hash_mismatch:{path}')
        if sha in seen_files:
            continue
        seen_files.add(sha)
        count = 0
        with path.open('rb') as stream:
            if path.suffix == '.bin':
                while data := stream.read(RECORD.size * 8192):
                    for own, other, _ in RECORD.iter_unpack(data):
                        count += 1
                        if (own, other) in expanded:
                            raise ValueError(f'teacher_board_overlap:{path}')
                totals['teacher_boards'] += count
            else:
                for line in stream:
                    row = json.loads(line)
                    moves = row['moves'] if isinstance(row, dict) else bytes.fromhex(row[3])
                    try:
                        collision = replay(moves, expanded, strata)
                    except ValueError as error:
                        raise ValueError(f'invalid_teacher_game:{path}:{count + 1}') from error
                    if collision:
                        raise ValueError(f'teacher_game_overlap:{path}:{count + 1}')
                    count += 1
                totals['teacher_games'] += count
        inventories.append(
            {
                'path': path.relative_to(workspace).as_posix(),
                'sha256': sha,
                'teacher_records': count,
            }
        )
        if len(seen_files) % 100 == 0:
            print(f'teacher files checked: {len(seen_files)}', flush=True)
    return {
        'status': 'passed',
        'candidate_orbits': len(candidates),
        'overlaps': 0,
        'totals': dict(totals),
        'sources': inventories,
        'scope': 'readable saved research boards/orbit ledgers and saved teacher records',
    }


def main() -> None:
    """既存96局面を変えずに監査結果を新規保存する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registration', type=Path, required=True)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.registration.resolve(), args.workspace.resolve())
    with args.output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(result['totals'])


if __name__ == '__main__':
    main()
