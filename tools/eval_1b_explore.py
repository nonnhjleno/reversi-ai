"""Eval-1Bの段階別・時間制限探索を検証し、局面ごとに再開する。"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import random
import sqlite3
import statistics
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path
from time import perf_counter
from typing import TypedDict, cast
from uuid import uuid4

import numpy as np

from harness import referee
from reversi_player.bitboard import BitPosition
from reversi_player.eval_1_model import _SCALE, Model
from tools import eval_1_bench, eval_1_train
from tools.eval_1_data import _ENGINE_HASH, _EVAL_HASH, _ORDER_HASH, _checked, _teach
from tools.eval_1b import _load
from tools.eval_1b_data import _key
from tools.experiment_environment import PowerPolicy, read_power, stop_reason
from tools.phase7_longrun_os import child, identity, lease, replace_json
from tools.phase11_data import canonical
from tools.search_quality import exact_endgame

_RULE = 'eval-1b-h-20261222-01'
_TIERS = ((14, 28, 'early'), (28, 43, 'middle'), (43, 59, 'late'))
_TAGS = ('w0', 'w0-s5', 'eval1-l3-s5', 'eval1b-s5')
_IMPLEMENTATION = ('A', 'B', 'D', 'D')


class Position(TypedDict):
    """盤面・対象コホートと比較条件を凍結する。"""

    id: str
    rows: list[str]
    turn: str
    group: str
    timed: bool
    empties: int


def _sha(file: Path) -> str:
    """証拠のSHA-256を返す。"""
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _pos(key: str, board: BitPosition, turn: str, group: str, timed: bool) -> Position:
    """Bitboardの不変盤面を手番情報つきで保存する。"""
    return {
        'id': key,
        'rows': list(board.to_rows()),
        'turn': turn,
        'group': group,
        'timed': timed,
        'empties': 64 - (board.black | board.white).bit_count(),
    }


def _safety_positions() -> list[Position]:
    """独立配列refereeの合法対局から、パスと終局の固定局面を得る。"""
    rng = random.Random('eval-1b-h-20261222-pass')
    positions: list[Position] = []
    for game in range(16):
        rows: tuple[str, ...] = referee.INITIAL_ROWS
        color = 'B'
        for _ in range(120):
            other = 'W' if color == 'B' else 'B'
            legal = referee.legal_moves(rows, color)
            if legal:
                rows = referee.apply_move(rows, color, rng.choice(legal))
            elif not referee.legal_moves(rows, other):
                positions.append(
                    _pos(f'terminal-{game}', BitPosition.from_rows(rows), color, 'terminal', False)
                )
                break
            elif len([item for item in positions if item['group'] == 'pass']) < 8:
                positions.append(
                    _pos(
                        f'pass-{game}-{len(positions)}',
                        BitPosition.from_rows(rows),
                        color,
                        'pass',
                        False,
                    )
                )
            color = other
    if not {'pass', 'terminal'} <= {position['group'] for position in positions}:
        raise ValueError('no valid protocol boundary positions')
    return positions


def _population(root: Path, ga_path: Path) -> dict[str, object]:
    """学習と選定に使った対局を除いた開発局面を、段階別・合法手数別に固定する。"""
    result: list[Position] = []
    games: set[str] = set()
    overlaps: dict[str, str] = {}
    db_path = root / 'dataset.sqlite3'
    with sqlite3.connect(f'{db_path.as_uri()}?mode=ro', uri=True, timeout=20) as db:
        tune_games = {
            game
            for (game,) in db.execute(
                'SELECT DISTINCT game FROM cohort JOIN position USING(id) '
                "WHERE cohort.split='validation' AND seq<=2048"
            )
        }
        for low, high, name in _TIERS:
            chosen = 0
            for key, a, b, game in db.execute(
                'SELECT id,a,b,game FROM cohort JOIN position USING(id) '
                "WHERE cohort.split='validation' AND seq>2048 AND ply>=? AND ply<? ORDER BY seq",
                (low, high),
            ):
                if game in tune_games or game in games:
                    continue
                board = BitPosition(int(a, 16), int(b, 16))
                # 時間比較は3択以上とし、固定深度には2択も含める。
                timed = chosen < 24
                if board.legal_mask('B').bit_count() < (3 if timed else 2):
                    continue
                result.append(_pos(key, board, 'B', name, timed))
                games.add(game)
                chosen += 1
                if chosen == 48:
                    break
            if chosen != 48:
                raise ValueError(f'insufficient development positions: {name}')
        _checked(ga_path, '4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1')
        ga = json.loads(ga_path.read_bytes())
        if ga['formal_independent_evaluation'] is not False or len(ga['entries']) != 56:
            raise ValueError('unexpected Game Analysis regression source')
        for raw in ga['entries']:
            turns = raw['turn']
            if turns not in ('B', 'W'):
                raise ValueError('invalid regression turn')
            board = BitPosition.from_rows(tuple(raw['board']))
            a, b = canonical(board.black, board.white)
            key = _key(a, b)
            source_game = db.execute(
                "SELECT game FROM position WHERE id=? AND split='train'", (key,)
            ).fetchone()
            if source_game:
                overlaps[str(raw['entry_id'])] = str(source_game[0])
            result.append(_pos(str(raw['entry_id']), board, turns, 'game-analysis', False))
    result.extend(_safety_positions())
    if len({p['id'] for p in result}) != len(result):
        raise ValueError('duplicate development case id')
    return {
        'rule': _RULE,
        'inputs_sha256': _sha(root / 'sources.json'),
        'game_analysis_sha256': _sha(ga_path),
        'excluded_validation_games': len(tune_games),
        'protected_regression_games': overlaps,
        'positions': result,
    }


def _pin_cpu() -> int:
    """現在許可されているCPUのうち1つに探索プロセスを固定する。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessAffinityMask.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    process = kernel.GetCurrentProcess()
    available = ctypes.c_size_t()
    system = ctypes.c_size_t()
    if not kernel.GetProcessAffinityMask(process, ctypes.byref(available), ctypes.byref(system)):
        raise ctypes.WinError(ctypes.get_last_error())
    cpuset = available.value & -available.value
    if not cpuset or not kernel.SetProcessAffinityMask(process, cpuset):
        raise ctypes.WinError(ctypes.get_last_error())
    return cpuset


def _model_old(model: Path) -> Model:
    """Eval-1のL3係数だけを固定比較として使う。"""
    _checked(model, '8cb90d6f0e02a85590e770ddeca2a869d98c7b3794c54ec910f0851f16b1ff15')
    table = json.loads(model.read_bytes())['models']['eval1-l3']
    return Model(tuple(tuple(int(x) for x in row) for row in table))


def _coordinates(move: tuple[int, int]) -> str:
    """探索結果の座標を教師の表記に変換する。"""
    return f'{chr(97 + move[0])}{move[1] + 1}'


def _references(
    directory: Path, positions: list[Position], engine: Path
) -> dict[str, dict[str, int]]:
    """独立教師level 13の全合法手値を別台帳で取得し、完全読み可能局面を優先する。"""
    _checked(engine, _ENGINE_HASH)
    _checked(engine.parent / 'resources/eval.egev2', _EVAL_HASH)
    _checked(engine.parent / 'resources/eval_move_ordering_end.egev', _ORDER_HASH)
    values: dict[str, dict[str, int]] = {}
    with sqlite3.connect(directory / 'reference.sqlite3') as db:
        db.executescript(
            'CREATE TABLE IF NOT EXISTS position(id TEXT PRIMARY KEY,a TEXT,b TEXT,game_no INTEGER,ply INTEGER);'
            'CREATE TABLE IF NOT EXISTS label(id TEXT,level INTEGER,rank INTEGER,move TEXT,value INTEGER,'
            'depth TEXT,nodes INTEGER,PRIMARY KEY(id,level,rank));'
        )
        with db:
            for i, entry in enumerate(positions):
                board = BitPosition.from_rows(tuple(entry['rows']))
                if entry['empties'] <= 8:
                    exact = exact_endgame(board.to_rows(), entry['turn'], max_empties=8)
                    values[entry['id']] = {
                        _coordinates((int(key[0]), int(key[2]))): score
                        for key, score in exact['move_values'].items()
                    }
                    receipt = directory / 'oracle' / f'{entry["id"]}.json'
                    if not receipt.exists():
                        replace_json(receipt, exact)
                    continue
                if not board.legal_mask(entry['turn']):
                    continue
                a, b = (
                    (board.black, board.white)
                    if entry['turn'] == 'B'
                    else (board.white, board.black)
                )
                db.execute(
                    'INSERT OR IGNORE INTO position VALUES(?,?,?,?,?)',
                    (entry['id'], f'{a:016x}', f'{b:016x}', i, 0),
                )
        pending = db.execute(
            'SELECT id FROM position p WHERE NOT EXISTS '
            '(SELECT 1 FROM label WHERE id=p.id AND level=13 AND rank=0) ORDER BY game_no'
        ).fetchall()
        for start in range(0, len(pending), 8):
            _environment(directory)
            keys = {key for (key,) in pending[start : start + 8]}
            evidence = Path(tempfile.mkdtemp(prefix='level13-', dir=directory / 'teacher'))
            _teach(db, engine, 13, len(keys), evidence, keys, block_size=8)
        for key, move, score in db.execute(
            'SELECT id,move,value FROM label WHERE level=13 ORDER BY id,rank'
        ):
            values.setdefault(key, {})[move] = score
    for entry in positions:
        board = BitPosition.from_rows(tuple(entry['rows']))
        legal = {_coordinates(move) for move in board.legal_moves(entry['turn'])}
        if set(values.get(entry['id'], {})) != legal:
            raise ValueError(f'missing full reference moves: {entry["id"]}')
    return values


def _environment(directory: Path) -> dict[str, object]:
    """計測直前のAC条件と安全停止を判定する。"""
    if (directory / 'pause.request').exists():
        raise Pause('pause requested')
    power = read_power()
    reason = stop_reason(power, PowerPolicy(require_ac=True))
    if reason:
        raise Pause(reason)
    return dict(power)


class Pause(RuntimeError):
    """作成済みの証拠から再開できる停止。"""


def _row_hash(row: dict[str, object]) -> str:
    """結果と設定を1つのJSONに保存し、再開時に整合性を確認する。"""
    return hashlib.sha256(
        json.dumps(
            row, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(',', ':')
        ).encode()
    ).hexdigest()


def _measure(
    directory: Path,
    positions: list[Position],
    references: dict[str, dict[str, int]],
    old: Model,
    new: Model,
) -> None:
    """整数探索条件と予算の順を交替し、1計測1証拠で実行する。"""
    configs = (old, old, old, new)
    summary: dict[str, list[dict[str, object]]] = {}
    done = 0
    measured = 0
    started = perf_counter()
    total = sum(16 if row['timed'] else 8 for row in positions)
    for i, entry in enumerate(positions):
        budgets = (
            ('fixed4', 'fixed6.5', 'time6.5', 'time9.0')
            if entry['timed']
            else ('fixed4', 'fixed6.5')
        )
        for budget in budgets:
            for offset in range(len(_TAGS)):
                index = (offset + i) % len(_TAGS)
                tag = _TAGS[index]
                name = f'{entry["id"]}-{budget}-{tag}'
                file = directory / 'measure' / f'{name}.json'
                if file.exists():
                    saved = json.loads(file.read_bytes())
                    row = cast(dict[str, object], saved['result'])
                    if saved['sha256'] != _row_hash(row):
                        raise ValueError(f'exploration result checksum mismatch: {name}')
                else:
                    power = _environment(directory)
                    board = BitPosition.from_rows(tuple(entry['rows']))
                    row = eval_1_bench._search(
                        board, entry['turn'], _IMPLEMENTATION[index], budget, configs[index]
                    )
                    action = row['move']
                    reference = references.get(entry['id'], {})
                    if action is None:
                        regret = None
                    else:
                        key = _coordinates(cast(tuple[int, int], action))
                        regret = max(reference.values()) - reference[key]
                    row.update(
                        id=entry['id'],
                        group=entry['group'],
                        budget=budget,
                        condition=tag,
                        regret=regret,
                        power=power,
                        oracle=entry['empties'] <= 8,
                    )
                    replace_json(file, {'result': row, 'sha256': _row_hash(row)})
                    measured += 1
                summary.setdefault(f'{entry["group"]}/{budget}/{tag}', []).append(row)
                done += 1
                eta = (perf_counter() - started) * (total - done) / measured if measured else None
                replace_json(
                    directory / 'state.json',
                    {
                        'stage': 'exploration',
                        'pid': os.getpid(),
                        'completed': done,
                        'planned': total,
                        'remaining': total - done,
                        'eta_seconds': eta,
                        'last': name,
                    },
                )
    replace_json(
        directory / 'summary.json',
        {
            tag: {
                'count': len(rows),
                'scored': sum(r['regret'] is not None for r in rows),
                **{
                    key: statistics.mean(
                        [float(cast(float, r[key])) for r in rows if r[key] is not None]
                    )
                    if any(r[key] is not None for r in rows)
                    else None
                    for key in ('regret', 'nps', 'elapsed_ns', 'completed_depth', 'nodes')
                },
            }
            for tag, rows in summary.items()
        },
    )


def _fingerprint(root: Path, fit: Path, old: Path, plan: Path) -> dict[str, str]:
    """再開時に参照・評価器・条件が差し替わっていないことを確かめる。"""
    files = (
        'tools/eval_1b_explore.py',
        'tools/eval_1_bench.py',
        'tools/eval_1_data.py',
        'tools/eval_1b.py',
        'tools/eval_1_train.py',
        'tools/tt_1.py',
        'tools/search_quality.py',
        'reversi_player/timed_search.py',
        'reversi_player/bitboard.py',
        'reversi_player/eval_1_model.py',
        'reversi_player/manual_evaluation.py',
        'harness/referee.py',
        'docs/reports/eval_1b_exploration_preregistration.md',
    )
    return {
        str(path): _sha(path)
        for path in (*(Path(name) for name in files), root / 'sources.json', fit, old, plan)
    }


def _clean_training(
    db: sqlite3.Connection,
    prefix: int,
    excluded: list[str],
) -> tuple[eval_1_train.Data, eval_1_train.Data]:
    """指定したWTHOR対局を除外し、学習範囲と検証範囲の配列を取得する。"""
    db.execute('CREATE TEMP TABLE blocked_game(game TEXT PRIMARY KEY)')
    db.executemany('INSERT INTO blocked_game VALUES(?)', ((game,) for game in excluded))
    db.execute(
        'CREATE TEMP TABLE cohort AS SELECT split,id,ROW_NUMBER() OVER(PARTITION BY split ORDER BY seq) seq '
        'FROM (SELECT c.split,c.id,c.seq FROM main.cohort c JOIN position p USING(id) '
        "WHERE ((c.split='train' AND c.seq<=?) OR (c.split='validation' AND c.seq<=2048)) "
        'AND p.game NOT IN (SELECT game FROM blocked_game))',
        (prefix,),
    )
    counts = dict(db.execute('SELECT split,COUNT(*) FROM cohort GROUP BY split'))
    if counts['validation'] != 2048:
        raise ValueError('registered validation changed')
    return _load(db, 'train', counts['train']), _load(db, 'validation', 2048)


def _refit(root: Path) -> None:
    """既存の選定条件で、回帰とD4同値なWTHOR対局を全局面除外して学習する。"""
    directory = root / 'exploration'
    output = directory / 'clean-fit.json'
    if output.exists():
        raise FileExistsError(output)
    primary = json.loads((root / 'state.json').read_bytes())
    if primary['stage'] != 'review' or primary.get('target', 0) < 100000:
        raise ValueError('registered large-scale training must reach review before clean refit')
    plan = json.loads((directory / 'population.json').read_bytes())
    excluded = sorted(set(plan['protected_regression_games'].values()))
    prefix = int(primary['target'])
    uri = (root / 'dataset.sqlite3').as_uri() + '?mode=ro'
    with lease(root / 'launch.lock'), lease(root / 'worker.lock'), lease(root / 'edax-audit.lock'):
        stage = root / 'edax-queue-state.json'
        if stage.exists():
            state = json.loads(stage.read_bytes())
            if state['stage'] in ('waiting', 'running') and identity(state['pid']) is not None:
                raise ValueError('run clean refit after Edax completes')
        with sqlite3.connect(uri, uri=True) as db:
            train, val = _clean_training(db, prefix, excluded)
        definitions = (
            ('l1', 'global', (eval_1_train._CORE,), ((),)),
            ('l2', 'global', (eval_1_train._FULL,), ((),)),
            ('l3', 'step', (eval_1_train._FULL,), eval_1_train._CUTS),
            ('step5', 'step', (eval_1_train._FULL,), ((24, 33, 42, 51),)),
            ('l4', 'linear', (eval_1_train._FULL,), eval_1_train._ANCHORS),
            ('l5', 'linear', eval_1_train._SMALL, eval_1_train._ANCHORS),
        )
        fits = {
            name: eval_1_train._select(train, val, mode, cols, bounds)
            for name, mode, cols, bounds in definitions
        }
        winner = min(fits, key=lambda name: fits[name].rmse)
        replace_json(
            output,
            {
                'winner_by_validation_rmse': winner,
                'models': {
                    name: np.rint(fit.weights * _SCALE).astype(np.int64).tolist()
                    for name, fit in fits.items()
                },
                'validation_rmse': {name: fit.rmse for name, fit in fits.items()},
                'training_prefix': prefix,
                'counts': {'train': len(train.y), 'validation': len(val.y)},
                'excluded_games': excluded,
                'population_sha256': _sha(directory / 'population.json'),
                'database_sha256': _sha(root / 'dataset.sqlite3'),
            },
        )


def _run(root: Path, fit: Path, old: Path, engine: Path) -> None:
    """実行中の学習・Edaxを避け、証拠を固定した計測だけを再開する。"""
    directory = root / 'exploration'
    prereg = directory / 'population.json'
    with lease(root / 'launch.lock'), lease(root / 'worker.lock'), lease(root / 'edax-audit.lock'):
        primary = json.loads((root / 'state.json').read_bytes())
        if primary['stage'] != 'review' or primary.get('target', 0) < 100000:
            raise ValueError('registered large-scale training must reach review before exploration')
        active = root / 'edax-queue-state.json'
        if active.exists():
            status = json.loads(active.read_bytes())
            if status['stage'] in ('waiting', 'running') and identity(status['pid']) is not None:
                raise ValueError('Edax audit is still active')
        registered_model = json.loads(fit.read_bytes())
        protected = set(json.loads(prereg.read_bytes())['protected_regression_games'].values())
        if protected and (
            set(registered_model.get('excluded_games', [])) != protected
            or registered_model.get('training_prefix') != primary['target']
            or registered_model.get('population_sha256') != _sha(prereg)
            or registered_model.get('database_sha256') != _sha(root / 'dataset.sqlite3')
        ):
            raise ValueError('use clean refit with protected Game Analysis games excluded')
        current = _fingerprint(root, fit, old, prereg)
        pinned = directory / 'fingerprint.json'
        if pinned.exists() and json.loads(pinned.read_bytes()) != current:
            raise ValueError('exploration manifest changed')
        replace_json(pinned, current)
        for name in ('teacher', 'oracle', 'measure'):
            (directory / name).mkdir(exist_ok=True)
        try:
            env = {
                'affinity_mask': _pin_cpu(),
                'python': sys.version,
                'power': _environment(directory),
            }
            replace_json(directory / f'environment-{uuid4().hex}.json', env)
            positions = cast(list[Position], json.loads(prereg.read_bytes())['positions'])
            references = _references(directory, positions, engine)
            _measure(directory, positions, references, _model_old(old), eval_1_bench._model(fit))
        except Pause as reason:
            replace_json(
                directory / 'state.json',
                {'stage': 'paused', 'reason': str(reason), 'pid': os.getpid()},
            )
        except Exception as reason:
            replace_json(
                directory / 'state.json',
                {'stage': 'failed', 'reason': repr(reason), 'pid': os.getpid()},
            )
            raise
        else:
            replace_json(
                directory / 'state.json', {'stage': 'complete', 'pid': os.getpid(), 'exit_code': 0}
            )


def main() -> None:
    """凍結、起動、再開、状態確認を提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'action', choices=('prepare', 'refit', 'start', 'resume', 'status', 'pause', 'worker')
    )
    parser.add_argument('directory', type=Path)
    parser.add_argument('--game-analysis', type=Path)
    parser.add_argument('--fit', type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    directory = root / 'exploration'
    if args.action == 'prepare':
        if args.game_analysis is None:
            parser.error('--game-analysis required')
        plan = directory / 'population.json'
        if plan.exists():
            raise FileExistsError(plan)
        directory.mkdir(exist_ok=True)
        replace_json(plan, _population(root, args.game_analysis.resolve()))
        return
    if args.action == 'refit':
        _refit(root)
        return
    if args.action == 'status':
        print((directory / 'state.json').read_text(encoding='utf-8'))
        return
    if args.action == 'pause':
        (directory / 'pause.request').touch()
        return
    if args.fit is None:
        parser.error('--fit required after validation selection')
    fit = args.fit.resolve()
    if args.action in ('start', 'resume'):
        with lease(directory / 'launch.lock'):
            if args.action == 'resume':
                (directory / 'pause.request').unlink(missing_ok=True)
            receipt = directory / 'launch.json'
            if receipt.exists():
                previous = json.loads(receipt.read_bytes())
                who = identity(previous['pid'])
                if who is not None and who == previous['identity']:
                    raise ValueError('exploration already live')
            process = child(
                [
                    sys.executable,
                    '-B',
                    '-m',
                    'tools.eval_1b_explore',
                    'worker',
                    str(root),
                    '--fit',
                    str(fit),
                ],
                Path.cwd(),
                directory / f'worker-{uuid4().hex}.log',
                detached=True,
            )
            replace_json(receipt, {'pid': process.pid, 'identity': identity(process.pid)})
            print(f'exploration PID {process.pid}')
        return
    prior = root.parents[2] / 'eval-1' / 'research_data' / 'eval-1'
    _run(
        root,
        fit,
        prior / 'models.json',
        prior / 'Egaroucid_for_Console_7_8_2_Windows_SIMD' / 'Egaroucid_for_Console_7_8_2_SIMD.exe',
    )


if __name__ == '__main__':
    main()
