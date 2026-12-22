"""WTHOR棋譜を検証し、局面と外部教師値を再開可能な台帳へ保存する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import msvcrt
import os
import random
import re
import sqlite3
import struct
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter

from harness.referee import INITIAL_ROWS
from reversi_player.bitboard import BitPosition
from tools.phase11_data import canonical

_WTHOR_HASH = 'cfb0a86eac305d3de8399a600de99241bd0f0ddceb9431381c70a471281494fb'
_ENGINE_HASH = 'bd15d5eab5b10ebdd5651ac1627caa49075ecad3659a1cdd5fab80a0b5adf7b9'
_EVAL_HASH = '0a8acbcbc23067933627f1bcc83c3f7ae6b7ff3e603d174a3364271fcaeeef2f'
_ORDER_HASH = 'bd908885e8bb85e72a9be2b0399f8ca52ed40a138bcaaecca3d13710945b9a93'
_SEED = 20261222
_BLOCK = 32
_ROW = re.compile(
    r'^\|\s*(\d+)\s*\|\s*(\d+@\d+(?:\.\d+)?%)\s*\|\s*([a-h][1-8])\s*\|'
    r'\s*([+-]?\d+)\s*\|[^|]+\|\s*(\d+)\s*\|[^|]+\|'
)


def _checked(path: Path, expected: str) -> bytes:
    """入力の由来を固定し、別版への意図しない切り替えを拒否する。"""
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f'hash mismatch: {path}')
    return data


def _game(raw: bytes) -> tuple[str, list[tuple[int, int, int]], int]:
    """パスを補い、合法性と終局を確認して手番基準の盤面列を返す。"""
    board = BitPosition.from_rows(INITIAL_ROWS)
    turn, other = 'B', 'W'
    positions: list[tuple[int, int, int]] = []
    for encoded in raw[8:]:
        if encoded == 0:
            break
        y, x = divmod(encoded, 10)
        if not (1 <= x <= 8 and 1 <= y <= 8):
            raise ValueError(f'invalid coordinate: {encoded}')
        if not board.legal_mask(turn):
            turn, other = other, turn
        move = (x - 1, y - 1)
        if not board.legal_mask(turn) & (1 << (move[1] * 8 + move[0])):
            raise ValueError(f'illegal coordinate: {encoded}')
        if turn == 'B':
            positions.append((board.black, board.white, 1))
        else:
            positions.append((board.white, board.black, -1))
        board = board.play(turn, move)
        turn, other = other, turn
    if board.legal_mask('B') or board.legal_mask('W'):
        raise ValueError('unfinished game')
    game_key = hashlib.sha256(
        b''.join(struct.pack('<QQ', *canonical(a, b)) for a, b, _ in positions)
    ).hexdigest()
    return game_key, positions, board.black.bit_count() - board.white.bit_count()


def _ingest(db: sqlite3.Connection, data: bytes) -> None:
    """記録番号を乱順化し、局と無向D4キーの分割を固定する。"""
    count = struct.unpack_from('<I', data, 4)[0]
    if len(data) != 16 + count * 68 or data[12] != 8:
        raise ValueError('invalid WTHOR header')
    numbers = list(range(count))
    random.Random(_SEED).shuffle(numbers)
    seen_games: set[str] = set()
    seen_boards: set[str] = set()
    with db:
        for number in numbers:
            raw = data[16 + 68 * number : 84 + 68 * number]
            try:
                game, positions, margin = _game(raw)
            except ValueError as error:
                db.execute('INSERT INTO rejected VALUES (?, ?)', (number, str(error)))
                continue
            if game in seen_games:
                continue
            seen_games.add(game)
            bucket = int(game[:8], 16) % 10
            split = 'train' if bucket < 8 else ('validation' if bucket == 8 else 'test')
            for ply in (21, 33, 45, 53):
                if ply >= len(positions):
                    continue
                player, opponent, sign = positions[ply]
                a, b = canonical(player, opponent)
                key = '%016x%016x' % min((a, b), canonical(b, a))
                if key in seen_boards:
                    continue
                seen_boards.add(key)
                db.execute(
                    'INSERT INTO position VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (
                        key,
                        f'{a:016x}',
                        f'{b:016x}',
                        number,
                        game,
                        split,
                        ply,
                        sign * margin,
                        raw[6],
                    ),
                )
        db.execute("INSERT INTO metadata VALUES ('input_sha256', ?)", (_WTHOR_HASH,))


def _board(a: str, b: str) -> tuple[str, set[str]]:
    """教師用の手番正規化盤面と照合用合法手を生成する。"""
    player, opponent = int(a, 16), int(b, 16)
    board = BitPosition(player, opponent)
    text = ''.join(
        'X' if player & (1 << i) else 'O' if opponent & (1 << i) else '-' for i in range(64)
    )
    mask = board.legal_mask('B')
    moves = {f'{chr(97 + i % 8)}{1 + i // 8}' for i in range(64) if mask & (1 << i)}
    return text, moves


def _teach(
    db: sqlite3.Connection,
    exe: Path,
    level: int,
    limit: int,
    evidence: Path,
    selected: set[str] | None = None,
    *,
    block_size: int = _BLOCK,
) -> None:
    """固定設定で未計算分だけ検索し、出力と全合法手の対応を照合する。"""
    if block_size < 1:
        raise ValueError('invalid teacher batch size')
    if selected is not None and not selected:
        return
    query = (
        'SELECT id, a, b FROM position WHERE NOT EXISTS '
        '(SELECT 1 FROM label WHERE position.id=label.id AND level=?)'
    )
    parameters: list[int | str] = [level]
    if selected is not None:
        query += ' AND id IN (SELECT value FROM json_each(?))'
        parameters.append(json.dumps(sorted(selected)))
    parameters.append(limit)
    queries = db.execute(query + ' ORDER BY game_no, ply LIMIT ?', parameters).fetchall()
    argv = [
        str(exe),
        '-nobook',
        '-t',
        '1',
        '-l',
        str(level),
        '-hash',
        '25',
        '-noautopass',
        '-noboard',
    ]
    with (evidence / 'progress.jsonl').open('x', encoding='utf-8') as progress:
        progress.write(
            json.dumps({'pid': os.getpid(), 'level': level, 'planned': len(queries)}) + '\n'
        )
    began = perf_counter()
    for start in range(0, len(queries), block_size):
        batch = queries[start : start + block_size]
        boards = [_board(a, b) for _, a, b in batch]
        commands = ''.join(
            f'clearcache\nsetboard {board} X\nhint {len(moves)}\n' for board, moves in boards
        )
        prefix = evidence / f'{level}-{batch[0][0]}-{start}'
        input_text = commands + 'quit\n'
        prefix.with_suffix('.json').write_text(
            json.dumps({'argv': argv, 'ids': [row[0] for row in batch], 'stdin': input_text}),
            encoding='utf-8',
        )
        stdout = prefix.with_suffix('.stdout')
        stderr = prefix.with_suffix('.stderr')
        status = prefix.with_suffix('.exit.txt')
        with stdout.open('xb') as out, stderr.open('xb') as err:
            try:
                result = subprocess.run(
                    argv,
                    cwd=exe.parent,
                    input=input_text,
                    text=True,
                    encoding='utf-8',
                    stdout=out,
                    stderr=err,
                    timeout=120,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                status.write_text('timeout\n', encoding='utf-8')
                raise
        status.write_text(f'exit_code={result.returncode}\n', encoding='utf-8')
        result.check_returncode()
        output = stdout.read_text(encoding='utf-8', errors='replace')
        errors = stderr.read_text(encoding='utf-8', errors='replace')
        if '[ERROR]' in errors or '[ERROR]' in output:
            raise ValueError(f'teacher error: {prefix}')
        rows = [m.groups() for line in output.splitlines() if (m := _ROW.match(line.lstrip('> ')))]
        if len(rows) != sum(len(moves) for _, moves in boards):
            raise ValueError(f'teacher row count mismatch: {prefix}')
        offset = 0
        with db:
            for (key, _, _), (_, moves) in zip(batch, boards, strict=True):
                records = rows[offset : offset + len(moves)]
                offset += len(moves)
                if {record[2] for record in records} != moves:
                    raise ValueError(f'teacher move mismatch: {prefix} for {key}')
                for rank, (observed_level, depth, move, value, nodes) in enumerate(records):
                    if int(observed_level) != level or not -64 <= int(value) <= 64:
                        raise ValueError(f'teacher setting or score mismatch: {prefix} for {key}')
                    db.execute(
                        'INSERT INTO label VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (key, level, rank, move, int(value), depth, int(nodes)),
                    )

        done = start + len(batch)
        elapsed = perf_counter() - began
        with (evidence / 'progress.jsonl').open('a', encoding='utf-8') as progress:
            progress.write(
                json.dumps(
                    {
                        'done': done,
                        'elapsed_seconds': elapsed,
                        'estimated_remaining_seconds': (len(queries) - done) * elapsed / done,
                    }
                )
                + '\n'
            )


def main() -> None:
    """台帳を構築して、要求された範囲を教師で評価する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--teacher', type=Path)
    parser.add_argument('--level', type=int, default=5)
    parser.add_argument('--limit', type=int, default=0)
    options = parser.parse_args()
    root = options.directory.resolve()
    raw = _checked(root / 'WTH_2024.wtb', _WTHOR_HASH)
    with (root / 'pilot.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        with sqlite3.connect(root / 'pilot.sqlite3') as db:
            _run(db, raw, root, options)


def _run(db: sqlite3.Connection, raw: bytes, root: Path, options: argparse.Namespace) -> None:
    """排他ロックを持つ実行から、取り込みと教師生成を行う。"""
    db.executescript(
        'CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value TEXT);'
        'CREATE TABLE IF NOT EXISTS rejected (game_no INTEGER PRIMARY KEY, reason TEXT);'
        'CREATE TABLE IF NOT EXISTS position (id TEXT PRIMARY KEY, a TEXT, b TEXT, game_no INTEGER, '
        'game TEXT, split TEXT, ply INTEGER, final_margin INTEGER, wthor_black_result INTEGER);'
        'CREATE TABLE IF NOT EXISTS label (id TEXT, level INTEGER, rank INTEGER, move TEXT, '
        'value INTEGER, depth TEXT, nodes INTEGER, PRIMARY KEY (id, level, rank));'
    )
    if not db.execute('SELECT COUNT(*) FROM metadata').fetchone()[0]:
        _ingest(db, raw)
    if options.teacher and options.limit:
        exe = options.teacher.resolve()
        _checked(exe, _ENGINE_HASH)
        _checked(exe.parent / 'resources/eval.egev2', _EVAL_HASH)
        _checked(exe.parent / 'resources/eval_move_ordering_end.egev', _ORDER_HASH)
        evidence = root / 'teacher'
        evidence.mkdir(exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix='batch-', dir=evidence))
        _teach(db, exe, options.level, options.limit, run)
    print(
        db.execute(
            'SELECT split, COUNT(DISTINCT game), COUNT(*) FROM position GROUP BY split'
        ).fetchall()
    )
    print(db.execute('SELECT reason, COUNT(*) FROM rejected GROUP BY reason').fetchall())
    print(
        db.execute(
            'SELECT level, COUNT(DISTINCT id), COUNT(*), SUM(nodes) FROM label GROUP BY level'
        ).fetchall()
    )


if __name__ == '__main__':
    main()
