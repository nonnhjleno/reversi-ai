"""保護対局の固定、分割漏洩監査と保護ゲーム全体の除外を検証する。"""

from __future__ import annotations

from hashlib import file_digest, sha256
import json
import sqlite3

import pytest

from harness import referee
from reversi_player.bitboard import BitPosition
from tools import eval_2_protect
from tools.eval_1b_data import _key
from tools.phase11_data import canonical, symmetries

PROTECTED = 'f' * 64
TRAIN_GAME = 'a' * 64
GA_GAME = 'b' * 64
VALIDATION_GAME = 'c' * 64
TEST_GAME = 'd' * 64


def _hash(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _boards(count):
    """合法な初期局面と各手後を固定順で作る。"""
    board = BitPosition.from_rows(referee.INITIAL_ROWS)
    turn = 'B'
    boards = []
    for _ in range(count):
        boards.append(canonical(board.black, board.white))
        board = board.play(turn, board.legal_moves(turn)[0])
        turn = 'W' if turn == 'B' else 'B'
    return boards


def _move_name(move):
    return f'{chr(97 + move[0])}{move[1] + 1}'


def _write_json(path, value):
    raw = json.dumps(value, ensure_ascii=True).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def _build_database(path):
    boards = _boards(7)
    with sqlite3.connect(path) as db:
        db.executescript(
            'CREATE TABLE position(id TEXT PRIMARY KEY,a TEXT,b TEXT,game TEXT,split TEXT,ply INTEGER);'
            'CREATE TABLE cohort(split TEXT,seq INTEGER,id TEXT UNIQUE,PRIMARY KEY(split,seq));'
            'CREATE TABLE label(id TEXT,level INTEGER,rank INTEGER,move TEXT,value INTEGER,'
            'PRIMARY KEY(id,level,rank));'
        )
        records = (
            ('train', 1, PROTECTED, boards[0]),
            ('train', 2, TRAIN_GAME, boards[1]),
            ('train', 3, GA_GAME, boards[2]),
            ('validation', 1, VALIDATION_GAME, boards[3]),
            ('test', 1, TEST_GAME, boards[4]),
        )
        for split, seq, game, (a, b) in records:
            key = _key(a, b)
            db.execute(
                'INSERT INTO position VALUES(?,?,?,?,?,?)',
                (key, f'{a:016x}', f'{b:016x}', game, split, 0),
            )
            db.execute('INSERT INTO cohort VALUES(?,?,?)', (split, seq, key))
            for rank, move in enumerate(BitPosition(a, b).legal_moves('B')):
                db.execute(
                    'INSERT INTO label VALUES(?,?,?,?,?)',
                    (key, 5, rank, _move_name(move), 10 - rank),
                )
    return path, boards


def _write_population(path, positions, protected_regression):
    return _write_json(
        path,
        {
            'protected_regression_games': protected_regression,
            'positions': positions,
        },
    )


def _write_analysis(path, entries, *, formal=False):
    return _write_json(
        path,
        {'formal_independent_evaluation': formal, 'entries': entries},
    )


@pytest.fixture
def assets(tmp_path):
    path, boards = _build_database(tmp_path / 'dataset.sqlite3')
    population = tmp_path / 'population.json'
    positions = [{'id': _key(*boards[3]), 'group': 'early'}]
    groups = ['game-analysis'] * 56 + ['pass'] * 8 + ['terminal'] * 16 + ['other'] * 143
    positions.extend(
        {'id': f'synthetic-{index:03d}', 'group': group} for index, group in enumerate(groups)
    )
    population_sha = _write_population(population, positions, {'REG-0040': TRAIN_GAME})
    analysis = tmp_path / 'analysis.json'
    entries = [
        {
            'entry_id': 'REG-0001',
            'board': list(BitPosition(*boards[2]).to_rows()),
            'turn': 'B',
        },
        {
            'entry_id': 'REG-0002',
            'board': list(BitPosition(*boards[6]).to_rows()),
            'turn': 'B',
        },
    ]
    analysis_sha = _write_analysis(analysis, entries)
    return {
        'database': path,
        'population': population,
        'population_sha': population_sha,
        'analysis': analysis,
        'analysis_sha': analysis_sha,
        'boards': boards,
        'positions': positions,
        'entries': entries,
    }


def _collect(assets, **overrides):
    arguments = {
        'database': assets['database'],
        'database_sha256': _hash(assets['database']),
        'population': assets['population'],
        'population_sha256': assets['population_sha'],
        'game_analysis': assets['analysis'],
        'game_analysis_sha256': assets['analysis_sha'],
    }
    arguments.update(overrides)
    return eval_2_protect.collect_protected_games(**arguments)


def test_audit_ledger_counts_and_rejects_corruption(assets, tmp_path):
    path = assets['database']
    result = eval_2_protect.audit_ledger(path, _hash(path))
    assert result['positions'] == 5
    assert result['games'] == 5
    assert result['positions_by_split'] == {'test': 1, 'train': 3, 'validation': 1}
    assert result['games_by_split'] == {'test': 1, 'train': 3, 'validation': 1}
    assert result['cohort_counts'] == {'test': 1, 'train': 3, 'validation': 1}
    assert result['labeled_level5_positions_by_split'] == {
        'test': 1,
        'train': 3,
        'validation': 1,
    }
    assert result['game_split_overlaps'] == 0
    assert result['id_mismatches'] == 0
    with pytest.raises(ValueError, match='invalid_database_hash'):
        eval_2_protect.audit_ledger(path, 'bad')
    with pytest.raises(ValueError, match='database_hash_mismatch'):
        eval_2_protect.audit_ledger(path, '0' * 64)
    sidecar = path.with_name(path.name + '-wal')
    sidecar.write_bytes(b'pending')
    with pytest.raises(ValueError, match='database_has_sidecar'):
        eval_2_protect.audit_ledger(path, _hash(path))
    sidecar.unlink()

    mutations = (
        (
            "UPDATE position SET a='0000000000000000' WHERE split='validation'",
            'position_id_mismatch',
        ),
        ("UPDATE position SET game='bad' WHERE split='validation'", 'invalid_game_id'),
        ("UPDATE position SET split='other' WHERE split='validation'", 'invalid_position_split'),
        ("UPDATE position SET split='train' WHERE split='validation'", 'cohort_split_mismatch'),
        ('UPDATE position SET game=? WHERE game=?', 'game_split_overlap'),
        ("UPDATE position SET ply=-1 WHERE split='test'", 'invalid_ply'),
    )
    arguments = (
        (),
        (),
        (),
        (),
        (TRAIN_GAME, TEST_GAME),
        (),
    )
    for index, (mutation, message) in enumerate(mutations):
        copy = tmp_path / f'mutated-{index}.sqlite3'
        _build_database(copy)
        with sqlite3.connect(copy) as db:
            db.execute(mutation, arguments[index])
        with pytest.raises(ValueError, match=message):
            eval_2_protect.audit_ledger(copy, _hash(copy))


def test_collect_protected_games_groups_games_and_origins(assets):
    database_hash = _hash(assets['database'])
    result = _collect(assets)
    assert result.database_sha256 == database_hash
    assert result.games == (TRAIN_GAME, GA_GAME, VALIDATION_GAME)
    assert result.origins == (
        (TRAIN_GAME, ('population-protected-regression',)),
        (GA_GAME, ('game-analysis-regression',)),
        (VALIDATION_GAME, ('eval-1b-exploration',)),
    )
    assert result.exploration_games == (VALIDATION_GAME,)
    assert result.game_analysis_games == (GA_GAME,)
    stats = result.stats
    assert stats['population_positions'] == 224
    assert stats['population_matched_positions'] == 1
    assert stats['population_unmatched_synthetic'] == 223
    assert stats['population_unmatched_groups'] == {
        'game-analysis': 56,
        'other': 143,
        'pass': 8,
        'terminal': 16,
    }
    assert stats['exploration_games'] == 1
    assert stats['game_analysis_entries'] == 2
    assert stats['game_analysis_matched_entries'] == 1
    assert stats['game_analysis_matches'] == {
        'REG-0001': {
            'game': GA_GAME,
            'split': 'train',
            'position_id': _key(*assets['boards'][2]),
        }
    }
    assert stats['game_analysis_games'] == 1
    assert stats['protected_games'] == 3
    assert stats['protected_positions_by_split'] == {'train': 2, 'validation': 1}


def test_collect_protected_games_rejects_bad_inputs_and_sidecars(assets, tmp_path):
    path = assets['database']
    database_hash = _hash(path)
    with pytest.raises(ValueError, match='invalid_population_hash'):
        _collect(assets, population_sha256='bad')
    with pytest.raises(ValueError, match='population_hash_mismatch'):
        _collect(assets, population_sha256='0' * 64)
    with pytest.raises(ValueError, match='invalid_game_analysis_hash'):
        _collect(assets, game_analysis_sha256='bad')
    with pytest.raises(ValueError, match='game_analysis_hash_mismatch'):
        _collect(assets, game_analysis_sha256='0' * 64)

    short = tmp_path / 'short.json'
    positions = assets['positions'][:-1]
    short_sha = _write_population(short, positions, {'REG-0040': TRAIN_GAME})
    with pytest.raises(ValueError, match='unexpected_population_size'):
        _collect(assets, population=short, population_sha256=short_sha)

    bad_regression = tmp_path / 'bad-regression.json'
    bad_regression_sha = _write_population(
        bad_regression, assets['positions'], {'REG-0040': VALIDATION_GAME}
    )
    with pytest.raises(ValueError, match='invalid_population_protected_game'):
        _collect(
            assets,
            population=bad_regression,
            population_sha256=bad_regression_sha,
        )

    train_population = tmp_path / 'train-population.json'
    train_positions = [
        {'id': _key(*assets['boards'][1]), 'group': 'early'},
        *assets['positions'][1:],
    ]
    train_sha = _write_population(train_population, train_positions, {'REG-0040': TRAIN_GAME})
    with pytest.raises(ValueError, match='exploration_position_outside_validation'):
        _collect(assets, population=train_population, population_sha256=train_sha)

    no_group = tmp_path / 'no-group.json'
    missing_group = [{'id': 'synthetic-000'}, *assets['positions'][1:]]
    no_group_sha = _write_population(no_group, missing_group, {'REG-0040': TRAIN_GAME})
    with pytest.raises(ValueError, match='invalid_population_group'):
        _collect(assets, population=no_group, population_sha256=no_group_sha)

    formal = tmp_path / 'formal.json'
    formal_sha = _write_analysis(formal, assets['entries'], formal=True)
    with pytest.raises(ValueError, match='invalid_protected_asset_format'):
        _collect(assets, game_analysis=formal, game_analysis_sha256=formal_sha)

    broken_entry = tmp_path / 'broken-entry.json'
    broken_sha = _write_analysis(broken_entry, [{'entry_id': 'REG-0001', 'turn': 'B'}])
    with pytest.raises(ValueError, match='invalid_game_analysis_entry'):
        _collect(assets, game_analysis=broken_entry, game_analysis_sha256=broken_sha)

    sidecar = path.with_name(path.name + '-wal')
    sidecar.write_bytes(b'pending')
    with pytest.raises(ValueError, match='database_has_sidecar'):
        _collect(assets, database_sha256=database_hash)
    sidecar.unlink()


def test_audit_exclusion_removes_whole_game_and_reports_hash(assets):
    path = assets['database']
    database_hash = _hash(path)
    train = eval_2_protect.audit_exclusion(path, database_hash, frozenset({PROTECTED}), 'train')
    assert train['split'] == 'train'
    assert train['total_positions'] == 3
    assert train['labeled_level5_positions'] == 3
    assert train['protected_positions'] == 1
    assert train['available_labeled_positions'] == 2
    assert train['selected_positions'] == 2
    assert train['reader_excluded_positions'] == 1
    assert train['selected_games'] == 2
    assert train['leaked_positions'] == 0
    assert len(train['selection_sha256']) == 64
    validation = eval_2_protect.audit_exclusion(
        path, database_hash, frozenset({PROTECTED}), 'validation'
    )
    assert validation['protected_positions'] == 0
    assert validation['available_labeled_positions'] == 1
    assert validation['selected_positions'] == 1
    assert validation['selected_games'] == 1
    assert validation['leaked_positions'] == 0
    with pytest.raises(ValueError, match='invalid_exclusion_split'):
        eval_2_protect.audit_exclusion(path, database_hash, frozenset({PROTECTED}), 'test')
    with pytest.raises(ValueError, match='empty_protected_games'):
        eval_2_protect.audit_exclusion(path, database_hash, frozenset(), 'train')


def test_position_key_is_invariant_under_d4_and_color_swap(assets):
    a, b = assets['boards'][2]
    board = BitPosition(a, b)
    expected = eval_2_protect._position_key(board)
    for index in range(8):
        transformed = BitPosition(symmetries(a)[index], symmetries(b)[index])
        assert eval_2_protect._position_key(transformed) == expected
    assert eval_2_protect._position_key(BitPosition(b, a)) == expected
