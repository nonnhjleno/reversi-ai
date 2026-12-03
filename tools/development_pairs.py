"""固定条件の開発用対局を、先後ペア単位で取得して再開する。"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from functools import partial
from hashlib import file_digest
import json
from multiprocessing import get_context
import sys
from pathlib import Path
import re
from typing import TYPE_CHECKING
from uuid import uuid4

from tools.phase7_longrun_os import lease, replace_json

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

if sys.platform != 'win32':
    import fcntl


@contextmanager
def _lease(path: Path) -> Iterator[None]:
    """実行中の親またはワーカーに、OSが解放する排他ロックを持たせる。"""
    if sys.platform == 'win32':
        with lease(path):
            yield
    else:
        with path.open('a+b') as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def _inventory(attempt: Path) -> dict[str, str]:
    """完了マーカー自身を除く、試行内の全ファイルのSHA-256を返す。"""
    result = {}
    for path in sorted(attempt.rglob('*')):
        if path != attempt / 'complete.json' and path.is_file():
            with path.open('rb') as stream:
                result[path.relative_to(attempt).as_posix()] = file_digest(
                    stream, 'sha256'
                ).hexdigest()
    return result


def _pair[T, R](
    item: tuple[str, T],
    *,
    root: Path,
    collect: Callable[[Path, T], R],
    verify: Callable[[Path, T], R],
) -> R:
    """未完や破損した試行を保全し、再利用できる試行の有無を確認する。"""
    key, task = item
    pair = root / key
    pair.mkdir(exist_ok=True)
    with _lease(pair / 'pair.lock'):
        reusable = []
        rejected = {}
        for marker in sorted(pair.glob('*/complete.json')):
            attempt = marker.parent
            try:
                if json.loads(marker.read_bytes()) != _inventory(attempt):
                    raise ValueError('pair_artifact_mismatch')
                reusable.append(verify(attempt, task))
            except (OSError, ValueError) as error:
                rejected[attempt.name] = str(error)
        if len(reusable) > 1:
            raise ValueError(f'duplicate_complete_pair:{key}')
        if reusable:
            return reusable[0]
        attempt = pair / uuid4().hex[:12]
        attempt.mkdir()
        if rejected:
            replace_json(attempt / 'rejected_attempts.json', rejected)
        try:
            result = collect(attempt, task)
            evidence = _inventory(attempt)
            if not evidence:
                raise ValueError('pair_artifacts_required')
            replace_json(attempt / 'complete.json', evidence)
        except BaseException as error:
            try:
                replace_json(attempt / 'error.json', {'error': repr(error)})
            except OSError as write_error:
                error.add_note(f'pair_error_write_failed:{write_error}')
            raise
        return result


def run_pairs[T, R](
    root: Path,
    tasks: Mapping[str, T],
    inputs: Mapping[str, object],
    collect: Callable[[Path, T], R],
    verify: Callable[[Path, T], R],
    *,
    workers: int,
    resume: bool = False,
    publish: Callable[[list[R]], None] | None = None,
) -> list[R]:
    """明示した順序で結果を返す。collectとverifyは子プロセスから呼べる関数を渡す。"""
    jobs = tuple(tasks.items())
    if workers < 1 or not jobs:
        raise ValueError('positive_workers_and_pairs_required')
    if any(re.fullmatch(r'[0-9]+-[a-z][a-z0-9_-]*', key) is None for key, _ in jobs):
        raise ValueError('invalid_pair_key')
    if resume and not root.is_dir():
        raise ValueError('schedule_required_for_resume')
    root.mkdir(parents=True, exist_ok=resume)
    with _lease(root / 'run.lock'):
        schedule = root / 'schedule.json'
        plan = {'version': 1, 'workers': workers, 'pairs': list(tasks), 'inputs': dict(inputs)}
        if resume:
            if json.loads(schedule.read_bytes()) != plan:
                raise ValueError('pair_schedule_changed')
        else:
            replace_json(schedule, plan)
        acquire = partial(_pair, root=root, collect=collect, verify=verify)
        count = min(workers, len(jobs))
        if count == 1:
            results = [acquire(job) for job in jobs]
        else:
            executor = ProcessPoolExecutor(max_workers=count, mp_context=get_context('spawn'))
            try:
                results = list(executor.map(acquire, jobs, chunksize=1))
            finally:
                executor.shutdown(cancel_futures=True)
        if publish is not None:
            publish(results)
        return results
