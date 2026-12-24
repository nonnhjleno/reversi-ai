"""Eval-2の事前登録済み学習・候補選定をWindows上で独立実行する自律ランナー。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, process_time, sleep
from typing import Any, Literal, cast
from uuid import uuid4

import numpy as np

from reversi_player.eval_2_features import FeatureSpec
from reversi_player.eval_2_patterns import INITIAL_PATTERNS, Pattern, compile_patterns
from tools.eval_2_data import CandidatePosition, read_candidates
from tools.eval_2_protect import audit_ledger, collect_protected_games
from tools.eval_2_train import (
    RankResult,
    RegressionResult,
    collect_rows,
    fit_rank,
    fit_regression,
    selection_sha256,
)
from tools.experiment_environment import PowerPolicy, _memory, read_power, stop_reason
from tools.phase7_longrun_os import Busy, Identity, child, identity, lease, replace_json

_STAGE_ID = 'eval-2-stage-a-learning-20261223-01'
_DEFAULT_DB = Path('../eval-1b/research_data/eval-1b/dataset.sqlite3')
_DEFAULT_DB_SHA256 = '1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a'
_DEFAULT_POP = Path('../eval-1b/research_data/eval-1b/exploration/population.json')
_DEFAULT_POP_SHA256 = 'eab0cfe524d5fd65997680ed9ee53ff5b18ca17cf8b73ba8bb61db7229950374'
_DEFAULT_GA = Path(
    '../game-analysis-1/evaluation_results/game-analysis-1/20261219-01/regression_benchmark.json'
)
_DEFAULT_GA_SHA256 = '4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1'
_DEFAULT_BUDGET_S = 6 * 3600.0
_DEFAULT_ANCHORS = (16, 36, 52)
_DEFAULT_SIZES = (4096, 16384, 50000, 101066)
_DEFAULT_VALIDATION_COUNT = 2211

_SOURCE_FILES = (
    'reversi_player/bitboard.py',
    'reversi_player/eval_2_patterns.py',
    'reversi_player/eval_2_features.py',
    'reversi_player/eval_2_model.py',
    'tools/eval_2_actions.py',
    'tools/eval_2_data.py',
    'tools/eval_2_optimize.py',
    'tools/eval_2_rank.py',
    'tools/eval_2_train.py',
    'tools/eval_2_protect.py',
    'tools/eval_2_runner.py',
    'tools/phase7_longrun_os.py',
    'tools/experiment_environment.py',
)

# 事前登録パターン集合の定義。
_EDGE_CORNER_PATTERNS = compile_patterns(
    (
        (
            'edge10_2x',
            tuple((x, 0) for x in range(8)) + ((1, 1), (6, 1)),
        ),
        (
            'corner2x5',
            tuple((x, y) for y in range(2) for x in range(5)),
        ),
        ('diagonal8', tuple((x, x) for x in range(8))),
    )
)
_LINES_DIAGS_PATTERNS = compile_patterns(
    (
        *((pattern.name, pattern.coordinates) for pattern in INITIAL_PATTERNS),
        ('line8_row2', tuple((x, 1) for x in range(8))),
        ('diag6', tuple((x, x + 2) for x in range(6))),
    )
)
_RICH_PATTERNS = compile_patterns(
    (
        *((pattern.name, pattern.coordinates) for pattern in _LINES_DIAGS_PATTERNS),
        ('line8_row3', tuple((x, 2) for x in range(8))),
        ('diag7', tuple((x, x + 1) for x in range(7))),
        ('diag5', tuple((x, x + 3) for x in range(5))),
    )
)
PATTERN_SETS: dict[str, tuple[Pattern, ...]] = {
    'initial4': INITIAL_PATTERNS,
    'edge_corner': _EDGE_CORNER_PATTERNS,
    'lines_diags': _LINES_DIAGS_PATTERNS,
    'rich': _RICH_PATTERNS,
}


class Hold(RuntimeError):
    """チェックポイントから再開可能な安全停止。"""


@dataclass(frozen=True)
class CandidateSpec:
    """事前登録された学習候補の構成。"""

    candidate_id: str
    pattern_set: str
    mode: Literal['step', 'linear']
    objective: Literal['regression', 'joint']
    mix: float
    selection_metric: Literal['rmse', 'rank_loss']
    rate: float
    momentum: float
    alpha: float
    epochs: int = 300
    patience: int = 30
    min_delta: float = 0.0001
    temperature: float = 2.0
    max_pairs: int = 5_000_000
    scale: int = 100_000


DEFAULT_CANDIDATES: tuple[CandidateSpec, ...] = (
    CandidateSpec(
        'init4_step_reg', 'initial4', 'step', 'regression', 0.0, 'rmse', 0.10, 0.85, 0.001
    ),
    CandidateSpec(
        'init4_lin_reg', 'initial4', 'linear', 'regression', 0.0, 'rmse', 0.10, 0.85, 0.001
    ),
    CandidateSpec(
        'init4_lin_joint', 'initial4', 'linear', 'joint', 0.5, 'rank_loss', 0.05, 0.85, 0.001
    ),
    CandidateSpec(
        'edge_lin_reg', 'edge_corner', 'linear', 'regression', 0.0, 'rmse', 0.10, 0.85, 0.001
    ),
    CandidateSpec(
        'edge_lin_joint', 'edge_corner', 'linear', 'joint', 0.5, 'rank_loss', 0.05, 0.85, 0.001
    ),
    CandidateSpec(
        'lines_lin_reg', 'lines_diags', 'linear', 'regression', 0.0, 'rmse', 0.10, 0.85, 0.001
    ),
)


def _digest(path: Path) -> str:
    """ファイル実bytesのSHA-256を返す。"""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _json_sha256(payload: object) -> str:
    """JSON正規化表現のSHA-256を返す。"""
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode(
        'utf-8'
    )
    return hashlib.sha256(encoded).hexdigest()


def _probe_identity(pid: int, expected: Identity | None) -> tuple[str, Identity | None, str | None]:
    """PIDと生成時刻を照合し、Access Denied等も安全に識別する。"""
    try:
        current = identity(pid)
    except OSError as exc:
        return 'unknown', None, repr(exc)
    if current is None:
        return 'dead', None, None
    if expected is not None and current != expected:
        return 'reused', current, None
    return 'alive', current, None


def default_config() -> dict[str, Any]:
    """Stage A事前登録の既定設定辞書を返す。"""
    return {
        'stage_id': _STAGE_ID,
        'database': str(_DEFAULT_DB),
        'database_sha256': _DEFAULT_DB_SHA256,
        'population': str(_DEFAULT_POP),
        'population_sha256': _DEFAULT_POP_SHA256,
        'game_analysis': str(_DEFAULT_GA),
        'game_analysis_sha256': _DEFAULT_GA_SHA256,
        'anchors': list(_DEFAULT_ANCHORS),
        'sizes': list(_DEFAULT_SIZES),
        'validation_count': _DEFAULT_VALIDATION_COUNT,
        'budget_seconds': _DEFAULT_BUDGET_S,
        'min_free_disk_bytes': 8 * 1024**3,
        'min_available_memory_bytes': 2 * 1024**3,
        'candidates': [
            {
                'candidate_id': c.candidate_id,
                'pattern_set': c.pattern_set,
                'mode': c.mode,
                'objective': c.objective,
                'mix': c.mix,
                'selection_metric': c.selection_metric,
                'rate': c.rate,
                'momentum': c.momentum,
                'alpha': c.alpha,
                'epochs': c.epochs,
                'patience': c.patience,
                'min_delta': c.min_delta,
                'temperature': c.temperature,
                'max_pairs': c.max_pairs,
                'scale': c.scale,
            }
            for c in DEFAULT_CANDIDATES
        ],
    }


def _parse_candidate(raw: dict[str, Any]) -> CandidateSpec:
    """設定辞書の候補エントリを検証して返す。"""
    pattern_set = str(raw['pattern_set'])
    if pattern_set not in PATTERN_SETS:
        raise ValueError(f'unknown_pattern_set: {pattern_set}')
    mode = str(raw['mode'])
    if mode not in ('step', 'linear'):
        raise ValueError(f'invalid_mode: {mode}')
    objective = str(raw['objective'])
    if objective not in ('regression', 'joint'):
        raise ValueError(f'invalid_objective: {objective}')
    selection_metric = str(raw['selection_metric'])
    if selection_metric not in ('rmse', 'rank_loss'):
        raise ValueError(f'invalid_selection_metric: {selection_metric}')
    return CandidateSpec(
        candidate_id=str(raw['candidate_id']),
        pattern_set=pattern_set,
        mode=cast(Literal['step', 'linear'], mode),
        objective=cast(Literal['regression', 'joint'], objective),
        mix=float(raw['mix']),
        selection_metric=cast(Literal['rmse', 'rank_loss'], selection_metric),
        rate=float(raw['rate']),
        momentum=float(raw['momentum']),
        alpha=float(raw['alpha']),
        epochs=int(raw.get('epochs', 300)),
        patience=int(raw.get('patience', 30)),
        min_delta=float(raw.get('min_delta', 0.0001)),
        temperature=float(raw.get('temperature', 2.0)),
        max_pairs=int(raw.get('max_pairs', 5_000_000)),
        scale=int(raw.get('scale', 100_000)),
    )


def _emit(root: Path, stage_id: str, **state: object) -> None:
    """監視用の最新状態と追記履歴を保存する。"""
    row: dict[str, object] = {
        'experiment': stage_id,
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


def _resource(
    root: Path,
    started: float,
    budget_seconds: float,
    min_disk_bytes: int,
    min_memory_bytes: int,
) -> dict[str, object]:
    """タスク境界でユーザー停止、予算時間、電源、メモリ、空き容量を確認する。"""
    if (root / 'pause.request').exists():
        raise Hold('pause requested')
    if perf_counter() - started >= budget_seconds:
        raise Hold('registered time budget reached')
    power = read_power()
    free = shutil.disk_usage(root).free
    reason = stop_reason(power, PowerPolicy(battery_stop_percent=20, require_ac=True))
    memory = _memory()
    if memory is None or int(memory['available_bytes']) < min_memory_bytes:
        raise Hold('available memory below threshold or unavailable')
    if reason or free < min_disk_bytes:
        raise Hold(reason or 'free disk below threshold')
    return {
        'disk_free_bytes': free,
        'power': power,
        'logical_cpus': os.cpu_count(),
        'memory': memory,
    }


def _collect_protected(root: Path, config: dict[str, Any]) -> frozenset[str]:
    """保護対局を収集・検証し、protected-games.jsonと照合する。"""
    receipt = root / 'protected-games.json'
    if config.get('protected_games') is not None:
        # テスト等で明示的に保護ゲーム列が与えられた場合でも形式と台帳監査を通す。
        audit_ledger(Path(str(config['database'])), str(config['database_sha256']))
        games = tuple(sorted(str(g) for g in config['protected_games']))
        payload: dict[str, object] = {
            'database_sha256': config['database_sha256'],
            'protected_games': list(games),
            'count': len(games),
        }
    else:
        pg = collect_protected_games(
            Path(str(config['database'])),
            str(config['database_sha256']),
            Path(str(config['population'])),
            str(config['population_sha256']),
            Path(str(config['game_analysis'])),
            str(config['game_analysis_sha256']),
        )
        games = pg.games
        payload = {
            'database_sha256': pg.database_sha256,
            'protected_games': list(games),
            'count': len(games),
            'stats': pg.stats,
        }
    if receipt.exists():
        previous = json.loads(receipt.read_bytes())
        if previous.get('protected_games') != payload['protected_games']:
            raise ValueError('protected_games_changed')
    else:
        replace_json(receipt, payload)
    return frozenset(games)


def _checkpoint_paths(root: Path, size: int, candidate_id: str) -> tuple[Path, Path]:
    """checkpointメタJSONとモデルJSONのパスを返す。"""
    directory = root / 'checkpoints'
    directory.mkdir(exist_ok=True)
    stem = f'stage-{size}-{candidate_id}'
    return directory / f'{stem}.json', directory / f'{stem}.model.json'


def _verify_existing_checkpoint(
    meta_path: Path,
    model_path: Path,
    *,
    config_sha256: str,
    database_sha256: str,
    train_sha: str,
    val_sha: str,
    size: int,
    candidate_id: str,
) -> dict[str, Any] | None:
    """既存checkpointが存在する場合に完全一致とファイル破損を検証する。"""
    if not meta_path.exists() and not model_path.exists():
        return None
    if not meta_path.exists() or not model_path.exists():
        raise ValueError(f'incomplete_checkpoint: {meta_path.name}')
    meta = json.loads(meta_path.read_bytes())
    if not isinstance(meta, dict):
        raise ValueError(f'corrupt_checkpoint_meta: {meta_path.name}')
    if (
        meta.get('config_sha256') != config_sha256
        or meta.get('database_sha256') != database_sha256
        or meta.get('train_selection_sha256') != train_sha
        or meta.get('validation_selection_sha256') != val_sha
        or meta.get('train_positions') != size
        or meta.get('candidate_id') != candidate_id
    ):
        raise ValueError(f'checkpoint_contract_mismatch: {meta_path.name}')
    expected_model_sha = meta.get('model_sha256')
    if type(expected_model_sha) is not str or _digest(model_path) != expected_model_sha:
        raise ValueError(f'checkpoint_model_hash_mismatch: {model_path.name}')
    return meta


def _run_task(
    *,
    root: Path,
    config_sha256: str,
    database_sha256: str,
    train_positions: Sequence[CandidatePosition],
    validation_positions: Sequence[CandidatePosition],
    train_sha: str,
    val_sha: str,
    train_excluded: int,
    val_excluded: int,
    size: int,
    anchors: tuple[int, ...],
    candidate: CandidateSpec,
) -> tuple[dict[str, Any], bool]:
    """1つの規模×候補タスクを実行するか、検証済みcheckpointを再利用する。"""
    meta_path, model_path = _checkpoint_paths(root, size, candidate.candidate_id)
    reused = _verify_existing_checkpoint(
        meta_path,
        model_path,
        config_sha256=config_sha256,
        database_sha256=database_sha256,
        train_sha=train_sha,
        val_sha=val_sha,
        size=size,
        candidate_id=candidate.candidate_id,
    )
    if reused is not None:
        return reused, True

    patterns = PATTERN_SETS[candidate.pattern_set]
    spec = FeatureSpec(patterns, anchors, candidate.mode)
    sparse_train = collect_rows(train_positions, spec).sparse(spec.width)
    used_cols = int(len(np.unique(sparse_train.columns)))
    unseen_rate = float(1.0 - used_cols / spec.width)

    if candidate.objective == 'regression':
        result: RegressionResult | RankResult = fit_regression(
            train_positions,
            validation_positions,
            spec,
            alpha=candidate.alpha,
            rate=candidate.rate,
            epochs=candidate.epochs,
            patience=candidate.patience,
            min_delta=candidate.min_delta,
            scale=candidate.scale,
            momentum=candidate.momentum,
        )
    else:
        result = fit_rank(
            train_positions,
            validation_positions,
            spec,
            alpha=candidate.alpha,
            mix=candidate.mix,
            temperature=candidate.temperature,
            rate=candidate.rate,
            epochs=candidate.epochs,
            patience=candidate.patience,
            min_delta=candidate.min_delta,
            selection_metric=candidate.selection_metric,
            max_pairs=candidate.max_pairs,
            scale=candidate.scale,
            momentum=candidate.momentum,
        )

    replace_json(model_path, result.model.to_dict())
    model_sha = _digest(model_path)
    meta: dict[str, Any] = {
        'config_sha256': config_sha256,
        'database_sha256': database_sha256,
        'candidate_id': candidate.candidate_id,
        'pattern_set': candidate.pattern_set,
        'mode': candidate.mode,
        'anchors': list(anchors),
        'objective': candidate.objective,
        'mix': candidate.mix,
        'selection_metric': candidate.selection_metric,
        'train_positions': len(train_positions),
        'validation_positions': len(validation_positions),
        'train_selection_sha256': train_sha,
        'validation_selection_sha256': val_sha,
        'excluded': {'train': train_excluded, 'validation': val_excluded},
        'feature_width': spec.width,
        'used_columns': used_cols,
        'unseen_rate': unseen_rate,
        'best_epoch': result.fit.best_epoch,
        'stop_reason': getattr(result.fit, 'stop_reason', 'completed'),
        'metrics': result.metrics,
        'quantization_error': result.quantization_error,
        'model_file': model_path.name,
        'model_sha256': model_sha,
    }
    replace_json(meta_path, meta)
    return meta, False


def _run(root: Path, config: dict[str, Any], config_sha256: str) -> None:
    """全規模×全候補の学習を順次実行し、進捗・ETA・原証拠を更新する。"""
    started = perf_counter()
    stage_id = str(config['stage_id'])
    db_path = Path(str(config['database']))
    db_sha = str(config['database_sha256'])
    anchors = tuple(int(a) for a in config['anchors'])
    sizes = tuple(int(s) for s in config['sizes'])
    val_count = int(config['validation_count'])
    budget_seconds = float(config['budget_seconds'])
    min_disk = int(config.get('min_free_disk_bytes', 8 * 1024**3))
    min_mem = int(config.get('min_available_memory_bytes', 2 * 1024**3))
    candidates = tuple(_parse_candidate(c) for c in config['candidates'])

    total_tasks = len(sizes) * len(candidates)
    _emit(
        root,
        stage_id,
        stage='prepare',
        completed_tasks=0,
        total_tasks=total_tasks,
        eta_seconds=None,
        **_resource(root, started, budget_seconds, min_disk, min_mem),
    )

    protected = _collect_protected(root, config)
    validation_positions, val_excluded = read_candidates(
        db_path, db_sha, protected, 'validation', val_count
    )
    val_sha = selection_sha256(validation_positions)

    completed = 0
    fit_durations: list[float] = []
    for size in sizes:
        train_positions, train_excluded = read_candidates(db_path, db_sha, protected, 'train', size)
        train_sha = selection_sha256(train_positions)
        for candidate in candidates:
            resource = _resource(root, started, budget_seconds, min_disk, min_mem)
            _emit(
                root,
                stage_id,
                stage='running',
                current_size=size,
                current_candidate=candidate.candidate_id,
                completed_tasks=completed,
                total_tasks=total_tasks,
                eta_seconds=(
                    (sum(fit_durations) / len(fit_durations)) * (total_tasks - completed)
                    if fit_durations
                    else None
                ),
                **resource,
            )
            task_started = perf_counter()
            meta, reused = _run_task(
                root=root,
                config_sha256=config_sha256,
                database_sha256=db_sha,
                train_positions=train_positions,
                validation_positions=validation_positions,
                train_sha=train_sha,
                val_sha=val_sha,
                train_excluded=train_excluded,
                val_excluded=val_excluded,
                size=size,
                anchors=anchors,
                candidate=candidate,
            )
            elapsed = perf_counter() - task_started
            if not reused:
                fit_durations.append(elapsed)
            completed += 1
            eta = (
                (sum(fit_durations) / len(fit_durations)) * (total_tasks - completed)
                if fit_durations
                else None
            )
            _emit(
                root,
                stage_id,
                stage='checkpoint_saved',
                current_size=size,
                current_candidate=candidate.candidate_id,
                reused=reused,
                task_elapsed_seconds=elapsed,
                completed_tasks=completed,
                total_tasks=total_tasks,
                eta_seconds=eta,
                metrics=meta['metrics'],
                unseen_rate=meta['unseen_rate'],
            )

    _emit(
        root,
        stage_id,
        stage='review',
        reason='all preregistered Stage A learning sizes and candidates completed',
        completed_tasks=completed,
        total_tasks=total_tasks,
        eta_seconds=0.0,
    )


def _analyze(root: Path) -> dict[str, Any]:
    """完了済みcheckpoint群を検証して集計し、test非使用を確認する。"""
    config_path = root / 'config-manifest.json'
    if not config_path.exists():
        raise FileNotFoundError(config_path)
    config = json.loads(config_path.read_bytes())
    config_sha = _json_sha256(config)
    checkpoints_dir = root / 'checkpoints'
    entries: list[dict[str, Any]] = []
    if checkpoints_dir.exists():
        for path in sorted(checkpoints_dir.glob('stage-*.json')):
            if path.name.endswith('.model.json'):
                continue
            meta = json.loads(path.read_bytes())
            if meta.get('config_sha256') != config_sha:
                raise ValueError(f'config_sha256_mismatch: {path.name}')
            model_path = checkpoints_dir / str(meta['model_file'])
            if _digest(model_path) != meta.get('model_sha256'):
                raise ValueError(f'model_hash_mismatch: {model_path.name}')
            entries.append(
                {
                    'file': path.name,
                    'train_positions': meta['train_positions'],
                    'candidate_id': meta['candidate_id'],
                    'unseen_rate': meta['unseen_rate'],
                    'best_epoch': meta['best_epoch'],
                    'metrics': meta['metrics'],
                }
            )
    best_by_regret = None
    if entries:
        best_by_regret = min(entries, key=lambda item: float(item['metrics']['regret']))
    return {
        'stage_id': config['stage_id'],
        'config_sha256': config_sha,
        'completed_checkpoints': len(entries),
        'best_by_validation_regret': best_by_regret,
        'results': entries,
    }


def _status(root: Path) -> dict[str, Any]:
    """現在状態とプロセス生存・PID再利用・PermissionErrorを報告する。"""
    state_path = root / 'state.json'
    if not state_path.exists():
        raise FileNotFoundError(state_path)
    current = json.loads(state_path.read_bytes())
    pending_path = root / 'pending.json'
    expected: Identity | None = None
    if pending_path.exists():
        pending = json.loads(pending_path.read_bytes())
        if pending.get('pid') == current.get('pid'):
            expected = cast(Identity | None, pending.get('identity'))
    proc_status, proc_identity, proc_error = _probe_identity(int(current['pid']), expected)
    exit_path = root / 'worker-exit.json'
    exit_info = json.loads(exit_path.read_bytes()) if exit_path.exists() else None
    return {
        **current,
        'process_status': proc_status,
        'current_process': proc_identity,
        'process_probe_error': proc_error,
        'worker_exit': exit_info,
    }


def main(argv: Sequence[str] | None = None) -> None:
    """start/launch、status、pause、resume、analyze、workerを提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'action',
        choices=('start', 'launch', 'resume', 'status', 'pause', 'analyze', 'worker'),
    )
    parser.add_argument('directory', type=Path)
    parser.add_argument('--config', type=Path, default=None)
    args = parser.parse_args(argv)
    root = args.directory.resolve()

    if args.action == 'analyze':
        print(json.dumps(_analyze(root), ensure_ascii=False, indent=2))
        return
    if args.action == 'status':
        print(json.dumps(_status(root), ensure_ascii=False))
        return
    if args.action == 'pause':
        root.mkdir(parents=True, exist_ok=True)
        (root / 'pause.request').touch()
        return

    if args.action in ('start', 'launch', 'resume'):
        root.mkdir(parents=True, exist_ok=True)
        with lease(root / 'launch.lock'), lease(root / 'worker.lock'):
            pending_path = root / 'pending.json'
            if pending_path.exists():
                pending = json.loads(pending_path.read_bytes())
                status, _, err = _probe_identity(
                    int(pending['pid']), cast(Identity | None, pending.get('identity'))
                )
                if status == 'alive':
                    raise ValueError('runner already alive')
                if status == 'unknown':
                    raise PermissionError(f'cannot verify existing runner pid: {err}')
            config_path = root / 'config-manifest.json'
            if args.action in ('start', 'launch'):
                if args.config is not None:
                    config = json.loads(args.config.read_bytes())
                else:
                    config = default_config()
                if config_path.exists():
                    if json.loads(config_path.read_bytes()) != config:
                        raise ValueError('registered config changed')
                else:
                    replace_json(config_path, config)
            else:
                if not config_path.exists():
                    raise FileNotFoundError(config_path)
                (root / 'pause.request').unlink(missing_ok=True)
            log_path = root / f'worker-{uuid4().hex}.log'
            handle = child(
                [sys.executable, '-B', '-m', 'tools.eval_2_runner', 'worker', str(root)],
                Path.cwd(),
                log_path,
                detached=True,
            )
            replace_json(
                pending_path,
                {
                    'pid': handle.pid,
                    'identity': identity(handle.pid),
                    'log_file': log_path.name,
                },
            )
            print(f'PID {handle.pid}')
        return

    # workerモード
    for attempt in range(100):
        try:
            with lease(root / 'launch.lock'):
                break
        except Busy:
            if attempt == 99:
                raise
            sleep(0.05)

    exit_code = 1
    stage_id = _STAGE_ID
    try:
        with lease(root / 'worker.lock'):
            config = json.loads((root / 'config-manifest.json').read_bytes())
            stage_id = str(config['stage_id'])
            config_sha = _json_sha256(config)
            fingerprint = {name: _digest(Path(name)) for name in _SOURCE_FILES}
            receipt = root / 'source-manifest.json'
            if receipt.exists() and json.loads(receipt.read_bytes()) != fingerprint:
                raise ValueError('registered sources changed')
            replace_json(receipt, fingerprint)
            try:
                _run(root, config, config_sha)
                exit_code = 0
            except Hold as exc:
                _emit(root, stage_id, stage='paused', reason=str(exc))
                exit_code = 0
            except Exception as exc:
                _emit(root, stage_id, stage='failed', reason=repr(exc))
                raise
    finally:
        replace_json(
            root / 'worker-exit.json',
            {
                'experiment': stage_id,
                'pid': os.getpid(),
                'exit_code': exit_code,
                'utc': datetime.now(timezone.utc).isoformat(),
            },
        )


if __name__ == '__main__':
    main()
