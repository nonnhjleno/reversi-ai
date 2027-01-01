"""Book-1のStage A〜Gを決定的に実行し、原証拠JSONを保存する。

102400棋譜の固定分割、既存原証拠の照合、train由来Bookの生成、validation
評価、固定深度・時間探索パイロット、対局ラッパーのプロトコルsmokeを
事前登録 `configs/book_1/20270102-01.json` に沿って実行する。生成Bookは
ライセンス未確認の派生物のため `evaluation_results/` 内だけへ保存する。
"""

from __future__ import annotations

import argparse
import gzip
import json
import platform
import pickle
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness import referee
from reversi_player import ai_engine, timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.opening_book import (
    BookEntry,
    BookMove,
    OpeningBook,
    canonical_board,
    inverse_transform_move,
    load_book_safe,
    position_key,
    transform_board,
    transform_move,
)
from tools import eval_3_common as common
from tools import integration_2_runtime as runtime
from tools import phase65_data as p65

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'configs/book_1/20270102-01.json'
EVIDENCE = ROOT / 'evaluation_results/book-1/20270102-01'
SPLIT_DIR = ROOT / 'evaluation_results/phase6-5-supervised-20261118/dataset-final'
SPLIT_MANIFEST = SPLIT_DIR / 'split-manifest.json'
PKL_PATH = ROOT / '102400-games/102400-games.pkl'
GA_ANALYSIS = (
    ROOT
    / 'evaluation_results/worktrees/game-analysis-1/evaluation_results'
    / 'game-analysis-1/20261219-01/analysis.json'
)
DB_PATH = ROOT / 'evaluation_results/worktrees/eval-1b/research_data/eval-1b/dataset.sqlite3'
CANDIDATE_E_ROOT = (
    ROOT / 'evaluation_results/worktrees/candidate-e/evaluation_results/submission-e/20261229-01'
)
BOOK_DIR = EVIDENCE / 'books'
EXPERIMENT_ID = 'book-1-20270102-01'
SOURCE_FILES = (
    'configs/book_1/20270102-01.json',
    'reversi_player/opening_book.py',
    'reversi_player/timed_search.py',
    'tools/book_1.py',
    'tools/book_1_player.py',
    'tools/integration_2_runtime.py',
)
FIXED_TT = common.TT_S4
FIXED_ORDERING = 'adap-tt-rootpv-d3-ekh-m1'
FIXED_CANDIDATE = 'eval1b_l4_fast'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    with path.open('rb') as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
        return digest.hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict):
        raise ValueError(f'json_root_not_object: {path}')
    return raw


def _write_json(path: Path, payload: dict[str, Any]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _metadata() -> dict[str, Any]:
    return {
        'experiment_id': EXPERIMENT_ID,
        'created_utc': _now(),
        'python': sys.version,
        'platform': platform.platform(),
        'argv': sys.argv,
        'source_sha256': {
            name: _sha256_file(ROOT / name) for name in SOURCE_FILES if (ROOT / name).is_file()
        },
    }


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, float):
        return round(value, 12)
    return value


def _read_split(name: str) -> list[tuple[int, str, int, bytes]]:
    expected = {
        'train': '2a39971dc4e42d961c91fd2dccca02e1826abd1e9e631c0db0cee9c54db857bf',
        'validation': 'ba45cd116c4dfadedacaedca19442be05a50c009efb5147640f7427436811e08',
        'test': '526fbe108908d5288b06f4a339acd7e5963655d9f51ca5030f11b023408787a3',
    }[name]
    path = SPLIT_DIR / f'{name}.jsonl'
    if _sha256_file(path) != expected:
        raise ValueError(f'split_hash_mismatch: {name}')
    records: list[tuple[int, str, int, bytes]] = []
    for line in path.read_text(encoding='utf-8').splitlines():
        index, identifier, margin, encoded = json.loads(line)
        records.append((int(index), str(identifier), int(margin), bytes.fromhex(encoded)))
    return records


def _early_states(
    moves: bytes,
    *,
    targets: tuple[int, ...] = (8, 9),
    keep_rows: bool = False,
) -> list[dict[str, Any]]:
    """着手列から、置いた手数が8・9の局面と実際の次の着手を抽出する。"""
    board = BitPosition.from_rows(referee.INITIAL_ROWS)
    turn = 'B'
    placements = 0
    states: list[dict[str, Any]] = []
    for encoded in moves:
        if placements in targets and encoded < 64:
            canonical_black, canonical_white, transform = canonical_board(board.black, board.white)
            key = f'{turn}:{canonical_black:016x}:{canonical_white:016x}'
            move = (encoded % 8, encoded // 8)
            state: dict[str, Any] = {
                'key': key,
                'turn': turn,
                'placements': placements,
                'move': move,
                'book_move': transform_move(move, transform),
                'black': canonical_black,
                'white': canonical_white,
            }
            if keep_rows:
                state['rows'] = board.to_rows()
            states.append(state)
        if encoded == 64:
            turn = 'W' if turn == 'B' else 'B'
            continue
        x, y = encoded % 8, encoded // 8
        board = board.play(turn, (x, y))
        placements += 1
        turn = 'W' if turn == 'B' else 'B'
        if placements > max(targets):
            break
    return states


def _excluded_keys(config: dict[str, Any]) -> tuple[set[str], dict[str, Any]]:
    development = _load_json(ROOT / config['fixed_assets']['development_openings']['path'])
    dev_keys = {
        position_key(tuple(entry['board']), str(entry['to_move']))
        for entry in development['entries']
    }
    analysis = _load_json(ROOT / config['fixed_assets']['game_analysis_analysis']['path'])
    ga_rows = [row for row in analysis['rows'] if row['ply'] in (8, 9)]
    ga_keys = {position_key(tuple(row['board']), str(row['turn'])) for row in ga_rows}
    return dev_keys | ga_keys, {
        'development_entries': len(development['entries']),
        'development_unique_keys': len(dev_keys),
        'game_analysis_ply_8_9_rows': len(ga_rows),
        'game_analysis_ply_8_9_unique_keys': len(ga_keys),
        'union_keys': len(dev_keys | ga_keys),
        'overlap_keys': len(dev_keys & ga_keys),
    }


def _fixed_asset_report(config: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, spec in config['fixed_assets'].items():
        path = ROOT / spec['path']
        actual_sha = _sha256_file(path)
        actual_bytes = path.stat().st_size
        result[name] = {
            'path': spec['path'],
            'expected_sha256': spec['sha256'],
            'actual_sha256': actual_sha,
            'sha256_match': actual_sha == spec['sha256'],
            'bytes': actual_bytes,
            'expected_bytes': spec.get('bytes'),
            'bytes_match': spec.get('bytes') is None or actual_bytes == spec.get('bytes'),
        }
    return result


def _frozen_reference_report(config: dict[str, Any]) -> dict[str, Any]:
    """凍結済みCandidate-E提出ZIPの存在とSHA-256を事前登録値へ照合する。"""
    specs = {
        'candidate_e_65s': (
            'submissions/candidate-e/ranger-candidate-e-65s.zip',
            config['frozen_references']['candidate_e_65s_zip_sha256'],
        ),
        'candidate_e_90s': (
            'submissions/candidate-e/ranger-candidate-e-90s.zip',
            config['frozen_references']['candidate_e_90s_zip_sha256'],
        ),
    }
    result: dict[str, Any] = {}
    for name, (relative, expected) in specs.items():
        path = ROOT / relative
        actual = _sha256_file(path)
        result[name] = {
            'path': relative,
            'expected_sha256': expected,
            'actual_sha256': actual,
            'sha256_match': actual == expected,
            'bytes': path.stat().st_size,
        }
    return result


def _eval_1b_ply_report() -> dict[str, Any]:
    path = DB_PATH.resolve()
    with sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True) as db:
        rows = db.execute('SELECT split, ply, a, b FROM position ORDER BY split, ply').fetchall()
        label_counts = dict(
            db.execute('SELECT level, COUNT(*) FROM label GROUP BY level ORDER BY level').fetchall()
        )
    stats: dict[str, Any] = {}
    for split in ('train', 'validation', 'test'):
        selected = [row for row in rows if row[0] == split]
        plies = [int(row[1]) for row in selected]
        stones = [(int(row[2], 16) | int(row[3], 16)).bit_count() for row in selected]
        placements = [count - 4 for count in stones]
        stats[split] = {
            'positions': len(selected),
            'ply_min': min(plies),
            'ply_max': max(plies),
            'placements_min': min(placements),
            'placements_max': max(placements),
            'ply_le_9': sum(1 for value in plies if value <= 9),
            'ply_le_12': sum(1 for value in plies if value <= 12),
            'placements_le_9': sum(1 for value in placements if value <= 9),
            'position_ids_at_8_or_9': sum(1 for value in placements if value in (8, 9)),
        }
    return {
        'database_sha256': _sha256_file(DB_PATH),
        'splits': stats,
        'label_counts_by_level': label_counts,
    }


def stage_a(_config: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    config = _load_json(CONFIG_PATH)
    assets = _fixed_asset_report(config)
    frozen_refs = _frozen_reference_report(config)
    manifest = _load_json(SPLIT_MANIFEST)
    split_report: dict[str, Any] = {}
    with PKL_PATH.open('rb') as stream:
        raw_games = pickle.load(stream)
    if len(raw_games) != 102400:
        raise ValueError(f'unexpected_pkl_games: {len(raw_games)}')
    games: list[p65.Game] = []
    for line, (moves, margin) in enumerate(raw_games, 1):
        encoded, recorded = p65.parse_game([[[x, y] for x, y in moves], margin])
        actual, _ = p65.replay(encoded, recorded)
        games.append(p65.Game(line, p65.canonical(encoded), encoded, actual))
    groups = p65.split(games, seed=p65.SPLIT_SEED)
    for name in ('train', 'validation', 'test'):
        group = groups[name]
        lines = ''.join(
            json.dumps(
                [game.line, game.game_id, game.margin, game.moves.hex()],
                separators=(',', ':'),
            )
            + '\n'
            for game in group
        ).encode('utf-8')
        digest = _sha256_bytes(lines)
        expected = manifest['splits'][name]
        file_path = SPLIT_DIR / f'{name}.jsonl'
        split_report[name] = {
            'reconstructed_games': len(group),
            'expected_games': config['data_usage']['games_102400']['expected_split_games'][name],
            'reconstructed_sha256': digest,
            'manifest_sha256': expected['sha256'],
            'sha256_match': digest == expected['sha256'],
            'dataset_final_file_sha256': _sha256_file(file_path),
            'dataset_final_matches_manifest': _sha256_file(file_path) == expected['sha256'],
            'labels': dict(Counter(p65.label(game.margin) for game in group)),
        }
    payload = _clean(
        {
            **_metadata(),
            'stage': 'A',
            'status': 'complete',
            'preregistration': {
                'path': str(CONFIG_PATH.relative_to(ROOT)),
                'sha256': _sha256_file(CONFIG_PATH),
                'experiment_id': config['experiment_id'],
            },
            'fixed_assets': assets,
            'all_fixed_assets_match': all(
                item['sha256_match'] and item['bytes_match'] for item in assets.values()
            ),
            'frozen_references': frozen_refs,
            'all_frozen_references_match': all(
                item['sha256_match'] for item in frozen_refs.values()
            ),
            'all_integrity_match': (
                all(item['sha256_match'] and item['bytes_match'] for item in assets.values())
                and all(item['sha256_match'] for item in frozen_refs.values())
            ),
            'split_manifest': {
                'path': str(SPLIT_MANIFEST.relative_to(ROOT)),
                'sha256': _sha256_file(SPLIT_MANIFEST),
            },
            'split_reproduction': split_report,
            'split_reproduced': all(
                item['reconstructed_games'] == item['expected_games']
                and item['sha256_match']
                and item['dataset_final_matches_manifest']
                for item in split_report.values()
            ),
            'eval_1b_ply_constraint': _eval_1b_ply_report(),
            'elapsed_seconds': time.perf_counter() - started,
        }
    )
    digest = _write_json(EVIDENCE / 'stage_a.json', payload)
    return {'stage': 'A', 'sha256': digest, 'status': payload['status']}


def _ga_early_report(config: dict[str, Any]) -> dict[str, Any]:
    analysis = _load_json(ROOT / config['fixed_assets']['game_analysis_analysis']['path'])
    rows = analysis['rows']
    eligible = [
        row
        for row in rows
        if row.get('analysis_eligible') is True
        and isinstance(row.get('reference'), dict)
        and row['reference'].get('status') == 'complete'
        and int(row['ply']) <= 12
    ]
    by_ply: dict[str, Any] = {}
    for label, selector in (
        ('all_ply_le_12', lambda ply: ply <= 12),
        ('ply_8_9', lambda ply: ply in (8, 9)),
        ('ply_10_12', lambda ply: ply in (10, 11, 12)),
    ):
        selected = [row for row in eligible if selector(int(row['ply']))]
        regrets = [float(row['reference']['regret']) for row in selected]
        matches = sum(1 for row in selected if row['reference'].get('match') is True)
        by_ply[label] = {
            'count': len(selected),
            'match_count': matches,
            'match_rate': matches / len(selected) if selected else None,
            'regret_mean': statistics.fmean(regrets) if regrets else None,
            'regret_median': statistics.median(regrets) if regrets else None,
            'regret_max': max(regrets) if regrets else None,
            'regret_zero_count': sum(1 for value in regrets if value == 0.0),
            'distinct_games': len({row['game_key'] for row in selected}),
        }
    return {
        'source_sha256': _sha256_file(
            ROOT / config['fixed_assets']['game_analysis_analysis']['path']
        ),
        'condition': analysis['condition'],
        'total_rows': len(rows),
        'eligible_rows': len(eligible),
        'summary': by_ply,
    }


def _distribution_report(name: str, records: list[tuple[int, str, int, bytes]]) -> dict[str, Any]:
    key_counts: dict[str, Counter[tuple[int, int]]] = defaultdict(Counter)
    placement_keys: dict[int, set[str]] = {8: set(), 9: set()}
    placement_occurrences = {8: 0, 9: 0}
    for _, _, _, moves in records:
        for state in _early_states(moves):
            key = state['key']
            key_counts[key][state['book_move']] += 1
            placement_keys[state['placements']].add(key)
            placement_occurrences[state['placements']] += 1
    occurrence_total = sum(placement_occurrences.values())
    branch_counts = Counter(len(counter) for counter in key_counts.values())
    top1_occurrences = sum(max(counter.values()) for counter in key_counts.values())
    return {
        'split': name,
        'games': len(records),
        'occurrences': placement_occurrences,
        'occurrences_total': occurrence_total,
        'unique_keys': {
            'all': len(key_counts),
            'placements_8': len(placement_keys[8]),
            'placements_9': len(placement_keys[9]),
        },
        'branch_size_distribution': dict(sorted(branch_counts.items())),
        'top1_frequency_share': top1_occurrences / occurrence_total if occurrence_total else None,
        'keys_with_multiple_next_moves': sum(
            1 for counter in key_counts.values() if len(counter) > 1
        ),
    }


def _candidate_e_early_report() -> dict[str, Any]:
    reports = sorted(CANDIDATE_E_ROOT.rglob('report.json'))
    games = 0
    opening_first_moves: Counter[tuple[int, int]] = Counter()
    game_first_moves: Counter[tuple[int, int]] = Counter()
    opening_lengths: Counter[int] = Counter()
    game_lengths: Counter[int] = Counter()
    for report_path in reports:
        report = _load_json(report_path)
        for game in report.get('games', []):
            opening_moves = game.get('opening_moves', [])
            moves = game.get('moves', [])
            games += 1
            opening_lengths[len(opening_moves)] += 1
            game_lengths[len(moves)] += 1
            if opening_moves:
                position = opening_moves[0].get('position')
                if isinstance(position, list) and len(position) == 2:
                    opening_first_moves[(int(position[0]), int(position[1]))] += 1
            if moves:
                position = moves[0].get('position')
                if isinstance(position, list) and len(position) == 2:
                    game_first_moves[(int(position[0]), int(position[1]))] += 1

    def coordinate_counts(counter: Counter[tuple[int, int]]) -> dict[str, int]:
        return {
            f'{move[0]},{move[1]}': count
            for move, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
        }

    return {
        'source_root': str(CANDIDATE_E_ROOT.relative_to(ROOT)),
        'reports': len(reports),
        'games': games,
        'opening_moves_length_distribution': dict(sorted(opening_lengths.items())),
        'continuation_moves_length_distribution': dict(sorted(game_lengths.items())),
        'opening_first_move_counts': coordinate_counts(opening_first_moves),
        'game_first_move_counts': coordinate_counts(game_first_moves),
        'unique_opening_first_moves': len(opening_first_moves),
        'unique_game_first_moves': len(game_first_moves),
        'note': '既存記録の分布確認だけに使用し、Book生成・重み付けには使わない。',
    }


def stage_b(_config: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    config = _load_json(CONFIG_PATH)
    distribution = {}
    for name in ('train', 'validation', 'test'):
        distribution[name] = _distribution_report(name, _read_split(name))
    payload = _clean(
        {
            **_metadata(),
            'stage': 'B',
            'status': 'complete',
            'game_analysis_early': _ga_early_report(config),
            'games_102400_distribution': distribution,
            'eval_1b_ply_constraint': _eval_1b_ply_report(),
            'candidate_e_early': _candidate_e_early_report(),
            'elapsed_seconds': time.perf_counter() - started,
        }
    )
    digest = _write_json(EVIDENCE / 'stage_b.json', payload)
    return {'stage': 'B', 'sha256': digest, 'status': payload['status']}


def _build_book(
    records: list[tuple[int, str, int, bytes]],
    excluded: set[str],
    *,
    branch_size: int,
    book_id: str,
    source_sha256: str,
    split_seed: int,
) -> tuple[OpeningBook, dict[str, Any]]:
    counts: dict[str, Counter[tuple[int, int]]] = defaultdict(Counter)
    board_meta: dict[str, tuple[int, int, str]] = {}
    excluded_occurrences = 0
    kept_occurrences = 0
    for _, _, _, moves in records:
        for state in _early_states(moves):
            key = state['key']
            if key in excluded:
                excluded_occurrences += 1
                continue
            kept_occurrences += 1
            counts[key][state['book_move']] += 1
            board_meta[key] = (state['black'], state['white'], state['turn'])
    entries: dict[str, BookEntry] = {}
    for key in sorted(counts):
        counter = counts[key]
        ranked = sorted(counter.items(), key=lambda item: (-item[1], item[0][1], item[0][0]))[
            :branch_size
        ]
        denominator = sum(weight for _, weight in ranked)
        book_moves = tuple(BookMove(move, weight, weight / denominator) for move, weight in ranked)
        black, white, turn = board_meta[key]
        entries[key] = BookEntry(
            black,
            white,
            turn,
            book_moves,
            None,
            'train_next_move_count',
            '102400-games/train',
        )
    provenance: dict[str, object] = {
        'source': '102400-games/102400-games.pkl',
        'source_sha256': source_sha256,
        'split': 'train',
        'split_seed': split_seed,
        'placements': [8, 9],
        'pass_counts_as_placement': False,
        'branch_size': branch_size,
        'candidate_weight': 'train_next_move_count',
        'prior_denominator': 'sum_of_saved_candidate_weights',
        'tie_break': 'y_then_x_ascending',
        'excluded_keys_count': len(excluded),
        'excluded_occurrences': excluded_occurrences,
        'engine_search_used': False,
        'license_note': '授業配布データの派生Book。ローカル実験証拠としてGit管理しない。',
    }
    book = OpeningBook(book_id, provenance, entries, '0' * 64, False)
    stats = {
        'entries': len(entries),
        'move_entries': sum(len(entry.moves) for entry in entries.values()),
        'kept_occurrences': kept_occurrences,
        'excluded_occurrences': excluded_occurrences,
        'entries_by_turn': dict(Counter(entry.turn for entry in entries.values())),
        'branch_size': branch_size,
    }
    return book, stats


def stage_c(_config: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    config = _load_json(CONFIG_PATH)
    excluded, exclusion_stats = _excluded_keys(config)
    train = _read_split('train')
    source_sha = _sha256_file(PKL_PATH)
    BOOK_DIR.mkdir(parents=True, exist_ok=True)
    books: dict[str, Any] = {}
    for branch_size in (1, 4):
        name = f'book_b{branch_size}'
        generated_started = time.perf_counter()
        book, stats = _build_book(
            train,
            excluded,
            branch_size=branch_size,
            book_id=f'book-1-20270102-01-b{branch_size}',
            source_sha256=source_sha,
            split_seed=p65.SPLIT_SEED,
        )
        generation_seconds = time.perf_counter() - generated_started
        raw = book.to_json_bytes()
        json_path = BOOK_DIR / f'{name}.json'
        gz_path = BOOK_DIR / f'{name}.json.gz'
        json_path.write_bytes(raw)
        gz_path.write_bytes(gzip.compress(raw, mtime=0))
        formats: dict[str, Any] = {}
        for fmt, path in (('json', json_path), ('gzip', gz_path)):
            timings: list[int] = []
            loaded = None
            for _ in range(7):
                before = time.perf_counter_ns()
                loaded = load_book_safe(path, expected_sha256=_sha256_file(path))
                timings.append(time.perf_counter_ns() - before)
            if loaded is None or loaded.book is None or loaded.fallback_reason is not None:
                reason = loaded.fallback_reason if loaded is not None else None
                raise ValueError(f'generated_book_load_failed: {path} {reason}')
            formats[fmt] = {
                'path': str(path.relative_to(ROOT)),
                'bytes': path.stat().st_size,
                'sha256': _sha256_file(path),
                'load_ns_samples': timings,
                'load_ns_median': int(statistics.median(timings)),
                'load_ns_min': min(timings),
                'load_ns_max': max(timings),
                'loaded_entries': len(loaded.book.entries),
                'loaded_compressed_flag': loaded.book.compressed,
                'roundtrip_bytes_match': loaded.book.to_json_bytes() == raw,
            }
        books[f'branch{branch_size}'] = {
            **stats,
            'book_id': book.book_id,
            'generation_seconds': generation_seconds,
            'uncompressed_json_bytes': len(raw),
            'formats': formats,
        }
    payload = _clean(
        {
            **_metadata(),
            'stage': 'C',
            'status': 'complete',
            'train_split': {
                'games': len(train),
                'file_sha256': _sha256_file(SPLIT_DIR / 'train.jsonl'),
                'split_seed': p65.SPLIT_SEED,
            },
            'exclusions': exclusion_stats,
            'books': books,
            'elapsed_seconds': time.perf_counter() - started,
        }
    )
    digest = _write_json(EVIDENCE / 'stage_c.json', payload)
    return {'stage': 'C', 'sha256': digest, 'status': payload['status']}


def _load_generated_book(branch_size: int) -> tuple[OpeningBook, dict[str, Any]]:
    json_path = BOOK_DIR / f'book_b{branch_size}.json'
    gz_path = BOOK_DIR / f'book_b{branch_size}.json.gz'
    result = load_book_safe(json_path)
    if result.book is None:
        raise ValueError(f'book_load_failed: {result.fallback_reason}')
    return result.book, {
        'json_path': str(json_path.relative_to(ROOT)),
        'json_sha256': _sha256_file(json_path),
        'gzip_path': str(gz_path.relative_to(ROOT)),
        'gzip_sha256': _sha256_file(gz_path),
        'gzip_bytes': gz_path.stat().st_size,
        'json_bytes': json_path.stat().st_size,
    }


def _validation_key_data() -> tuple[dict[str, Counter[tuple[int, int]]], dict[str, dict[str, Any]]]:
    records = _read_split('validation')
    counts: dict[str, Counter[tuple[int, int]]] = defaultdict(Counter)
    first_state: dict[str, dict[str, Any]] = {}
    for line, game_id, _, moves in records:
        for state in _early_states(moves, keep_rows=True):
            key = state['key']
            counts[key][state['book_move']] += 1
            if key not in first_state:
                first_state[key] = {
                    'rows': state['rows'],
                    'turn': state['turn'],
                    'key': key,
                    'placements': state['placements'],
                    'game_line': line,
                    'game_id': game_id,
                }
    return counts, first_state


def _book_lookup_matches_entry(book: OpeningBook, state: dict[str, Any]) -> bool:
    hit = book.lookup(tuple(state['rows']), str(state['turn']))
    return hit is not None and hit.key == state['key']


def stage_d(_config: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    config = _load_json(CONFIG_PATH)
    book1, artifacts1 = _load_generated_book(1)
    book4, artifacts4 = _load_generated_book(4)
    structural: dict[str, Any] = {}
    for name, book in (('branch1', book1), ('branch4', book4)):
        checked = 0
        roundtrip_checks = 0
        symmetric_keys: set[str] = set()
        failures: list[dict[str, Any]] = []
        for key, entry in book.entries.items():
            for transform in range(8):
                black, white = transform_board(entry.black, entry.white, transform)
                if transform != 0 and (black, white) == (entry.black, entry.white):
                    symmetric_keys.add(key)
                board = BitPosition(black, white)
                canonical_black, canonical_white, canonical_transform = canonical_board(
                    black, white
                )
                hit = book.lookup(board.to_rows(), entry.turn)
                checked += 1
                if (canonical_black, canonical_white) != (entry.black, entry.white):
                    failures.append(
                        {'key': key, 'transform': transform, 'reason': 'canonical_drift'}
                    )
                if hit is None or hit.key != key:
                    failures.append({'key': key, 'transform': transform, 'reason': 'lookup_miss'})
                    if len(failures) >= 10:
                        break
                    continue
                if hit.transform != canonical_transform:
                    failures.append(
                        {'key': key, 'transform': transform, 'reason': 'transform_mismatch'}
                    )
                # 対称盤面では複数の正規化変換が同じ盤面を与えるため、実際に
                # 採用された正規化変換の逆像を期待値とし、元の変換像も合法手か確認する。
                expected = {
                    inverse_transform_move(item.move, canonical_transform) for item in entry.moves
                }
                actual = {item.move for item in hit.moves}
                legal = set(board.legal_moves(entry.turn))
                transformed_expected = {
                    transform_move(item.move, transform) for item in entry.moves
                }
                if actual != expected or not actual <= legal or not transformed_expected <= legal:
                    failures.append(
                        {
                            'key': key,
                            'transform': transform,
                            'reason': 'inverse_or_legal_mismatch',
                        }
                    )
                for item in entry.moves:
                    mapped = transform_move(item.move, transform)
                    roundtrip_checks += 1
                    if inverse_transform_move(mapped, transform) != item.move:
                        failures.append({'key': key, 'transform': transform, 'reason': 'roundtrip'})
                        break
                if len(failures) >= 10:
                    break
            if len(failures) >= 10:
                break
        structural[name] = {
            'entries_checked': len(book.entries),
            'transform_checks': checked,
            'move_roundtrip_checks': roundtrip_checks,
            'symmetric_entry_keys': len(symmetric_keys),
            'failures': failures,
            'all_passed': not failures,
        }
    corruption: dict[str, Any] = {}
    raw = (BOOK_DIR / 'book_b4.json').read_bytes()
    gz_raw = (BOOK_DIR / 'book_b4.json.gz').read_bytes()
    with tempfile.TemporaryDirectory(dir=EVIDENCE) as temporary:
        tmp = Path(temporary)
        cases: dict[str, tuple[Path, str | None]] = {}
        truncated = tmp / 'truncated.json'
        truncated.write_bytes(raw[: len(raw) // 2])
        cases['truncated_json'] = (truncated, None)
        bad_gzip = tmp / 'bad.json.gz'
        bad_gzip.write_bytes(gz_raw[: len(gz_raw) // 2])
        cases['truncated_gzip'] = (bad_gzip, None)
        good = tmp / 'good.json'
        good.write_bytes(raw)
        cases['sha_mismatch'] = (good, '0' * 64)
        payload = json.loads(raw)
        payload['entries'][0]['moves'][0]['weight'] = 0
        bad_weight = tmp / 'bad_weight.json'
        bad_weight.write_text(json.dumps(payload), encoding='utf-8')
        cases['invalid_candidate'] = (bad_weight, None)
        payload = json.loads(raw)
        payload['entries'].append(payload['entries'][0])
        payload['entry_count'] += 1
        duplicate = tmp / 'duplicate.json'
        duplicate.write_text(json.dumps(payload), encoding='utf-8')
        cases['duplicate_entry'] = (duplicate, None)
        cases['missing_file'] = (tmp / 'missing.json', None)
        for case_name, (path, expected_sha) in cases.items():
            result = load_book_safe(path, expected_sha256=expected_sha)
            corruption[case_name] = {
                'book_is_none': result.book is None,
                'fallback_reason': result.fallback_reason,
                'sha256': result.sha256,
            }
    validation_counts, validation_first = _validation_key_data()
    coverage: dict[str, Any] = {}
    for name, book in (('branch1', book1), ('branch4', book4)):
        lookup_mismatch = 0
        for key, state in validation_first.items():
            hit = book.lookup(tuple(state['rows']), str(state['turn']))
            expected_hit = key in book.entries
            if (hit is not None) != expected_hit or (hit is not None and hit.key != key):
                lookup_mismatch += 1
        hit_keys = [key for key in validation_counts if key in book.entries]
        unique_total = len(validation_counts)
        occurrence_total = sum(sum(counter.values()) for counter in validation_counts.values())
        occurrence_hit = sum(
            sum(counter.values())
            for key, counter in validation_counts.items()
            if key in book.entries
        )
        topk_unique = {
            k: 0
            for k in range(1, 5)
            if k <= max(1, max((len(e.moves) for e in book.entries.values()), default=1))
        }
        if not topk_unique:
            topk_unique = {1: 0}
        topk_occurrence = dict(topk_unique)
        ambiguous = 0
        for key, counter in validation_counts.items():
            matched_entry = book.entries.get(key)
            if matched_entry is None:
                continue
            ranked_actual = sorted(
                counter.items(), key=lambda item: (-item[1], item[0][1], item[0][0])
            )
            if len(ranked_actual) > 1:
                ambiguous += 1
            majority_move = ranked_actual[0][0]
            stored_moves = [item.move for item in matched_entry.moves]
            for k in topk_unique:
                top_set = set(stored_moves[:k])
                if majority_move in top_set:
                    topk_unique[k] += 1
                matched_occurrences = sum(
                    count for move, count in counter.items() if move in top_set
                )
                topk_occurrence[k] = topk_occurrence.get(k, 0) + matched_occurrences
        coverage[name] = {
            'unique_keys_total': unique_total,
            'unique_keys_hit': len(hit_keys),
            'unique_coverage': len(hit_keys) / unique_total if unique_total else None,
            'occurrence_total': occurrence_total,
            'occurrence_hit': occurrence_hit,
            'occurrence_coverage': occurrence_hit / occurrence_total if occurrence_total else None,
            'lookup_mismatches': lookup_mismatch,
            'keys_with_multiple_validation_moves': ambiguous,
            'topk_majority_match_unique': {
                str(k): {'count': value, 'rate': value / len(hit_keys) if hit_keys else None}
                for k, value in topk_unique.items()
            },
            'topk_match_occurrence': {
                str(k): {
                    'count': value,
                    'rate': value / occurrence_hit if occurrence_hit else None,
                }
                for k, value in topk_occurrence.items()
            },
        }
    excluded, exclusion_stats = _excluded_keys(config)
    leak = {
        name: len(excluded & set(book.entries))
        for name, book in (('branch1', book1), ('branch4', book4))
    }
    payload = _clean(
        {
            **_metadata(),
            'stage': 'D',
            'status': 'complete',
            'artifacts': {'branch1': artifacts1, 'branch4': artifacts4},
            'structural_checks': structural,
            'corruption_fallback': corruption,
            'validation_coverage': coverage,
            'excluded_leak': leak,
            'exclusions': exclusion_stats,
            'elapsed_seconds': time.perf_counter() - started,
        }
    )
    digest = _write_json(EVIDENCE / 'stage_d.json', payload)
    return {'stage': 'D', 'sha256': digest, 'status': payload['status']}


def _pilot_positions(book4: OpeningBook, limit: int = 24) -> list[dict[str, Any]]:
    records = _read_split('validation')
    pilots: list[dict[str, Any]] = []
    seen: set[str] = set()
    for file_index, game_id, margin, moves in records:
        board = BitPosition.from_rows(referee.INITIAL_ROWS)
        turn = 'B'
        placements = 0
        prefix: list[list[Any]] = []
        for encoded in moves:
            if placements == 8 and encoded < 64:
                key = position_key(board.to_rows(), turn)
                hit = book4.lookup(board.to_rows(), turn)
                legal = tuple(board.legal_moves(turn))
                if hit is not None and len(legal) >= 2 and key not in seen:
                    seen.add(key)
                    pilots.append(
                        {
                            'index': len(pilots),
                            'key': key,
                            'rows': list(board.to_rows()),
                            'turn': turn,
                            'legal_moves': [list(move) for move in legal],
                            'prefix': prefix,
                            'game_id': game_id,
                            'dataset_file_index': file_index,
                        }
                    )
                    if len(pilots) == limit:
                        return pilots
                    # 同じ対局の別8手局面は存在しないため次の対局へ進む。
                    break
            if encoded == 64:
                turn = 'W' if turn == 'B' else 'B'
                continue
            x, y = encoded % 8, encoded // 8
            if placements < 8:
                prefix.append([turn, x, y])
            board = board.play(turn, (x, y))
            placements += 1
            turn = 'W' if turn == 'B' else 'B'
            if placements > 8:
                break
    return pilots


def _search_fixed(
    rows: tuple[str, ...],
    turn: str,
    legal: tuple[tuple[int, int], ...],
    evaluator: common.CandidateEvaluator,
    policy: timed_search.ResponsePolicy,
    preferred: tuple[tuple[int, int], ...],
) -> dict[str, Any]:
    stats = ai_engine.TTDiagnostics(capacity=FIXED_TT.capacity)
    started = time.perf_counter_ns()
    outcome = runtime.search_position(
        rows,
        turn,
        legal,
        evaluator,
        controller=None,
        policy=policy,
        limit_ns=None,
        tt=FIXED_TT,
        tt_stats=stats,
        move_ordering=FIXED_ORDERING,
        command_received_ns=started,
        clock=time.perf_counter_ns,
        root_preferred_moves=preferred,
    )
    elapsed_ns = time.perf_counter_ns() - started
    result = outcome.result
    return {
        'move': list(result.move) if result.move is not None else None,
        'value': result.value,
        'completed_depth': result.completed_depth,
        'max_depth_started': result.max_depth_started,
        'nodes': result.nodes,
        'leaves': result.leaves,
        'passes': result.passes,
        'cutoffs': result.cutoffs,
        'stop_reason': result.stop_reason,
        'stop_deadline_ns': result.stop_deadline_ns,
        'elapsed_ns': elapsed_ns,
        'outcome_elapsed_ns': outcome.elapsed_ns,
        'tt_stats': asdict(stats),
    }


def _reference_values(
    position: dict[str, Any],
    evaluator: common.CandidateEvaluator,
    policy: timed_search.ResponsePolicy,
) -> dict[str, Any]:
    rows = tuple(position['rows'])
    turn = str(position['turn'])
    legal = tuple(tuple(move) for move in position['legal_moves'])
    values: dict[str, float] = {}
    depths: dict[str, int] = {}
    stop_reasons: dict[str, str] = {}
    for move in legal:
        result, _ = common.search_once(
            rows,
            turn,
            (move,),
            evaluator,
            policy=policy,
            limit_ns=None,
            tt=common.TT_OFF,
            move_ordering='static',
        )
        if result.value is None:
            raise ValueError('reference_value_missing')
        key = f'{move[0]},{move[1]}'
        values[key] = result.value
        depths[key] = result.completed_depth
        stop_reasons[key] = result.stop_reason
    best_value = max(values.values())
    best_moves = sorted([key for key, value in values.items() if value == best_value])
    return {
        'values': values,
        'best_value': best_value,
        'best_moves': best_moves,
        'completed_depths': depths,
        'stop_reasons': stop_reasons,
    }


def _aggregate_fixed(
    entries: list[dict[str, Any]],
    *,
    reference_key: str,
) -> dict[str, Any]:
    elapsed = [item['elapsed_ns'] for item in entries]
    regret = [item['regret'] for item in entries]
    return {
        'positions': len(entries),
        'selected_moves': [item['move'] for item in entries],
        'match_off_count': sum(1 for item in entries if item.get('match_off')),
        'match_off_rate': (
            sum(1 for item in entries if item.get('match_off')) / len(entries) if entries else None
        ),
        'value_equal_off_count': sum(1 for item in entries if item.get('value_equal_off')),
        'max_abs_value_diff_off': max(
            (item.get('abs_value_diff_off', 0.0) for item in entries), default=0.0
        ),
        'reference_best_match_count': sum(
            1 for item in entries if item.get('match_reference_best')
        ),
        'reference_best_match_rate': (
            sum(1 for item in entries if item.get('match_reference_best')) / len(entries)
            if entries
            else None
        ),
        'regret_mean': statistics.fmean(regret) if regret else None,
        'regret_median': statistics.median(regret) if regret else None,
        'regret_max': max(regret) if regret else None,
        'regret_zero_count': sum(1 for value in regret if value == 0.0),
        'nodes_total': sum(item.get('nodes', 0) for item in entries),
        'nodes_mean': statistics.fmean(item.get('nodes', 0) for item in entries)
        if entries
        else None,
        'elapsed_ns_total': sum(elapsed),
        'elapsed_ns_mean': statistics.fmean(elapsed) if elapsed else None,
        'elapsed_ns_max': max(elapsed) if elapsed else None,
        'completed_depth_min': min((item.get('completed_depth', 0) for item in entries), default=0),
        'completed_depth_all_target': all(
            item.get('completed_depth') == item.get('target_depth') for item in entries
        ),
        'all_legal': all(item.get('legal') is True for item in entries),
        'reference': reference_key,
    }


def stage_e(_config: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    book1, _ = _load_generated_book(1)
    book4, _ = _load_generated_book(4)
    pilots = _pilot_positions(book4, 24)
    if len(pilots) != 24:
        raise ValueError(f'pilot_positions_insufficient: {len(pilots)}')
    bundle = common.ModelBundle(verify_assets=False)
    evaluator = bundle.evaluator(FIXED_CANDIDATE)
    depth_policies = (
        ('D4', common.d4_policy(), 4),
        ('D6', common.d6_policy(), 6),
    )
    position_results: list[dict[str, Any]] = []
    for position in pilots:
        rows = tuple(position['rows'])
        turn = str(position['turn'])
        legal = tuple(tuple(move) for move in position['legal_moves'])
        legal_set = set(legal)
        per_depth: dict[str, Any] = {}
        for depth_name, policy, target_depth in depth_policies:
            reference = _reference_values(position, evaluator, policy)
            hit1 = book1.lookup(rows, turn)
            hit4 = book4.lookup(rows, turn)
            if hit1 is None or hit4 is None:
                raise ValueError('pilot_book_hit_missing')
            top1 = tuple(item.move for item in hit1.moves[:1])
            top4 = tuple(item.move for item in hit4.moves[:4])
            configs = {
                'off': _search_fixed(rows, turn, legal, evaluator, policy, ()),
                'order_b1': _search_fixed(rows, turn, legal, evaluator, policy, top1),
                'order_b4': _search_fixed(rows, turn, legal, evaluator, policy, top4),
            }
            for name, preferred in (('select_b1', top1), ('select_b4', top4)):
                select_started = time.perf_counter_ns()
                move = preferred[0]
                elapsed_ns = time.perf_counter_ns() - select_started
                configs[name] = {
                    'move': list(move),
                    'value': None,
                    'completed_depth': 0,
                    'max_depth_started': 0,
                    'nodes': 0,
                    'leaves': 0,
                    'passes': 0,
                    'cutoffs': 0,
                    'stop_reason': 'book_select',
                    'stop_deadline_ns': 0,
                    'elapsed_ns': elapsed_ns,
                    'outcome_elapsed_ns': elapsed_ns,
                    'tt_stats': None,
                }
            off = configs['off']
            for name, result in configs.items():
                move_tuple = tuple(result['move']) if result['move'] is not None else None
                legal_flag = move_tuple in legal_set
                if move_tuple is None:
                    value = None
                else:
                    value = reference['values'].get(f'{move_tuple[0]},{move_tuple[1]}')
                regret = reference['best_value'] - value if value is not None else None
                if name != 'off' and result['value'] is not None and off['value'] is not None:
                    abs_diff = abs(float(result['value']) - float(off['value']))
                else:
                    abs_diff = 0.0
                result.update(
                    {
                        'condition': name,
                        'depth': depth_name,
                        'target_depth': target_depth,
                        'legal': legal_flag,
                        'reference_value': value,
                        'selected_value_for_regret': value,
                        'regret': regret,
                        'match_reference_best': (
                            move_tuple is not None
                            and f'{move_tuple[0]},{move_tuple[1]}' in reference['best_moves']
                        ),
                        'match_off': result['move'] == off['move'],
                        'value_equal_off': result['value'] == off['value'],
                        'abs_value_diff_off': abs_diff,
                    }
                )
            per_depth[depth_name] = {
                'reference': reference,
                'reference_all_at_target': all(
                    reference['completed_depths'][key] == target_depth
                    for key in reference['values']
                ),
                'reference_min_depth': min(reference['completed_depths'].values()),
                'conditions': configs,
            }
        hit1 = book1.lookup(rows, turn)
        hit4 = book4.lookup(rows, turn)
        if hit1 is None or hit4 is None:
            raise ValueError(f'stage_e_book_hit_missing: {position["key"]}')
        position_results.append(
            {
                'index': position['index'],
                'key': position['key'],
                'turn': turn,
                'rows': position['rows'],
                'legal_moves': position['legal_moves'],
                'prefix': position['prefix'],
                'game_id': position['game_id'],
                'dataset_file_index': position['dataset_file_index'],
                'book_top1': [list(item.move) for item in hit1.moves],
                'book_top4': [list(item.move) for item in hit4.moves],
                'depths': per_depth,
            }
        )
    aggregate: dict[str, Any] = {}
    for depth_name, _, _ in depth_policies:
        aggregate[depth_name] = {}
        for condition in ('off', 'order_b1', 'order_b4', 'select_b1', 'select_b4'):
            entries = [
                item['depths'][depth_name]['conditions'][condition] for item in position_results
            ]
            aggregate[depth_name][condition] = _aggregate_fixed(
                entries, reference_key='independent_per_move_fixed_depth'
            )
        aggregate[depth_name]['reference_all_at_target'] = all(
            item['depths'][depth_name]['reference_all_at_target'] for item in position_results
        )
    order_consistency = {
        depth: {
            name: {
                'match_off_rate': aggregate[depth][name]['match_off_rate'],
                'value_equal_off_count': aggregate[depth][name]['value_equal_off_count'],
                'positions': aggregate[depth][name]['positions'],
                'all_legal': aggregate[depth][name]['all_legal'],
            }
            for name in ('order_b1', 'order_b4')
        }
        for depth in aggregate
    }
    payload = _clean(
        {
            **_metadata(),
            'stage': 'E',
            'status': 'complete',
            'pilot_definition': {
                'rule': (
                    'validation splitを入力順に走査し、8手後局面でbranch4 Bookに登録があり'
                    '合法手が2手以上ある最初の24個の一意なD4キー。'
                ),
                'positions': len(pilots),
                'selection_basis': 'unique_key_first_occurrence',
            },
            'fixed_search_settings': {
                'candidate': FIXED_CANDIDATE,
                'tt': FIXED_TT.name,
                'ordering': FIXED_ORDERING,
                'reference': '各合法手を単独根としてTTなしstatic固定深度で探索した値',
            },
            'aggregate': aggregate,
            'order_consistency': order_consistency,
            'positions': position_results,
            'elapsed_seconds': time.perf_counter() - started,
        }
    )
    digest = _write_json(EVIDENCE / 'stage_e.json', payload)
    return {'stage': 'E', 'sha256': digest, 'status': payload['status']}


def _time_policy(time_mode: str) -> tuple[timed_search.ResponsePolicy, int | None, int, int]:
    if time_mode == '6.5s':
        return common.time65_policy(), 6_500_000_000, 7_000_000_000, 10_000_000_000
    if time_mode == '9.0s':
        return common.time90_policy(), None, 9_500_000_000, 10_000_000_000
    raise ValueError(f'unknown_time_mode: {time_mode}')


def stage_f(_config: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    book1, _ = _load_generated_book(1)
    book4, _ = _load_generated_book(4)
    pilots = _pilot_positions(book4, 24)[:6]
    bundle = common.ModelBundle(verify_assets=False)
    evaluator = bundle.evaluator(FIXED_CANDIDATE)
    results: list[dict[str, Any]] = []
    for position in pilots:
        rows = tuple(position['rows'])
        turn = str(position['turn'])
        legal = tuple(tuple(move) for move in position['legal_moves'])
        legal_set = set(legal)
        hit1 = book1.lookup(rows, turn)
        hit4 = book4.lookup(rows, turn)
        if hit1 is None or hit4 is None:
            raise ValueError('timed_pilot_book_hit_missing')
        top1 = tuple(item.move for item in hit1.moves[:1])
        top4 = tuple(item.move for item in hit4.moves[:4])
        for time_mode in ('6.5s', '9.0s'):
            policy, limit_ns, target_ns, external_ns = _time_policy(time_mode)
            mode_results: dict[str, Any] = {}
            stats = ai_engine.TTDiagnostics(capacity=FIXED_TT.capacity)
            for condition, preferred in (
                ('off', ()),
                ('order_b1', top1),
                ('order_b4', top4),
            ):
                condition_stats = (
                    stats
                    if condition == 'off'
                    else ai_engine.TTDiagnostics(capacity=FIXED_TT.capacity)
                )
                command_ns = time.perf_counter_ns()
                outcome = runtime.search_position(
                    rows,
                    turn,
                    legal,
                    evaluator,
                    controller=None,
                    policy=policy,
                    limit_ns=limit_ns,
                    tt=FIXED_TT,
                    tt_stats=condition_stats,
                    move_ordering=FIXED_ORDERING,
                    command_received_ns=command_ns,
                    clock=time.perf_counter_ns,
                    root_preferred_moves=preferred,
                )
                elapsed_ns = time.perf_counter_ns() - command_ns
                result = outcome.result
                move_tuple = tuple(result.move) if result.move is not None else None
                mode_results[condition] = {
                    'move': list(result.move) if result.move is not None else None,
                    'value': result.value,
                    'completed_depth': result.completed_depth,
                    'max_depth_started': result.max_depth_started,
                    'nodes': result.nodes,
                    'leaves': result.leaves,
                    'passes': result.passes,
                    'cutoffs': result.cutoffs,
                    'stop_reason': result.stop_reason,
                    'stop_deadline_ns': result.stop_deadline_ns,
                    'stop_requested_ns': result.stop_requested_ns,
                    'elapsed_ns': elapsed_ns,
                    'outcome_elapsed_ns': outcome.elapsed_ns,
                    'legal': move_tuple in legal_set,
                    'over_target_ns': elapsed_ns > target_ns,
                    'over_external_ns': elapsed_ns > external_ns,
                    'over_limit_ns': limit_ns is not None and elapsed_ns > limit_ns,
                    'within_external': elapsed_ns <= external_ns,
                    'tt_stats': asdict(condition_stats),
                }
            for condition, preferred in (('select_b1', top1), ('select_b4', top4)):
                select_started = time.perf_counter_ns()
                move = preferred[0]
                elapsed_ns = time.perf_counter_ns() - select_started
                mode_results[condition] = {
                    'move': list(move),
                    'value': None,
                    'completed_depth': 0,
                    'max_depth_started': 0,
                    'nodes': 0,
                    'leaves': 0,
                    'passes': 0,
                    'cutoffs': 0,
                    'stop_reason': 'book_select',
                    'stop_deadline_ns': 0,
                    'stop_requested_ns': None,
                    'elapsed_ns': elapsed_ns,
                    'outcome_elapsed_ns': elapsed_ns,
                    'legal': move in legal_set,
                    'over_target_ns': elapsed_ns > target_ns,
                    'over_external_ns': elapsed_ns > external_ns,
                    'over_limit_ns': limit_ns is not None and elapsed_ns > limit_ns,
                    'within_external': elapsed_ns <= external_ns,
                    'tt_stats': None,
                }
            off = mode_results['off']
            for name, item in mode_results.items():
                item.update(
                    {
                        'condition': name,
                        'time_mode': time_mode,
                        'target_ns': target_ns,
                        'external_ns': external_ns,
                        'limit_ns': limit_ns,
                        'match_off_move': item['move'] == off['move'],
                        'same_value_as_off': item['value'] == off['value'],
                        'depth_delta_vs_off': item['completed_depth'] - off['completed_depth'],
                    }
                )
            results.append(
                {
                    'position_index': position['index'],
                    'key': position['key'],
                    'turn': turn,
                    'time_mode': time_mode,
                    'conditions': mode_results,
                }
            )
    summary: dict[str, Any] = {}
    for time_mode in ('6.5s', '9.0s'):
        summary[time_mode] = {}
        selected = [item for item in results if item['time_mode'] == time_mode]
        for condition in ('off', 'order_b1', 'order_b4', 'select_b1', 'select_b4'):
            items = [item['conditions'][condition] for item in selected]
            elapsed = [item['elapsed_ns'] for item in items]
            summary[time_mode][condition] = {
                'runs': len(items),
                'all_legal': all(item['legal'] for item in items),
                'elapsed_ns_max': max(elapsed),
                'elapsed_ns_mean': statistics.fmean(elapsed),
                'target_exceed_count': sum(item['over_target_ns'] for item in items),
                'limit_exceed_count': sum(item['over_limit_ns'] for item in items),
                'external_exceed_count': sum(item['over_external_ns'] for item in items),
                'within_external_all': all(item['within_external'] for item in items),
                'completed_depths': [item['completed_depth'] for item in items],
                'selected_moves': [item['move'] for item in items],
                'match_off_move_count': sum(item['match_off_move'] for item in items),
                'same_value_as_off_count': sum(item['same_value_as_off'] for item in items),
                'stop_reasons': [item['stop_reason'] for item in items],
            }
    handoff = {
        'order_b1_time_safe': all(
            summary[mode]['order_b1']['target_exceed_count'] == 0
            and summary[mode]['order_b1']['external_exceed_count'] == 0
            for mode in summary
        ),
        'order_b4_time_safe': all(
            summary[mode]['order_b4']['target_exceed_count'] == 0
            and summary[mode]['order_b4']['external_exceed_count'] == 0
            for mode in summary
        ),
        'note': '固定深度的選択・値一致と合わせてStage Hで採否を判定する。',
    }
    payload = _clean(
        {
            **_metadata(),
            'stage': 'F',
            'status': 'complete',
            'definition': 'Stage Eのsearch_pilot_positions先頭6局面。6.5秒/9.0秒。',
            'time_contracts': {
                '6.5s': {
                    'limit_ns': 6_500_000_000,
                    'target_ns': 7_000_000_000,
                    'external_ns': 10_000_000_000,
                },
                '9.0s': {
                    'limit_ns': None,
                    'target_ns': 9_500_000_000,
                    'external_ns': 10_000_000_000,
                },
            },
            'search_settings': {
                'candidate': FIXED_CANDIDATE,
                'tt': FIXED_TT.name,
                'ordering': FIXED_ORDERING,
                'endgame': None,
                'allocation': None,
            },
            'summary': summary,
            'time_safety': handoff,
            'runs': results,
            'elapsed_seconds': time.perf_counter() - started,
        }
    )
    digest = _write_json(EVIDENCE / 'stage_f.json', payload)
    return {'stage': 'F', 'sha256': digest, 'status': payload['status']}


def _run_protocol(
    config_path: Path,
    commands: list[str],
    *,
    step_path: Path,
    peak_path: Path,
    timeout: float = 90.0,
) -> dict[str, Any]:
    env = dict(os_environ())
    env['PYTHONUTF8'] = '1'
    env['EVAL3_STEP_LOG'] = str(step_path)
    env['EVAL3_PEAK_PATH'] = str(peak_path)
    before = time.perf_counter_ns()
    completed = subprocess.run(
        [sys.executable, '-B', '-m', 'tools.book_1_player', str(config_path)],
        input='\n'.join(commands) + '\n',
        cwd=ROOT,
        env=env,
        text=True,
        encoding='utf-8',
        capture_output=True,
        timeout=timeout,
    )
    elapsed_ns = time.perf_counter_ns() - before
    lines = completed.stdout.splitlines()
    log_entries = []
    if step_path.is_file():
        log_entries = [
            json.loads(line)
            for line in step_path.read_text(encoding='utf-8').splitlines()
            if line.strip()
        ]
    peak = None
    if peak_path.is_file():
        peak = _load_json(peak_path)
    return {
        'returncode': completed.returncode,
        'stdout_lines': lines,
        'stderr': completed.stderr,
        'elapsed_ns': elapsed_ns,
        'log_entries': log_entries,
        'peak': peak,
    }


def os_environ() -> dict[str, str]:
    import os

    return dict(os.environ)


def stage_g(_config: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    book4, artifacts4 = _load_generated_book(4)
    pilots = _pilot_positions(book4, 24)
    pilot = pilots[0]
    prefix_commands = [f'play {color} {x} {y}' for color, x, y in pilot['prefix']]
    rows = tuple(pilot['rows'])
    turn = str(pilot['turn'])
    legal = {tuple(move) for move in pilot['legal_moves']}
    hit = book4.lookup(rows, turn)
    expected_top = hit.top if hit is not None else None
    if expected_top is None:
        raise ValueError('stage_g_expected_top_missing')
    config_dir = EVIDENCE / 'stage_g_configs'
    log_dir = EVIDENCE / 'stage_g_logs'
    config_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    def write_config(name: str, mode: str, book_path: Path | None) -> Path:
        book_spec: dict[str, Any] = {'mode': mode}
        if book_path is not None:
            book_spec['path'] = str(book_path)
            if book_path.is_file():
                book_spec['sha256'] = _sha256_file(book_path)
        config = {
            'candidate': FIXED_CANDIDATE,
            'time_mode': '6.5s',
            'ordering': FIXED_ORDERING,
            'tt': {
                'name': FIXED_TT.name,
                'capacity': FIXED_TT.capacity,
                'key_mode': FIXED_TT.key_mode,
                'replacement': FIXED_TT.replacement,
                'ways': FIXED_TT.ways,
                'min_probe_depth': FIXED_TT.min_probe_depth,
                'min_store_depth': FIXED_TT.min_store_depth,
                'move_ordering': FIXED_TT.move_ordering,
                'value_reuse': FIXED_TT.value_reuse,
                'iteration_reuse': FIXED_TT.iteration_reuse,
            },
            'book': book_spec,
        }
        path = config_dir / f'{name}.json'
        path.write_text(json.dumps(config, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        return path

    book_json = BOOK_DIR / 'book_b4.json'
    cases_spec: list[tuple[str, str, Path | None, list[str], str]] = [
        (
            'off_book_position',
            'off',
            None,
            ['name', *prefix_commands, 'genmove B', 'quit'],
            'normal_search',
        ),
        (
            'order_book_position',
            'order',
            book_json,
            ['name', *prefix_commands, 'genmove B', 'quit'],
            'book_hit_order',
        ),
        (
            'select_book_position',
            'select',
            book_json,
            ['name', *prefix_commands, 'genmove B', 'quit'],
            'book_select',
        ),
        (
            'select_missing_book_fallback',
            'select',
            EVIDENCE / 'books' / 'missing-book.json',
            ['name', *prefix_commands, 'genmove B', 'quit'],
            'missing_book_fallback',
        ),
        (
            'select_unregistered_position',
            'select',
            book_json,
            ['name', 'genmove B', 'quit'],
            'not_in_book_fallback',
        ),
    ]
    cases: dict[str, Any] = {}
    for case_name, mode, book_path, commands, kind in cases_spec:
        config_path = write_config(case_name, mode, book_path)
        step_path = log_dir / f'{case_name}.jsonl'
        peak_path = log_dir / f'{case_name}.peak.json'
        if step_path.exists():
            step_path.unlink()
        result = _run_protocol(
            config_path,
            commands,
            step_path=step_path,
            peak_path=peak_path,
        )
        expected_play_count = len(prefix_commands) if len(commands) > 3 else 0
        expected_lines_prefix = ['ranger', *(['OK'] * expected_play_count)]
        stdout = result['stdout_lines']
        move_text = stdout[-1] if len(stdout) == len(expected_lines_prefix) + 1 else None
        move: list[int] | None = None
        if move_text is not None:
            parts = move_text.split()
            if len(parts) == 2 and all(part.isdigit() for part in parts):
                move = [int(parts[0]), int(parts[1])]
        if kind == 'not_in_book_fallback':
            legal_for_case = {(2, 3), (3, 2), (4, 5), (5, 4)}
        else:
            legal_for_case = legal
        legal_ok = move is not None and tuple(move) in legal_for_case
        entries = result['log_entries']
        log = entries[-1] if entries else None
        checks: dict[str, Any] = {
            'returncode_zero': result['returncode'] == 0,
            'no_stderr': result['stderr'] == '',
            'stdout_prefix_ok': stdout[: len(expected_lines_prefix)] == expected_lines_prefix,
            'single_genmove_line': move_text is not None,
            'legal_move': legal_ok,
            'one_step_log': len(entries) == 1,
        }
        if log is not None:
            checks['book_mode_matches'] = log.get('book_mode') == mode
        if kind == 'normal_search':
            checks['book_hit_false'] = log is not None and log.get('book_hit') is False
            checks['book_selected_false'] = log is not None and log.get('book_selected') is False
            checks['stop_reason_not_select'] = (
                log is not None and log.get('stop_reason') != 'book_select'
            )
        elif kind == 'book_hit_order':
            checks['book_hit_true'] = log is not None and log.get('book_hit') is True
            checks['book_selected_false'] = log is not None and log.get('book_selected') is False
            checks['book_moves_nonempty'] = log is not None and len(log.get('book_moves', [])) > 0
        elif kind == 'book_select':
            checks['book_hit_true'] = log is not None and log.get('book_hit') is True
            checks['book_selected_true'] = log is not None and log.get('book_selected') is True
            checks['stop_reason_book_select'] = (
                log is not None and log.get('stop_reason') == 'book_select'
            )
            checks['move_equals_book_top'] = move is not None and tuple(move) == expected_top.move
        elif kind == 'missing_book_fallback':
            checks['book_hit_false'] = log is not None and log.get('book_hit') is False
            checks['book_selected_false'] = log is not None and log.get('book_selected') is False
            checks['fallback_reason'] = (
                log is not None and log.get('book_fallback_reason') == 'book_read_error'
            )
            checks['stop_reason_not_select'] = (
                log is not None and log.get('stop_reason') != 'book_select'
            )
        elif kind == 'not_in_book_fallback':
            checks['book_hit_false'] = log is not None and log.get('book_hit') is False
            checks['book_selected_false'] = log is not None and log.get('book_selected') is False
            checks['fallback_reason'] = (
                log is not None and log.get('book_fallback_reason') == 'not_in_book'
            )
            checks['stop_reason_not_select'] = (
                log is not None and log.get('stop_reason') != 'book_select'
            )
        cases[case_name] = {
            'mode': mode,
            'book_path': str(book_path) if book_path is not None else None,
            'kind': kind,
            'config_path': str(config_path.relative_to(ROOT)),
            'commands': commands,
            'expected_legal_moves': sorted([list(item) for item in legal_for_case]),
            'result': result,
            'parsed_move': move,
            'checks': checks,
            'passed': all(checks.values()),
        }
    payload = _clean(
        {
            **_metadata(),
            'stage': 'G',
            'status': 'complete',
            'pilot_position': {
                'index': pilot['index'],
                'key': pilot['key'],
                'turn': turn,
                'rows': pilot['rows'],
                'prefix': pilot['prefix'],
                'expected_book_top': list(expected_top.move),
            },
            'artifacts': artifacts4,
            'note': 'プロトコルsmokeのみ。本格的な予備対局・正式独立評価ではない。',
            'cases': cases,
            'all_passed': all(item['passed'] for item in cases.values()),
            'elapsed_seconds': time.perf_counter() - started,
        }
    )
    digest = _write_json(EVIDENCE / 'stage_g.json', payload)
    return {'stage': 'G', 'sha256': digest, 'status': payload['status']}


STAGES = {
    'A': stage_a,
    'B': stage_b,
    'C': stage_c,
    'D': stage_d,
    'E': stage_e,
    'F': stage_f,
    'G': stage_g,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stages', nargs='*', default=['A', 'B', 'C', 'D', 'E', 'F', 'G'])
    parser.add_argument('--clean', action='store_true', help='既存Book生成物を削除してから実行')
    args = parser.parse_args()
    stages = [str(stage).upper() for stage in args.stages]
    for stage in stages:
        if stage not in STAGES:
            raise SystemExit(f'unknown stage: {stage}')
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    if args.clean and BOOK_DIR.is_dir():
        shutil.rmtree(BOOK_DIR)
    config = _load_json(CONFIG_PATH)
    outcomes = []
    for stage in stages:
        outcome = STAGES[stage](config)
        outcomes.append(outcome)
        print(json.dumps(outcome, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
