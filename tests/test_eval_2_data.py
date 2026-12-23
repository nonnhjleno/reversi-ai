"""開発用台帳の読み取り順、保護対局、分割漏洩と破損を検証する。"""

from hashlib import file_digest
import sqlite3

import pytest

from harness import referee
from reversi_player.bitboard import BitPosition
from tools import eval_2_data
from tools.eval_1b_data import _key
from tools.phase11_data import canonical

PROTECTED = 'f' * 64
TRAIN_GAME = 'a' * 64
VALIDATION_GAME = 'b' * 64
TEST_GAME = 'c' * 64


def _hash(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _boards(count):
    """合法な初期局面と各手後を固定順で作る。"""
    board = BitPosition.from_rows(referee.INITIAL_ROWS)
    turn = 'B'
    boards = []
    for _ in range(count):
        a, b = canonical(board.black, board.white)
        boards.append((a, b))
        board = board.play(turn, board.legal_moves(turn)[0])
        turn = 'W' if turn == 'B' else 'B'
    return boards


@pytest.fixture
def database(tmp_path):
    path = tmp_path / 'dataset.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript(
            'CREATE TABLE position(id TEXT PRIMARY KEY,a TEXT,b TEXT,game TEXT,split TEXT);'
            'CREATE TABLE cohort(split TEXT,seq INTEGER,id TEXT UNIQUE,PRIMARY KEY(split,seq));'
            'CREATE TABLE label(id TEXT,level INTEGER,rank INTEGER,value INTEGER,'
            'PRIMARY KEY(id,level,rank));'
        )
        records = (
            ('train', 1, PROTECTED, None),
            ('train', 2, TRAIN_GAME, 7),
            ('train', 3, TRAIN_GAME, -2),
            ('validation', 1, VALIDATION_GAME, 3),
            ('test', 1, TEST_GAME, 999),
        )
        for (split, seq, game, target), (a, b) in zip(records, _boards(5), strict=True):
            key = _key(a, b)
            db.execute(
                'INSERT INTO position VALUES(?,?,?,?,?)',
                (key, f'{a:016x}', f'{b:016x}', game, split),
            )
            db.execute('INSERT INTO cohort VALUES(?,?,?)', (split, seq, key))
            if target is not None:
                db.execute('INSERT INTO label VALUES(?,?,?,?)', (key, 5, 0, target))
    return path


def test_reads_only_development_and_excludes_entire_protected_game(database):
    before = _hash(database)
    result = eval_2_data.read_development(database, before, frozenset({PROTECTED}), 2, 1)
    assert result.database_sha256 == before == _hash(database)
    assert [item.sequence for item in result.train] == [2, 3]
    assert [item.target for item in result.train] == [7, -2]
    assert [item.target for item in result.validation] == [3]
    assert result.excluded_train == 1 and result.excluded_validation == 0
    assert all(item.game != PROTECTED for item in (*result.train, *result.validation))


def test_missing_teacher_is_not_silently_skipped(database):
    with sqlite3.connect(database) as db:
        db.execute(
            "DELETE FROM label WHERE id=(SELECT id FROM cohort WHERE split='train' AND seq=2)"
        )
    with pytest.raises(ValueError, match='missing_or_invalid_teacher'):
        eval_2_data.read_development(database, _hash(database), frozenset({PROTECTED}), 1, 1)


def test_game_overlap_and_database_hash_mismatch_fail(database):
    with pytest.raises(ValueError, match='database_hash_mismatch'):
        eval_2_data.read_development(database, '0' * 64, frozenset({PROTECTED}), 1, 1)
    with sqlite3.connect(database) as db:
        db.execute("UPDATE position SET game=? WHERE split='validation'", (TRAIN_GAME,))
    with pytest.raises(ValueError, match='development_game_overlap'):
        eval_2_data.read_development(database, _hash(database), frozenset({PROTECTED}), 1, 1)


def test_mismatched_id_split_and_cohort_gap_fail(database):
    with sqlite3.connect(database) as db:
        db.execute("UPDATE position SET a='0000000000000000' WHERE split='validation'")
    with pytest.raises(ValueError, match='position_id_mismatch'):
        eval_2_data.read_development(database, _hash(database), frozenset({PROTECTED}), 1, 1)
    with sqlite3.connect(database) as db:
        db.execute("UPDATE position SET split='validation' WHERE game=?", (TRAIN_GAME,))
    with pytest.raises(ValueError, match='invalid_cohort_sequence_or_split'):
        eval_2_data.read_development(database, _hash(database), frozenset({PROTECTED}), 1, 1)


def test_invalid_request_is_rejected(database):
    for train_count in (0, -1, True):
        with pytest.raises(ValueError, match='invalid_development_request'):
            eval_2_data.read_development(
                database, _hash(database), frozenset({PROTECTED}), train_count, 1
            )
    with pytest.raises(ValueError, match='invalid_development_request'):
        eval_2_data.read_development(database, _hash(database), frozenset({'bad'}), 1, 1)
    with pytest.raises(ValueError, match='insufficient_labeled_positions'):
        eval_2_data.read_development(database, _hash(database), frozenset({PROTECTED}), 10, 1)


def test_pending_sqlite_sidecar_is_not_ignored(database):
    sidecar = database.with_name(database.name + '-wal')
    sidecar.write_bytes(b'pending')
    with pytest.raises(ValueError, match='database_has_sidecar'):
        eval_2_data.read_development(database, _hash(database), frozenset({PROTECTED}), 1, 1)
