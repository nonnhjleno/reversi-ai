"""固定条件の開発用対局を、先後ペア単位で取得して再開する。"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager, nullcontext
from functools import partial
from hashlib import file_digest
import json
from multiprocessing import get_context
import sys
from pathlib import Path
import re
from typing import TYPE_CHECKING
from uuid import uuid4

from tools.experiment_environment import EnvironmentStop, PairObservation, observe_pair
from tools.phase7_longrun_os import lease, replace_json

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from tools.experiment_environment import PowerPolicy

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
    environment: PowerPolicy | None,
    workers: int,
    reuse_completed: Callable[[Path, R], bool] | None = None,
    finalize_environment: Callable[[Path, R, PairObservation], R] | None = None,
) -> R:
    """未完や破損した試行を保全し、再利用できる試行の有無を確認する。

    完了試行を検証した後、必要な場合は呼び出し元の事前登録済み条件で
    再利用可否を判定する。不適格な完了試行もそのまま保存する。
    """
    key, task = item
    pair = root / key
    pair.mkdir(exist_ok=True)
    with _lease(pair / 'pair.lock'):
        if environment is not None and environment.require_ac:
            for prior_attempt in sorted(path for path in pair.iterdir() if path.is_dir()):
                environment_path = prior_attempt / 'environment.json'
                if not environment_path.is_file():
                    raise ValueError('pair_environment_ac_evidence_missing')
                try:
                    environment_record = json.loads(environment_path.read_bytes())
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                    raise ValueError('pair_environment_ac_evidence_unreadable') from error
                if (
                    not isinstance(environment_record, dict)
                    or environment_record.get('require_ac') is not True
                ):
                    raise ValueError('pair_environment_ac_policy_mismatch')
                stop_reason = environment_record.get('stop_reason')
                if isinstance(stop_reason, str):
                    raise EnvironmentStop(
                        stop_reason,
                        pair_complete=(prior_attempt / 'complete.json').is_file(),
                    )
                if stop_reason is not None:
                    raise ValueError('pair_environment_stop_reason_invalid')
        reusable = []
        reusable_attempt: Path | None = None
        rejected = {}
        for marker in sorted(pair.glob('*/complete.json')):
            attempt = marker.parent
            try:
                if json.loads(marker.read_bytes()) != _inventory(attempt):
                    raise ValueError('pair_artifact_mismatch')
                result = verify(attempt, task)
                if reuse_completed is None or reuse_completed(attempt, result):
                    reusable.append(result)
                    reusable_attempt = attempt
            except (OSError, ValueError) as error:
                rejected[attempt.name] = str(error)
        if len(reusable) > 1:
            raise ValueError(f'duplicate_complete_pair:{key}')
        if reusable:
            if environment is not None and environment.require_ac:
                if reusable_attempt is None:
                    raise ValueError('pair_environment_ac_evidence_missing')
                try:
                    environment_record = json.loads(
                        (reusable_attempt / 'environment.json').read_bytes()
                    )
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                    raise ValueError('pair_environment_ac_evidence_unreadable') from error
                if (
                    not isinstance(environment_record, dict)
                    or environment_record.get('require_ac') is not True
                ):
                    raise ValueError('pair_environment_ac_policy_mismatch')
                stop_reason = environment_record.get('stop_reason')
                if isinstance(stop_reason, str):
                    raise EnvironmentStop(stop_reason, pair_complete=True)
                if stop_reason is not None:
                    raise ValueError('pair_environment_stop_reason_invalid')
            return reusable[0]
        attempt = pair / uuid4().hex[:12]
        attempt.mkdir()
        if rejected:
            replace_json(attempt / 'rejected_attempts.json', rejected)
        try:
            monitor = (
                nullcontext()
                if environment is None
                else observe_pair(attempt, environment, workers=workers)
            )
            with monitor as observation:
                result = collect(attempt, task)
            if (
                observation is not None
                and observation.stop is not None
                and finalize_environment is not None
            ):
                result = finalize_environment(attempt, result, observation)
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
        if observation is not None and observation.stop:
            raise EnvironmentStop(observation.stop, pair_complete=True)
        return result


def schedule_record(
    workers: int,
    pairs: Iterable[str],
    inputs: Mapping[str, object],
    environment: PowerPolicy | None,
) -> dict[str, object]:
    """再開時に照合する対局順と監視条件を同じ形で保存する。"""
    plan = {'version': 1, 'workers': workers, 'pairs': list(pairs), 'inputs': dict(inputs)}
    if environment is not None:
        policy: dict[str, int | bool] = {'battery_stop_percent': environment.battery_stop_percent}
        if environment.require_ac:
            policy['require_ac'] = True
        plan['environment'] = policy
    return plan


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
    environment: PowerPolicy | None = None,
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
        plan = schedule_record(workers, tasks, inputs, environment)
        if resume:
            if json.loads(schedule.read_bytes()) != plan:
                raise ValueError('pair_schedule_changed')
        else:
            replace_json(schedule, plan)
        count = min(workers, len(jobs))
        acquire = partial(
            _pair,
            root=root,
            collect=collect,
            verify=verify,
            environment=environment,
            workers=count,
        )
        if count == 1:
            results = [acquire(job) for job in jobs]
        else:
            executor = ProcessPoolExecutor(max_workers=count, mp_context=get_context('spawn'))
            try:
                batch_size = count if environment is not None else len(jobs)
                results = []
                for offset in range(0, len(jobs), batch_size):
                    results.extend(
                        executor.map(acquire, jobs[offset : offset + batch_size], chunksize=1)
                    )
            finally:
                executor.shutdown(cancel_futures=True)
        if publish is not None:
            publish(results)
        return results
