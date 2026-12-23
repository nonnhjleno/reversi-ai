"""Eval-2自律ランナーの排他制御・PID照合・checkpoint再利用・停止再開を検証する。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from harness import referee
from reversi_player.bitboard import BitPosition
from tools import eval_2_runner
from tools.eval_1b_data import _key
from tools.phase11_data import canonical


def _move_name(move: tuple[int, int]) -> str:
    return f'{chr(97 + move[0])}{move[1] + 1}'


def _build_synthetic_db(path: Path) -> tuple[Path, str]:
    """学習・検証に使う合成SQLite台帳を生成し、パスとSHA-256を返す。"""
    board = BitPosition.from_rows(referee.INITIAL_ROWS)
    turn = 'B'
    positions: list[tuple[int, int]] = []
    for _ in range(16):
        positions.append(canonical(board.black, board.white))
        moves = board.legal_moves(turn)
        if not moves:
            break
        board = board.play(turn, moves[0])
        turn = 'W' if turn == 'B' else 'B'

    with sqlite3.connect(path) as db:
        db.executescript(
            'CREATE TABLE position(id TEXT PRIMARY KEY,a TEXT,b TEXT,game TEXT,split TEXT,ply INTEGER);'
            'CREATE TABLE cohort(split TEXT,seq INTEGER,id TEXT UNIQUE,PRIMARY KEY(split,seq));'
            'CREATE TABLE label(id TEXT,level INTEGER,rank INTEGER,move TEXT,value INTEGER,'
            'PRIMARY KEY(id,level,rank));'
        )
        seen: set[str] = set()
        seqs = {'train': 0, 'validation': 0, 'test': 0}
        for idx, (a, b) in enumerate(positions):
            key = _key(a, b)
            if key in seen:
                continue
            seen.add(key)
            if idx == 0:
                split, game = 'train', 'f' * 64  # 保護対局
            elif idx < 8:
                split, game = 'train', f'{idx:064x}'
            elif idx < 11:
                split, game = 'validation', f'{100 + idx:064x}'
            else:
                split, game = 'test', f'{200 + idx:064x}'
            seqs[split] += 1
            db.execute(
                'INSERT INTO position VALUES(?,?,?,?,?,?)',
                (key, f'{a:016x}', f'{b:016x}', game, split, idx),
            )
            db.execute('INSERT INTO cohort VALUES(?,?,?)', (split, seqs[split], key))
            for rank, move in enumerate(BitPosition(a, b).legal_moves('B')):
                db.execute(
                    'INSERT INTO label VALUES(?,?,?,?,?)',
                    (key, 5, rank, _move_name(move), 10 - rank),
                )
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, digest


def _test_config(db_path: Path, db_sha: str) -> dict[str, object]:
    return {
        'stage_id': 'test-stage-a',
        'database': str(db_path),
        'database_sha256': db_sha,
        'protected_games': ['f' * 64],
        'anchors': [4, 60],
        'sizes': [2, 4],
        'validation_count': 2,
        'budget_seconds': 600.0,
        'min_free_disk_bytes': 1024,
        'min_available_memory_bytes': 1024,
        'candidates': [
            {
                'candidate_id': 'init4_step_reg',
                'pattern_set': 'initial4',
                'mode': 'step',
                'objective': 'regression',
                'mix': 0.0,
                'selection_metric': 'rmse',
                'rate': 0.1,
                'momentum': 0.85,
                'alpha': 0.001,
                'epochs': 5,
                'patience': 3,
            },
            {
                'candidate_id': 'init4_lin_joint',
                'pattern_set': 'initial4',
                'mode': 'linear',
                'objective': 'joint',
                'mix': 0.5,
                'selection_metric': 'rank_loss',
                'rate': 0.05,
                'momentum': 0.85,
                'alpha': 0.001,
                'epochs': 5,
                'patience': 3,
                'max_pairs': 1000,
            },
        ],
    }


def test_worker_pause_resume_reuse_and_analyze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, db_sha = _build_synthetic_db(tmp_path / 'synthetic.sqlite3')
    run_dir = tmp_path / 'run'
    run_dir.mkdir()
    config = _test_config(db_path, db_sha)
    (run_dir / 'config-manifest.json').write_text(json.dumps(config), encoding='utf-8')
    monkeypatch.setattr(
        eval_2_runner,
        'read_power',
        lambda: {'read_status': 'ok', 'source': 'ac', 'battery_percent': 100},
    )

    # 1タスク目完了後にpause要求が立つ状況をシミュレート。
    original_run_task = eval_2_runner._run_task
    calls = 0

    def pause_after_first(**kwargs: object) -> tuple[dict[str, object], bool]:
        nonlocal calls
        calls += 1
        result = original_run_task(**kwargs)  # type: ignore[arg-type]
        if calls == 1:
            (run_dir / 'pause.request').touch()
        return result

    monkeypatch.setattr(eval_2_runner, '_run_task', pause_after_first)
    eval_2_runner.main(['worker', str(run_dir)])
    state = json.loads((run_dir / 'state.json').read_bytes())
    assert state['stage'] == 'paused'
    assert calls == 1
    assert (run_dir / 'worker-exit.json').exists()
    assert json.loads((run_dir / 'worker-exit.json').read_bytes())['exit_code'] == 0

    # pause解除して再開すると、1つ目は再利用され残り3つが実行される。
    (run_dir / 'pause.request').unlink()
    monkeypatch.setattr(eval_2_runner, '_run_task', original_run_task)
    eval_2_runner.main(['worker', str(run_dir)])
    state = json.loads((run_dir / 'state.json').read_bytes())
    assert state['stage'] == 'review'
    assert state['completed_tasks'] == 4

    events = [
        json.loads(line)
        for line in (run_dir / 'events.jsonl').read_text(encoding='utf-8').splitlines()
    ]
    reused_events = [
        e for e in events if e.get('stage') == 'checkpoint_saved' and e.get('reused') is True
    ]
    assert len(reused_events) == 1

    analysis = eval_2_runner._analyze(run_dir)
    assert analysis['completed_checkpoints'] == 4
    assert analysis['best_by_validation_regret'] is not None


def test_corrupt_checkpoint_or_hash_mismatch_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, db_sha = _build_synthetic_db(tmp_path / 'synthetic.sqlite3')
    run_dir = tmp_path / 'run'
    run_dir.mkdir()
    config = _test_config(db_path, db_sha)
    (run_dir / 'config-manifest.json').write_text(json.dumps(config), encoding='utf-8')
    monkeypatch.setattr(
        eval_2_runner,
        'read_power',
        lambda: {'read_status': 'ok', 'source': 'ac', 'battery_percent': 100},
    )

    eval_2_runner.main(['worker', str(run_dir)])
    # モデルファイルを改ざんすると再開時に拒否される。
    model_file = run_dir / 'checkpoints' / 'stage-2-init4_step_reg.model.json'
    model_file.write_text('{"corrupt": true}', encoding='utf-8')
    with pytest.raises(ValueError, match='checkpoint_model_hash_mismatch'):
        eval_2_runner.main(['worker', str(run_dir)])


def test_pid_reuse_and_permission_error_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / 'run'
    run_dir.mkdir()
    config_file = tmp_path / 'cfg.json'
    config_file.write_text(json.dumps({'stage_id': 's'}), encoding='utf-8')
    (run_dir / 'config-manifest.json').write_text(json.dumps({'stage_id': 's'}), encoding='utf-8')
    (run_dir / 'pending.json').write_text(
        json.dumps({'pid': 12345, 'identity': {'pid': 12345, 'created': 999}}),
        encoding='utf-8',
    )
    (run_dir / 'state.json').write_text(
        json.dumps({'pid': 12345, 'stage': 'running'}),
        encoding='utf-8',
    )

    # 1. PermissionError時はunknownを返し、resume/startは安全停止する。
    def raise_perm(_pid: int) -> dict[str, int] | None:
        raise PermissionError(5, 'Access is denied')

    monkeypatch.setattr(eval_2_runner, 'identity', raise_perm)
    status = eval_2_runner._status(run_dir)
    assert status['process_status'] == 'unknown'
    with pytest.raises(PermissionError, match='cannot verify existing runner pid'):
        eval_2_runner.main(['resume', str(run_dir)])

    # 2. PID再利用（別created時刻）の場合はreusedとして識別し、start/resumeは新しいchildを起動できる。
    monkeypatch.setattr(eval_2_runner, 'identity', lambda pid: {'pid': pid, 'created': 1111})
    status_reused = eval_2_runner._status(run_dir)
    assert status_reused['process_status'] == 'reused'

    launched: list[dict[str, object]] = []

    class DummyHandle:
        pid = 54321

    def fake_child(arguments, cwd, log, *, detached=False):
        launched.append({'arguments': arguments, 'detached': detached, 'log': log})
        return DummyHandle()

    monkeypatch.setattr(eval_2_runner, 'child', fake_child)
    eval_2_runner.main(['launch', str(run_dir), '--config', str(config_file)])
    assert len(launched) == 1
    assert launched[0]['detached'] is False  # CREATE_NO_WINDOW
    assert json.loads((run_dir / 'pending.json').read_bytes())['pid'] == 54321
