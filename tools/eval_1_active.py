"""高深度教師の配分を、乱択と誤差重視で比較する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
import tempfile
from collections.abc import Iterable
from pathlib import Path
from time import perf_counter_ns

import numpy as np

from reversi_player.bitboard import BitPosition
from reversi_player.eval_1_model import features
from tools.eval_1_data import _ENGINE_HASH, _EVAL_HASH, _ORDER_HASH, _checked, _teach
from tools.eval_1_train import _CORE, Data, _predict, _report_metrics, _select, _w0

_SEED = 20261223
_HIGH = 9
_SIZE = 64


def _database(path: Path) -> sqlite3.Connection:
    """既存台帳を読み書きモードで開く。"""
    return sqlite3.connect(f'{path.resolve().as_uri()}?mode=rw', uri=True)


def _samples(db: sqlite3.Connection, split: str, level: int) -> dict[str, tuple[Data, int]]:
    """高低の教師の比較に共通の盤面表現と教師ノード数を返す。"""
    rows = db.execute(
        'SELECT p.id,p.a,p.b,p.game,l.value,l.nodes FROM position p JOIN label l USING(id) '
        'WHERE p.split=? AND l.level=? AND l.rank=0 ORDER BY p.id',
        (split, level),
    )
    samples = {}
    for key, a, b, game, value, nodes in rows:
        board = BitPosition(int(a, 16), int(b, 16))
        samples[key] = (
            Data(
                np.array([features(board, 'B')], dtype=np.float64),
                np.array([(board.black | board.white).bit_count()], dtype=np.int64),
                np.array([value], dtype=np.float64),
                [game],
            ),
            nodes,
        )
    return samples


def _join(data: Iterable[Data]) -> Data:
    """局面行を学習用の配列へ連結する。"""
    rows = list(data)
    return Data(
        np.concatenate([row.x for row in rows]),
        np.concatenate([row.stones for row in rows]),
        np.concatenate([row.y for row in rows]),
        [game for row in rows for game in row.games],
    )


def _choose_distinct(
    keys: Iterable[str], samples: dict[str, tuple[Data, int]], limit: int
) -> list[str]:
    """一局から最大一局面を選び、比較の局面依存を抑える。"""
    chosen: list[str] = []
    games: set[str] = set()
    for key in keys:
        game = samples[key][0].games[0]
        if game not in games:
            chosen.append(key)
            games.add(game)
        if len(chosen) == limit:
            return chosen
    raise ValueError('insufficient distinct games')


def _plan(db: sqlite3.Connection, output: Path) -> dict[str, list[str]]:
    """学習集合の低深度教師値から、高深度で評価する局面を固定する。"""
    if output.exists():
        raw: dict[str, list[str]] = json.loads(output.read_text(encoding='utf-8'))
        return raw
    train = _samples(db, 'train', 5)
    val = _samples(db, 'validation', 5)
    test = _samples(db, 'test', 5)
    train_rows = _join(sample[0] for sample in train.values())
    val_rows = _join(sample[0] for sample in val.values())
    w0 = _w0(train_rows)
    low = _select(train_rows, val_rows, 'global', (_CORE,), ((),)).weights
    rng = random.Random(_SEED)
    shuffled = list(train)
    rng.shuffle(shuffled)
    random_keys = _choose_distinct(shuffled, train, _SIZE)

    def priority(key: str) -> float:
        """W0の教師誤差、モデル間の不一致、角と機動力を配分に反映する。"""
        row, _ = train[key]
        base = _predict(row, w0)[0]
        alternate = _predict(row, low)[0]
        return float(abs(base - row.y[0]) + 0.5 * abs(base - alternate) + abs(row.x[0, 0]))

    excluded = {train[key][0].games[0] for key in random_keys}
    hard_pool = (key for key in train if train[key][0].games[0] not in excluded)
    active = _choose_distinct(sorted(hard_pool, key=priority, reverse=True), train, _SIZE)
    valid_keys = list(val)
    test_keys = list(test)
    rng.shuffle(valid_keys)
    rng.shuffle(test_keys)
    plan = {
        'random': random_keys,
        'active': active,
        'validation': _choose_distinct(valid_keys, val, 32),
        'test': _choose_distinct(test_keys, test, 48),
    }
    with output.open('x', encoding='utf-8') as stream:
        json.dump(plan, stream, indent=2)
    return plan


def _execute(root: Path, exe: Path, db: sqlite3.Connection) -> None:
    """同じ教師ノード予算で得たラベルを使い、高深度教師への適合を比較する。"""
    start = perf_counter_ns()
    result_path = root / 'active-result.json'
    if result_path.exists():
        raise FileExistsError(result_path)
    plan_path = root / 'active-plan.json'
    groups = _plan(db, plan_path)
    keys = {key for group in groups.values() for key in group}
    evidence = Path(tempfile.mkdtemp(prefix='active-', dir=root / 'teacher'))
    _teach(db, exe, _HIGH, len(keys), evidence, keys)
    train = _samples(db, 'train', _HIGH)
    val = _samples(db, 'validation', _HIGH)
    test = _samples(db, 'test', _HIGH)
    nodes = dict(db.execute('SELECT id,SUM(nodes) FROM label WHERE level=? GROUP BY id', (_HIGH,)))
    full_nodes = {group: sum(nodes[key] for key in groups[group]) for group in ('random', 'active')}
    budget = min(full_nodes.values())
    valid = _join(val[key][0] for key in groups['validation'])
    hold = _join(test[key][0] for key in groups['test'])
    low_test = _samples(db, 'test', 5)
    agreement = int(sum(low_test[key][0].y[0] == test[key][0].y[0] for key in groups['test']))
    results: dict[str, object] = {}
    for group in ('random', 'active'):
        retained = []
        spent = 0
        for key in groups[group]:
            if spent + nodes[key] <= budget:
                retained.append(key)
                spent += nodes[key]
        data = _join(train[key][0] for key in retained)
        fit = _select(data, valid, 'global', (_CORE,), ((),))
        results[group] = {
            'nodes_available': full_nodes[group],
            'nodes_used': spent,
            'rows': len(data.y),
            'alpha': fit.alpha,
            'metrics': _report_metrics(hold.y, _predict(hold, fit.weights), hold.stones),
        }
    with result_path.open('x', encoding='utf-8') as stream:
        json.dump(
            {
                'level': _HIGH,
                'seed': _SEED,
                'node_budget': budget,
                'groups': results,
                'test_size': len(hold.y),
                'test_level5_9_equal_score': agreement,
                'plan_sha256': hashlib.sha256(plan_path.read_bytes()).hexdigest(),
                'elapsed_ns': perf_counter_ns() - start,
            },
            stream,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )


def main() -> None:
    """台帳の複製上で教師割り当て実験を実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('teacher', type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    exe = args.teacher.resolve()
    _checked(exe, _ENGINE_HASH)
    _checked(exe.parent / 'resources/eval.egev2', _EVAL_HASH)
    _checked(exe.parent / 'resources/eval_move_ordering_end.egev', _ORDER_HASH)
    source = root / 'pilot.sqlite3'
    target = root / 'active.sqlite3'
    import msvcrt

    with (root / 'active.lock').open('a+b') as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        if not target.exists():
            with (
                sqlite3.connect(f'{source.as_uri()}?mode=ro', uri=True) as origin,
                sqlite3.connect(target) as copy,
            ):
                if (
                    origin.execute(
                        'SELECT COUNT(*) FROM label WHERE level=5 AND rank=0'
                    ).fetchone()[0]
                    != 4096
                ):
                    raise ValueError('screening dataset is incomplete')
                origin.backup(copy)
        with _database(target) as conn:
            _execute(root, exe, conn)


if __name__ == '__main__':
    main()
