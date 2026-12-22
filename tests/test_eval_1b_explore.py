"""保護対局の除外と、探索境界・評価同値性の回帰。"""

import random
import sqlite3

from harness import referee
from reversi_player.bitboard import BitPosition
from reversi_player.eval_1_model import Model
from reversi_player.eval_1b_sparse import SparseModel
from tools.eval_1b_explore import _clean_training, _row_hash, _safety_positions


def test_generated_boundary_positions_match_referee() -> None:
    """合法対局から得たパスと終局を、独立refereeで区別できる。"""
    cases = _safety_positions()
    assert {row['group'] for row in cases} == {'pass', 'terminal'}
    for case in cases:
        turn = case['turn']
        assert not referee.legal_moves(case['rows'], turn)
        opposing = referee.legal_moves(case['rows'], 'W' if turn == 'B' else 'B')
        assert bool(opposing) == (case['group'] == 'pass')
    assert _row_hash({'a': 1, 'b': 2}) == _row_hash({'b': 2, 'a': 1})
    assert _row_hash({'a': 1, 'b': 2}) != _row_hash({'a': 1, 'b': 3})


def test_refit_discards_entire_protected_game() -> None:
    """同値局面だけでなく同一対局の教師済み局面も除外する。"""
    board = BitPosition.from_rows(referee.INITIAL_ROWS)
    with sqlite3.connect(':memory:') as db:
        db.executescript(
            'CREATE TABLE position(id TEXT PRIMARY KEY,a TEXT,b TEXT,game TEXT);'
            'CREATE TABLE label(id TEXT,level INTEGER,rank INTEGER,value INTEGER);'
            'CREATE TABLE cohort(split TEXT,seq INTEGER,id TEXT);'
        )
        rows = [
            ('train', i + 1, key, game)
            for i, (key, game) in enumerate(
                [('p0', 'protected'), ('p1', 'clean'), ('p2', 'protected'), ('p3', 'later')]
            )
        ]
        rows.extend(('validation', i + 1, f'v{i}', 'validation-game') for i in range(2048))
        db.executemany('INSERT INTO cohort VALUES(?,?,?)', (r[:3] for r in rows))
        db.executemany(
            'INSERT INTO position VALUES(?,?,?,?)',
            ((key, f'{board.black:016x}', f'{board.white:016x}', game) for _, _, key, game in rows),
        )
        db.executemany('INSERT INTO label VALUES(?,5,0,0)', ((r[2],) for r in rows))
        train, val = _clean_training(db, 3, ['protected'])
        assert train.games == ['clean']
        assert len(val.y) == 2048
        assert db.execute('SELECT COUNT(*) FROM main.cohort').fetchone()[0] == len(rows)


def test_sparse_model_matches_existing_values_with_both_colors() -> None:
    """空き・色・係数のゼロ位置を変え、マスク共有と通常評価を照合する。"""
    rng = random.Random(20261222)
    for _ in range(5):
        table = tuple(
            tuple(rng.choice((0, 0, 0, rng.randrange(-200, 201))) for _ in range(12))
            for _ in range(65)
        )
        model = Model(table)
        sparse = SparseModel(table)
        rows = referee.INITIAL_ROWS
        turn = 'B'
        for _ in range(65):
            board = BitPosition.from_rows(rows)
            for color in ('B', 'W'):
                assert sparse(board, color) == model(board, color)
                mask = board.legal_mask(color)
                assert sparse.unrolled(board, color, mask) == model.unrolled(board, color, mask)
            legal = referee.legal_moves(rows, turn)
            if legal:
                rows = referee.apply_move(rows, turn, rng.choice(legal))
            turn = 'W' if turn == 'B' else 'B'
