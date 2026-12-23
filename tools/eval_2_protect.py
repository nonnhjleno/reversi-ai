"""Eval-2の保護対局を固定し、学習・評価データとの分離を監査する。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from typing import Any

from reversi_player.bitboard import BitPosition
from tools.eval_1b_data import _key
from tools.eval_2_data import CandidatePosition, read_candidates
from tools.phase11_data import canonical

_HASH = re.compile(r'[0-9a-f]{64}\Z')
_SPLITS = ('train', 'validation', 'test')


@dataclass(frozen=True)
class ProtectedGames:
    """保護対局ID・由来・収集時の件数。"""

    games: tuple[str, ...]
    origins: tuple[tuple[str, tuple[str, ...]], ...]
    exploration_games: tuple[str, ...]
    game_analysis_games: tuple[str, ...]
    stats: dict[str, object]
    database_sha256: str


def _sha256_json(path: Path, expected: str, label: str) -> tuple[bytes, Any]:
    """JSONファイルの実bytes hashを検証して読み込む。"""
    if type(expected) is not str or _HASH.fullmatch(expected) is None:
        raise ValueError(f'invalid_{label}_hash')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f'{label}_hash_mismatch')
    return raw, json.loads(raw)


def _database_path(database: Path, expected_sha256: str) -> Path:
    """SQLiteのhash・sidecar・型を検証し、解決済みパスを返す。"""
    if type(expected_sha256) is not str or _HASH.fullmatch(expected_sha256) is None:
        raise ValueError('invalid_database_hash')
    path = database.resolve(strict=True)
    sidecars = tuple(Path(str(path) + suffix) for suffix in ('-wal', '-journal'))
    if any(sidecar.exists() for sidecar in sidecars):
        raise ValueError('database_has_sidecar')
    with path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != expected_sha256:
            raise ValueError('database_hash_mismatch')
    return path


def _connect(path: Path) -> sqlite3.Connection:
    """台帳を読み取り専用・immutableで開く。"""
    return sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)


def _position_key(board: BitPosition) -> str:
    """D4・色交換を正規化した局面IDを返す。"""
    return _key(*canonical(board.black, board.white))


def audit_ledger(database: Path, expected_sha256: str) -> dict[str, object]:
    """全position行のID正規化・ゲーム分割分離・件数を監査する。"""
    path = _database_path(database, expected_sha256)
    game_splits: dict[str, str] = {}
    split_positions: Counter[str] = Counter()
    split_games: dict[str, set[str]] = {split: set() for split in _SPLITS}
    seen_ids: set[str] = set()
    with closing(_connect(path)) as db:
        rows = db.execute('SELECT id,a,b,game,split,ply FROM position ORDER BY id')
        for position_id, a, b, game, split, ply in rows:
            if type(position_id) is not str or position_id in seen_ids:
                raise ValueError('invalid_or_duplicate_position_id')
            seen_ids.add(position_id)
            if split not in _SPLITS:
                raise ValueError('invalid_position_split')
            if type(game) is not str or _HASH.fullmatch(game) is None:
                raise ValueError('invalid_game_id')
            if type(ply) is not int or ply < 0:
                raise ValueError('invalid_ply')
            try:
                board = BitPosition(int(a, 16), int(b, 16))
            except (TypeError, ValueError) as error:
                raise ValueError('invalid_position_masks') from error
            if position_id != _position_key(board):
                raise ValueError('position_id_mismatch')
            previous = game_splits.setdefault(game, str(split))
            if previous != split:
                raise ValueError('game_split_overlap')
            split_positions[str(split)] += 1
            split_games[str(split)].add(game)
        # cohortとpositionの分割が一致することも確認する。
        mismatch = db.execute(
            'SELECT COUNT(*) FROM cohort c JOIN position p USING(id) WHERE c.split != p.split'
        ).fetchone()
        if mismatch is None or mismatch[0] != 0:
            raise ValueError('cohort_split_mismatch')
        cohort_counts = {
            str(split): int(count)
            for split, count in db.execute(
                'SELECT split, COUNT(*) FROM cohort GROUP BY split ORDER BY split'
            )
        }
        labeled_counts = {
            str(split): int(count)
            for split, count in db.execute(
                'SELECT p.split, COUNT(*) FROM position p JOIN label l ON l.id=p.id '
                'AND l.level=5 AND l.rank=0 GROUP BY p.split ORDER BY p.split'
            )
        }
    if any(
        sidecar.exists() for sidecar in (Path(str(path) + '-wal'), Path(str(path) + '-journal'))
    ):
        raise ValueError('database_sidecar_appeared')
    with path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != expected_sha256:
            raise ValueError('database_changed_during_audit')
    return {
        'database_sha256': expected_sha256,
        'positions': len(seen_ids),
        'games': len(game_splits),
        'positions_by_split': dict(sorted(split_positions.items())),
        'games_by_split': {split: len(games) for split, games in sorted(split_games.items())},
        'cohort_counts': dict(sorted(cohort_counts.items())),
        'labeled_level5_positions_by_split': dict(sorted(labeled_counts.items())),
        'game_split_overlaps': 0,
        'id_mismatches': 0,
    }


def collect_protected_games(
    database: Path,
    database_sha256: str,
    population: Path,
    population_sha256: str,
    game_analysis: Path,
    game_analysis_sha256: str,
) -> ProtectedGames:
    """Eval-1B探索集合とGame Analysis回帰から、学習・選定で避ける対局を固定する。"""
    path = _database_path(database, database_sha256)
    _, population_raw = _sha256_json(population, population_sha256, 'population')
    _, game_analysis_raw = _sha256_json(game_analysis, game_analysis_sha256, 'game_analysis')
    if (
        type(population_raw) is not dict
        or type(population_raw.get('positions')) is not list
        or type(game_analysis_raw) is not dict
        or type(game_analysis_raw.get('entries')) is not list
        or game_analysis_raw.get('formal_independent_evaluation') is not False
    ):
        raise ValueError('invalid_protected_asset_format')
    origins: dict[str, set[str]] = {}
    exploration_found: dict[str, tuple[str, str]] = {}
    synthetic_groups: Counter[str] = Counter()
    population_positions = population_raw['positions']
    if len(population_positions) != 224:
        raise ValueError('unexpected_population_size')
    path_map = population_positions
    ga_rows: dict[str, tuple[str, str, str]] = {}
    with closing(_connect(path)) as db:
        for item in path_map:
            if type(item) is not dict or type(item.get('id')) is not str:
                raise ValueError('invalid_population_position')
            position_id = item['id']
            row = db.execute(
                'SELECT game,split FROM position WHERE id=?', (position_id,)
            ).fetchone()
            if row is None:
                if type(item.get('group')) is not str:
                    raise ValueError('invalid_population_group')
                synthetic_groups[str(item['group'])] += 1
                continue
            game, split = row
            if split != 'validation':
                raise ValueError('exploration_position_outside_validation')
            exploration_found[position_id] = (str(game), str(split))
            origins.setdefault(str(game), set()).add('eval-1b-exploration')
        protected_regression = population_raw.get('protected_regression_games')
        if type(protected_regression) is not dict:
            raise ValueError('invalid_population_protected_games')
        for entry_id, game in protected_regression.items():
            row = db.execute('SELECT split FROM position WHERE game=? LIMIT 1', (game,)).fetchone()
            if row is None or row[0] != 'train' or type(entry_id) is not str:
                raise ValueError('invalid_population_protected_game')
            origins.setdefault(str(game), set()).add('population-protected-regression')
        for entry in game_analysis_raw['entries']:
            if (
                type(entry) is not dict
                or type(entry.get('entry_id')) is not str
                or type(entry.get('board')) is not list
                or len(entry['board']) != 8
                or entry.get('turn') not in ('B', 'W')
            ):
                raise ValueError('invalid_game_analysis_entry')
            board = BitPosition.from_rows(tuple(str(row) for row in entry['board']))
            key = _position_key(board)
            row = db.execute('SELECT game,split FROM position WHERE id=?', (key,)).fetchone()
            if row is None:
                continue
            game, split = row
            ga_rows[str(entry['entry_id'])] = (str(game), str(split), key)
            origins.setdefault(str(game), set()).add('game-analysis-regression')
    if any(
        sidecar.exists() for sidecar in (Path(str(path) + '-wal'), Path(str(path) + '-journal'))
    ):
        raise ValueError('database_sidecar_appeared')
    with path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != database_sha256:
            raise ValueError('database_changed_during_collection')
    exploration_games = tuple(sorted({game for game, _ in exploration_found.values()}))
    game_analysis_games = tuple(sorted({game for game, _, _ in ga_rows.values()}))
    games = tuple(sorted(origins))
    return ProtectedGames(
        games=games,
        origins=tuple((game, tuple(sorted(sources))) for game, sources in sorted(origins.items())),
        exploration_games=exploration_games,
        game_analysis_games=game_analysis_games,
        stats={
            'population_positions': len(population_positions),
            'population_matched_positions': len(exploration_found),
            'population_unmatched_synthetic': sum(synthetic_groups.values()),
            'population_unmatched_groups': dict(sorted(synthetic_groups.items())),
            'exploration_games': len(exploration_games),
            'game_analysis_entries': len(game_analysis_raw['entries']),
            'game_analysis_matched_entries': len(ga_rows),
            'game_analysis_matches': {
                entry_id: {'game': game, 'split': split, 'position_id': key}
                for entry_id, (game, split, key) in sorted(ga_rows.items())
            },
            'game_analysis_games': len(game_analysis_games),
            'protected_games': len(games),
            'protected_positions_by_split': _protected_position_counts(path, games),
        },
        database_sha256=database_sha256,
    )


def _protected_position_counts(database: Path, games: tuple[str, ...]) -> dict[str, int]:
    """保護対局に属する台帳局面数を分割ごとに集計する。"""
    if not games:
        return {}
    placeholders = ','.join('?' for _ in games)
    with closing(_connect(database)) as db:
        rows = db.execute(
            f'SELECT split, COUNT(*) FROM position WHERE game IN ({placeholders}) GROUP BY split '
            'ORDER BY split',
            games,
        )
        return {str(split): int(count) for split, count in rows}


def audit_exclusion(
    database: Path,
    database_sha256: str,
    protected: frozenset[str],
    split: str,
) -> dict[str, object]:
    """指定分割の全教師付き候補手を読み、保護対局が除外され件数が一致することを監査する。"""
    if split not in ('train', 'validation'):
        raise ValueError('invalid_exclusion_split')
    path = _database_path(database, database_sha256)
    if not protected:
        raise ValueError('empty_protected_games')
    placeholders = ','.join('?' for _ in protected)
    with closing(_connect(path)) as db:
        total = int(
            db.execute('SELECT COUNT(*) FROM position WHERE split=?', (split,)).fetchone()[0]
        )
        labeled = int(
            db.execute(
                'SELECT COUNT(*) FROM position p JOIN label l ON l.id=p.id '
                'AND l.level=5 AND l.rank=0 WHERE p.split=?',
                (split,),
            ).fetchone()[0]
        )
        protected_rows = int(
            db.execute(
                f'SELECT COUNT(*) FROM position WHERE split=? AND game IN ({placeholders})',
                (split, *sorted(protected)),
            ).fetchone()[0]
        )
        available = int(
            db.execute(
                f'SELECT COUNT(*) FROM position p JOIN label l ON l.id=p.id '
                f'AND l.level=5 AND l.rank=0 WHERE p.split=? AND p.game NOT IN ({placeholders})',
                (split, *sorted(protected)),
            ).fetchone()[0]
        )
    selected, excluded = read_candidates(path, database_sha256, protected, split, available)
    if len(selected) != available:
        raise ValueError('exclusion_position_count_mismatch')
    leaked = [item for item in selected if item.example.game in protected]
    if leaked:
        raise ValueError('protected_game_in_selected_rows')
    return {
        'split': split,
        'total_positions': total,
        'labeled_level5_positions': labeled,
        'protected_positions': protected_rows,
        'available_labeled_positions': available,
        'selected_positions': len(selected),
        'reader_excluded_positions': excluded,
        'selected_games': len({item.example.game for item in selected}),
        'selection_sha256': _selection_digest(selected),
        'leaked_positions': len(leaked),
    }


def _selection_digest(positions: tuple[CandidatePosition, ...]) -> str:
    """選択順の局面ID列からSHA-256を求める。"""
    digest = hashlib.sha256()
    for item in positions:
        digest.update(item.example.position_id.encode('ascii'))
        digest.update(b'\n')
    return digest.hexdigest()
