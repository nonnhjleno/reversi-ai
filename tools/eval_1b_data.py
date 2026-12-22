"""Eval-1Bの棋譜コホートと教師台帳を作る。"""

from __future__ import annotations

import json
import random
import sqlite3
import struct
from hashlib import sha256
from pathlib import Path
from typing import cast

from tools.eval_1_data import _checked, _game
from tools.phase11_data import canonical


def _key(a: int, b: int) -> str:
    """手番を反転したD4同値局面にも共通するIDを返す。"""
    return '%016x%016x' % min((a, b), canonical(b, a))


def _positions(
    db: sqlite3.Connection,
    raw: bytes,
    name: str,
    source_index: int,
    forbidden: set[str],
) -> None:
    """公式棋譜1ファイルを全局検証し、層別に抽出する。"""
    count = struct.unpack_from('<I', raw, 4)[0]
    if len(raw) != 16 + count * 68 or raw[12] not in (0, 8):
        raise ValueError(f'invalid WTHOR archive: {name}')
    for index in range(count):
        record = raw[16 + index * 68 : 84 + index * 68]
        number = source_index * 1_000_000 + index
        try:
            game, plies, margin = _game(record)
        except ValueError as failure:
            db.execute('INSERT INTO rejected VALUES(?,?,?)', (name, index, str(failure)))
            continue
        if (
            game in forbidden
            or not db.execute(
                'INSERT OR IGNORE INTO game VALUES(?,?,?)', (game, name, index)
            ).rowcount
        ):
            continue
        bucket = int(game[:8], 16) % 10
        split = 'train' if bucket < 8 else ('validation' if bucket == 8 else 'test')
        rng = random.Random('eval1b-20261222:' + game)
        for lo, hi in ((14, 28), (28, 43), (43, 59)):
            for parity in (0, 1):
                pool = [ply for ply in range(lo, min(hi, len(plies))) if ply % 2 == parity]
                for ply in sorted(rng.sample(pool, min(3, len(pool)))):
                    player, rival, sign = plies[ply]
                    a, b = canonical(player, rival)
                    key = _key(a, b)
                    order = sha256(('eval1b:' + key).encode()).hexdigest()
                    db.execute(
                        'INSERT OR IGNORE INTO position VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (
                            key,
                            f'{a:016x}',
                            f'{b:016x}',
                            number,
                            game,
                            split,
                            ply,
                            sign * margin,
                            record[6],
                            order,
                        ),
                    )


def _reuse(db: sqlite3.Connection, previous: sqlite3.Connection) -> int:
    """旧train/validationラベルから手番・盤面向き・分割が一致するものだけ複写する。"""
    before = db.total_changes
    for row in previous.execute(
        'SELECT p.id,p.a,p.b,p.split,l.level,l.rank,l.move,l.value,l.depth,l.nodes '
        'FROM position p JOIN label l USING(id) WHERE p.split<>? AND l.level=5',
        ('test',),
    ):
        key, a, b, split, *label = row
        if db.execute(
            'SELECT 1 FROM position WHERE id=? AND a=? AND b=? AND split=?', (key, a, b, split)
        ).fetchone():
            db.execute('INSERT OR IGNORE INTO label VALUES(?,?,?,?,?,?,?)', (key, *label))
    return db.total_changes - before


def prepare(db: sqlite3.Connection, root: Path, prior: Path, prior_digest: str) -> None:
    """ファイル境界で確定し、全データの固定順序と監査情報を作る。"""
    manifest = (root / 'sources.json').read_bytes()
    sources = cast(list[dict[str, str]], json.loads(manifest))
    _checked(prior, prior_digest)
    db.executescript(
        'CREATE TABLE IF NOT EXISTS source(name TEXT PRIMARY KEY,sha256 TEXT);'
        'CREATE TABLE IF NOT EXISTS metadata(name TEXT PRIMARY KEY,value TEXT);'
        'CREATE TABLE IF NOT EXISTS game(id TEXT PRIMARY KEY,file TEXT,record_no INTEGER);'
        'CREATE TABLE IF NOT EXISTS rejected(file TEXT, record_no INTEGER, reason TEXT, PRIMARY KEY(file,record_no));'
        'CREATE TABLE IF NOT EXISTS position(id TEXT PRIMARY KEY,a TEXT,b TEXT,game_no INTEGER,game TEXT,'
        'split TEXT,ply INTEGER,final_margin INTEGER,wthor_black_result INTEGER,ord TEXT);'
        'CREATE TABLE IF NOT EXISTS label(id TEXT,level INTEGER,rank INTEGER,move TEXT,value INTEGER,'
        'depth TEXT,nodes INTEGER,PRIMARY KEY(id,level,rank));'
    )
    fingerprint = sha256(manifest).hexdigest()
    setting = db.execute("SELECT value FROM metadata WHERE name='sources'").fetchone()
    if setting and setting != (fingerprint,):
        raise ValueError('source manifest changed')
    with db:
        db.execute("INSERT OR IGNORE INTO metadata VALUES('sources',?)", (fingerprint,))
    with sqlite3.connect(f'{prior.as_uri()}?mode=ro', uri=True) as previous:
        forbidden = {
            game
            for (game,) in previous.execute("SELECT DISTINCT game FROM position WHERE split='test'")
        }
        # 古いtestの対局と、別対局に現れた同じ局面を両方除外する。
        db.execute('CREATE TEMP TABLE IF NOT EXISTS excluded(id TEXT PRIMARY KEY)')
        db.executemany(
            'INSERT OR IGNORE INTO excluded VALUES(?)',
            previous.execute("SELECT id FROM position WHERE split='test'"),
        )
        for offset, asset in enumerate(sources):
            name = asset['name']
            if Path(name).name != name:
                raise ValueError('invalid source filename')
            raw = _checked(root / 'wthor' / name, asset['sha256'])
            if db.execute('SELECT 1 FROM source WHERE name=?', (name,)).fetchone():
                continue
            with db:
                _positions(db, raw, name, offset, forbidden)
                db.execute('DELETE FROM position WHERE id IN (SELECT id FROM excluded)')
                db.execute('INSERT INTO source VALUES(?,?)', (name, asset['sha256']))
        if not db.execute("SELECT 1 FROM metadata WHERE name='pool_ready'").fetchone():
            with db:
                reused = _reuse(db, previous)
                db.execute(
                    'CREATE TABLE cohort(split TEXT,seq INTEGER,id TEXT UNIQUE,PRIMARY KEY(split,seq))'
                )
                db.execute(
                    'INSERT INTO cohort SELECT split, ROW_NUMBER() OVER(PARTITION BY split ORDER BY stratum_rank,ord), id '
                    'FROM (SELECT id,split,ord,ROW_NUMBER() OVER(PARTITION BY split,ply ORDER BY ord) stratum_rank FROM position)'
                )
                overlap = db.execute(
                    'SELECT COUNT(*) FROM (SELECT game FROM position GROUP BY game HAVING COUNT(DISTINCT split)>1)'
                ).fetchone()[0]
                excluded = db.execute(
                    'SELECT COUNT(*) FROM position JOIN excluded USING(id)'
                ).fetchone()[0]
                if overlap or excluded:
                    raise ValueError('cohort leakage')
                db.execute("INSERT INTO metadata VALUES('pool_ready',?)", (str(reused),))
    counts = db.execute(
        'SELECT split,ply,COUNT(*),COUNT(DISTINCT game) FROM position GROUP BY split,ply ORDER BY split,ply'
    ).fetchall()
    print(f'cohorts_by_ply={json.dumps(counts)}', flush=True)
