"""事前登録済みEval-1B生成と学習を、Windows上で独立実行する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, process_time, sleep
from uuid import uuid4

import numpy as np

from reversi_player.bitboard import BitPosition
from reversi_player.eval_1_model import _SCALE, features
from tools import eval_1_train as training
from tools.eval_1_data import _ENGINE_HASH, _EVAL_HASH, _ORDER_HASH, _checked, _teach
from tools.eval_1b_data import prepare
from tools.experiment_environment import PowerPolicy, _memory, read_power, stop_reason
from tools.phase7_longrun_os import Busy, child, identity, lease, replace_json

_RUN_ID = 'eval-1b-20261222-01'
_PRIOR_HASH = 'f11cc057c5ae634e02e43f3e6f1511763531b3654904880ed18e2e67fcba9959'
_LIMIT = 128
_STAGES = (4096, 16384, 50000, 100000, 250000, 500000, 1000000)
_COMPARISON = 512
_VALIDATION = 2048
_TEACHER_LIMIT_S = 12 * 3600
_SOURCE_FILES = (
    'tools/eval_1b.py',
    'tools/eval_1b_data.py',
    'tools/eval_1_data.py',
    'tools/eval_1_train.py',
    'reversi_player/eval_1_model.py',
    'reversi_player/bitboard.py',
    'tools/phase11_data.py',
    'tools/phase7_longrun_os.py',
    'tools/experiment_environment.py',
    'harness/referee.py',
    'docs/reports/eval_1b_preregistration.md',
)


class Hold(RuntimeError):
    """チェックポイントから再開可能な安全停止。"""


def _digest(path: Path) -> str:
    """大きいファイルを一度に展開せずSHA-256を求める。"""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _emit(root: Path, **state: object) -> None:
    """監視用の最新状態と追記履歴を保存する。"""
    row = {
        'experiment': _RUN_ID,
        'pid': os.getpid(),
        'worker_cpu_seconds': process_time(),
        'utc': datetime.now(timezone.utc).isoformat(),
        **state,
    }
    with (root / 'events.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    replace_json(root / 'state.json', row)


def _resource(root: Path) -> dict[str, object]:
    """バッチの境界でユーザー停止、電源、空き容量を確認する。"""
    if (root / 'pause.request').exists():
        raise Hold('pause requested')
    power = read_power()
    free = shutil.disk_usage(root).free
    reason = stop_reason(power, PowerPolicy(battery_stop_percent=20))
    memory = _memory()
    if memory is None or memory['available_bytes'] < 2 * 1024**3:
        raise Hold('available memory below 2 GiB or unavailable')
    if reason or free < 8 * 1024**3:
        raise Hold(reason or 'free disk below 8 GiB')
    return {
        'disk_free_bytes': free,
        'power': power,
        'logical_cpus': os.cpu_count(),
        'memory': memory,
    }


def _label(
    db: sqlite3.Connection,
    root: Path,
    exe: Path,
    split: str,
    level: int,
    target: int,
) -> None:
    """固定順の未完了バッチをコミットし、同じ台帳から再開する。"""
    begun = perf_counter()
    generated = 0
    missing = (
        'FROM cohort c WHERE split=? AND seq<=? AND NOT EXISTS '
        '(SELECT 1 FROM label l WHERE l.id=c.id AND l.level=? AND l.rank=0)'
    )
    args = (split, target, level)
    available = db.execute(
        'SELECT COUNT(*) FROM cohort WHERE split=? AND seq<=?', (split, target)
    ).fetchone()[0]
    if available != target:
        raise Hold(f'insufficient cohort: {split} {available}/{target}')
    spent, _ = _spent(root)
    total = int(db.execute('SELECT COUNT(*) ' + missing, args).fetchone()[0])
    while keys := [
        key
        for (key,) in db.execute('SELECT id ' + missing + ' ORDER BY seq LIMIT ?', (*args, _LIMIT))
    ]:
        resource = _resource(root)
        if spent >= _TEACHER_LIMIT_S:
            raise Hold('registered teacher time budget reached')
        batch_started = perf_counter()
        evidence = Path(tempfile.mkdtemp(prefix=f'{split}-l{level}-', dir=root / 'teacher'))
        try:
            _teach(db, exe, level, len(keys), evidence, set(keys), block_size=_LIMIT)
        except Exception:
            _emit(
                root,
                stage='teacher_failed',
                split=split,
                level=level,
                batch=str(evidence),
                batch_elapsed_seconds=perf_counter() - batch_started,
                completed=target - total + generated,
                planned=target,
                failed=len(keys),
            )
            raise
        found = db.execute(
            'SELECT COUNT(*) FROM label WHERE level=? AND rank=0 AND id IN ('
            + ','.join('?' for _ in keys)
            + ')',
            (level, *keys),
        ).fetchone()[0]
        if found != len(keys):
            raise ValueError('teacher checkpoint does not contain all selected positions')
        generated += len(keys)
        batch_seconds = perf_counter() - batch_started
        spent += batch_seconds
        elapsed = perf_counter() - begun
        _emit(
            root,
            stage='teacher',
            split=split,
            level=level,
            planned=target,
            completed=target - total + generated,
            new=generated,
            batch_positions=len(keys),
            batch_elapsed_seconds=batch_seconds,
            failed=0,
            remaining=total - generated,
            rate=generated / elapsed,
            eta_seconds=(total - generated) * elapsed / generated,
            batch=str(evidence),
            **resource,
        )


def _load(db: sqlite3.Connection, split: str, limit: int) -> training.Data:
    """必要な接頭辞だけを固定長配列へ順次詰める。"""
    x = np.empty((limit, 12), dtype=np.float64)
    stones = np.empty(limit, dtype=np.int64)
    y = np.empty(limit, dtype=np.float64)
    games: list[str] = []
    for i, (a, b, value, game) in enumerate(
        db.execute(
            'SELECT p.a,p.b,l.value,p.game FROM cohort c JOIN position p USING(id) JOIN label l USING(id) '
            'WHERE c.split=? AND c.seq<=? AND l.level=5 AND l.rank=0 ORDER BY c.seq',
            (split, limit),
        )
    ):
        board = BitPosition(int(a, 16), int(b, 16))
        x[i] = features(board, 'B')
        stones[i] = (board.black | board.white).bit_count()
        y[i] = value
        games.append(game)
    if len(games) != limit:
        raise ValueError(f'missing labels: {split} {len(games)}/{limit}')
    return training.Data(x, stones, y, games)


def _fit(db: sqlite3.Connection, root: Path, target: int) -> float:
    """共通validationのみでモデルを選択し、係数と学習曲線を保存する。"""
    out = root / f'fit-{target}.json'
    if out.exists():
        return float(json.loads(out.read_bytes())['best_rmse'])
    begun = perf_counter()
    train = _load(db, 'train', target)
    val = _load(db, 'validation', _VALIDATION)
    if set(train.games) & set(val.games):
        raise ValueError('train/validation game overlap')
    plans = (
        ('l1', 'global', (training._CORE,), ((),)),
        ('l2', 'global', (training._FULL,), ((),)),
        ('l3', 'step', (training._FULL,), training._CUTS),
        ('step5', 'step', (training._FULL,), ((24, 33, 42, 51),)),
        ('l4', 'linear', (training._FULL,), training._ANCHORS),
        ('l5', 'linear', training._SMALL, training._ANCHORS),
    )
    fits = {
        name: training._select(train, val, mode, cols, cuts) for name, mode, cols, cuts in plans
    }
    winning = min(fits, key=lambda name: fits[name].rmse)
    models = {
        name: np.rint(fit.weights * _SCALE).astype(np.int64).tolist() for name, fit in fits.items()
    }
    metrics = {
        name: training._report_metrics(val.y, training._predict(val, fit.weights), val.stones)
        for name, fit in fits.items()
    }
    metrics['w0'] = training._report_metrics(
        val.y, training._predict(val, training._w0(train)), val.stones
    )
    old_path = root.parents[2] / 'eval-1' / 'research_data' / 'eval-1' / 'models.json'
    if _digest(old_path) != '8cb90d6f0e02a85590e770ddeca2a869d98c7b3794c54ec910f0851f16b1ff15':
        raise ValueError('prior model checksum mismatch')
    for name, table in json.loads(old_path.read_bytes())['models'].items():
        weights = np.asarray(table, dtype=np.float64) / _SCALE
        metrics[name] = training._report_metrics(val.y, training._predict(val, weights), val.stones)
    replace_json(
        out,
        {
            'training_positions': target,
            'validation_positions': _VALIDATION,
            'winner_by_validation_rmse': winning,
            'best_rmse': fits[winning].rmse,
            'fit': {
                name: {
                    'rmse': fit.rmse,
                    'alpha': fit.alpha,
                    'columns': fit.columns,
                    'boundaries': fit.boundaries,
                }
                for name, fit in fits.items()
            },
            'metrics': metrics,
            'models': models,
            'elapsed_seconds': perf_counter() - begun,
        },
    )
    return fits[winning].rmse


def _run(db: sqlite3.Connection, root: Path, prior: Path, exe: Path) -> None:
    """分割、教師比較、入れ子の学習を順に処理する。"""
    _emit(root, stage='prepare', **_resource(root))
    prepare(db, root, prior, _PRIOR_HASH)
    _label(db, root, exe, 'validation', 5, _COMPARISON)
    _label(db, root, exe, 'validation', 9, _COMPARISON)
    if not (root / 'teacher-comparison.json').exists():
        levels = db.execute(
            'SELECT l.level,COUNT(DISTINCT l.id),COUNT(*),SUM(l.nodes) FROM label l JOIN cohort c USING(id) '
            "WHERE c.split='validation' AND c.seq<=? GROUP BY l.level ORDER BY l.level",
            (_COMPARISON,),
        ).fetchall()
        pairs = db.execute(
            'SELECT p.ply,a.value,b.value,a.move,b.move FROM cohort c JOIN position p USING(id) '
            "JOIN label a USING(id) JOIN label b USING(id) WHERE c.split='validation' AND c.seq<=? "
            'AND a.level=5 AND b.level=9 AND a.rank=0 AND b.rank=0 ORDER BY c.seq',
            (_COMPARISON,),
        ).fetchall()
        if len(pairs) != _COMPARISON:
            raise ValueError('unpaired teacher comparison')
        replace_json(root / 'teacher-comparison.json', {'levels': levels, 'positions': pairs})
    _label(db, root, exe, 'validation', 5, _VALIDATION)
    previous: float | None = None
    for i, target in enumerate(_STAGES):
        _label(db, root, exe, 'train', 5, target)
        rmse = _fit(db, root, target)
        gain = None if previous is None else previous - rmse
        _emit(root, stage='fit_saved', target=target, validation_rmse=rmse, gain=gain)
        if target >= 100000:
            remaining = _STAGES[i + 1] - target if i + 1 < len(_STAGES) else 0
            capacity = db.execute("SELECT COUNT(*) FROM cohort WHERE split='train'").fetchone()[0]
            seconds, positions = _spent(root)
            projected = seconds + remaining * seconds / max(positions, 1)
            if (
                not remaining
                or not positions
                or gain is None
                or gain < 0.15
                or capacity < target + remaining
                or projected > _TEACHER_LIMIT_S
            ):
                break
        previous = rmse
    _emit(
        root,
        stage='review',
        reason='training checkpoints saved; review before held-out or timed search',
        target=target,
    )


def _spent(root: Path) -> tuple[float, int]:
    """保存状態から、再開をまたぐ教師生成の実時間と件数を集計する。"""
    history = root / 'events.jsonl'
    if not history.exists():
        return 0.0, 0
    seconds = 0.0
    positions = 0
    for line in history.read_text(encoding='utf-8').splitlines():
        event = json.loads(line)
        seconds += float(event.get('batch_elapsed_seconds', 0.0))
        positions += int(event.get('batch_positions', 0))
    return seconds, positions


def main() -> None:
    """status、pause、resume、独立workerを提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'action', choices=('start', 'resume', 'status', 'pause', 'analyze', 'worker')
    )
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    state = root / 'state.json'
    if args.action == 'analyze':
        report = {
            str(path.name): {
                name: data[name]
                for name in (
                    'training_positions',
                    'validation_positions',
                    'best_rmse',
                    'winner_by_validation_rmse',
                    'levels',
                )
                if name in data
            }
            for path in sorted((*root.glob('fit-*.json'), *root.glob('teacher-comparison.json')))
            for data in [json.loads(path.read_bytes())]
        }
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return
    if args.action == 'status':
        current = json.loads(state.read_bytes())
        who = identity(current['pid'])
        print(json.dumps({**current, 'current_process': who}, ensure_ascii=True))
        return
    if args.action == 'pause':
        (root / 'pause.request').touch()
        return
    if args.action in ('start', 'resume'):
        with lease(root / 'launch.lock'), lease(root / 'worker.lock'):
            if (root / 'pending.json').exists():
                pending = json.loads((root / 'pending.json').read_bytes())
                who = identity(pending['pid'])
                if who is not None and who == pending['identity']:
                    raise ValueError('runner already alive')
            if args.action == 'resume':
                (root / 'pause.request').unlink(missing_ok=True)
            handle = child(
                [sys.executable, '-B', '-m', 'tools.eval_1b', 'worker', str(root)],
                Path.cwd(),
                root / f'worker-{uuid4().hex}.log',
                detached=True,
            )
            replace_json(
                root / 'pending.json', {'pid': handle.pid, 'identity': identity(handle.pid)}
            )
            print(f'PID {handle.pid}')
        return
    # start側の排他を解放してからworkerが固定パスを確保する。
    for attempt in range(100):
        try:
            with lease(root / 'launch.lock'):
                break
        except Busy:
            if attempt == 99:
                raise
            sleep(0.05)
    with lease(root / 'worker.lock'):
        with sqlite3.connect(root / 'dataset.sqlite3', timeout=20) as db:
            original = root.parents[2] / 'eval-1' / 'research_data' / 'eval-1'
            exe = (
                original
                / 'Egaroucid_for_Console_7_8_2_Windows_SIMD'
                / 'Egaroucid_for_Console_7_8_2_SIMD.exe'
            )
            try:
                _checked(exe, _ENGINE_HASH)
                _checked(exe.parent / 'resources/eval.egev2', _EVAL_HASH)
                _checked(exe.parent / 'resources/eval_move_ordering_end.egev', _ORDER_HASH)
                fingerprint = {name: _digest(Path(name)) for name in _SOURCE_FILES}
                fingerprint['sources.json'] = _digest(root / 'sources.json')
                receipt = root / 'source-manifest.json'
                if receipt.exists() and json.loads(receipt.read_bytes()) != fingerprint:
                    raise ValueError('registered sources changed')
                replace_json(receipt, fingerprint)
                (root / 'teacher').mkdir(exist_ok=True)
                _run(db, root, original / 'pilot.sqlite3', exe)
            except Hold as exc:
                _emit(root, stage='paused', reason=str(exc))
            except Exception as exc:
                _emit(root, stage='failed', reason=repr(exc))
                raise


if __name__ == '__main__':
    main()
