"""Eval-1Bの年度またぎ重複排除と旧test除外の回帰。"""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import struct
from pathlib import Path

from harness import referee
from tools.eval_1_data import _game
from tools.eval_1b_data import prepare


def _record(seed: int) -> bytes:
    """配列refereeの対局をゼロ埋めのWTHORレコードにする。"""
    rng = random.Random(seed)
    rows = referee.INITIAL_ROWS
    turn = 'B'
    moves = []
    pass_count = 0
    while pass_count < 2:
        legal = referee.legal_moves(rows, turn)
        if legal:
            x, y = rng.choice(legal)
            rows = referee.apply_move(rows, turn, (x, y))
            moves.append(10 * (y + 1) + x + 1)
            pass_count = 0
        else:
            pass_count += 1
        turn = 'W' if turn == 'B' else 'B'
    return bytes([0] * 8 + moves + [0] * (60 - len(moves)))


def test_corpus_resume_excludes_prior_test_and_deduplicates_years(tmp_path: Path) -> None:
    """同一局の別年度収録を1局と数え、旧testの局を採らない。"""
    a, b = _record(1), _record(2)
    forbidden = _game(a)[0]
    prior = tmp_path / 'prior.sqlite3'
    with sqlite3.connect(prior) as old:
        old.executescript(
            'CREATE TABLE position(id TEXT,a TEXT,b TEXT,game TEXT,split TEXT);'
            'CREATE TABLE label(id TEXT,level INTEGER,rank INTEGER,move TEXT,value INTEGER,depth TEXT,nodes INTEGER);'
        )
        old.execute("INSERT INTO position VALUES('unused','0','0',?,'test')", (forbidden,))
    files = tmp_path / 'wthor'
    files.mkdir()
    header = bytearray(16)
    struct.pack_into('<I', header, 4, 2)
    header[12] = 8
    payload = bytes(header) + a + b
    collection = []
    for name in ('year1.wtb', 'year2.wtb'):
        (files / name).write_bytes(payload)
        collection.append({'name': name, 'sha256': hashlib.sha256(payload).hexdigest()})
    (tmp_path / 'sources.json').write_text(json.dumps(collection), encoding='utf-8')
    with sqlite3.connect(':memory:') as db:
        digest = hashlib.sha256(prior.read_bytes()).hexdigest()
        prepare(db, tmp_path, prior, digest)
        positions = db.execute('SELECT id,game,ply,split FROM position ORDER BY id').fetchall()
        assert len(positions) == 18
        assert len({row[0] for row in positions}) == 18
        assert {row[1] for row in positions} == {_game(b)[0]}
        assert {row[2] % 2 for row in positions} == {0, 1}
        assert len({row[3] for row in positions}) == 1
        prepare(db, tmp_path, prior, digest)
        assert (
            db.execute('SELECT id,game,ply,split FROM position ORDER BY id').fetchall() == positions
        )
