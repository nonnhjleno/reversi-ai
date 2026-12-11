"""Manual-Bをローカルで登録・実行・再開する。"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import platform
import re
import subprocess
import sys
from pathlib import Path
from time import perf_counter, time
from typing import cast
from uuid import uuid4

from harness import openings
from tools import development_pairs
from tools.manual_b_backend import (
    Environment,
    PairTask,
    Raw,
    collect_pair,
    combine,
    eligible,
    read,
    sha,
    startup_recovery,
    verify_pair,
)
from tools.manual_b_state import (
    BASELINE,
    FIXED_DESIGN,
    MAX_ROUNDS,
    MODES,
    STAGED_BOUNDARIES,
    STAGED_DESIGN,
    Event,
    Progress,
    Request,
    Result,
    SearchDesign,
    digest,
    reconstruct,
)
from tools.phase7_longrun_os import replace_json

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / 'benchmark_sets/manual_b/20261206-01.json'
STUDY_BASE = '6f19347000f6aef9d12902f62ca7b10984b139d0'
C_STUDY_BASE = '20898caa488ac849268d34cf2e4bad1994d684d0'
C_VARIANT = 'manual-c-staged-s05'
SHA256 = re.compile('[0-9a-f]{64}')


class SafeStop(RuntimeError):
    """安全な境界で実行を止め、停止理由と原証拠を残す。"""


def common_assets() -> Path:
    """通常checkoutとリンクworktreeに共通の履歴資産を探す。"""
    common = (
        subprocess.check_output(
            ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
            cwd=ROOT,
        )
        .decode('utf-8')
        .strip()
    )
    return Path(common).resolve().parent / 'evaluation_results'


def _design(config: Raw) -> SearchDesign:
    """設定に対応する係数探索を返す。未対応variantは登録検査で拒否する。"""
    return STAGED_DESIGN if config.get('variant') == C_VARIANT else FIXED_DESIGN


def registered(path: Path) -> Raw:
    """本番規模、選定条件、序盤集合の整合性を確認する。"""
    config = read(path)
    design = _design(config)
    staged = design is STAGED_DESIGN
    expected = {
        'base': C_STUDY_BASE if staged else STUDY_BASE,
        'variant': C_VARIANT if staged else 'manual-mobility',
        'baseline': list(design.baseline),
        'names': list(design.names),
        'steps': list(design.steps),
        'order': list(design.order),
        'bounds': [list(item) for item in design.bounds],
        'caps': design.limits,
        'max_rounds': MAX_ROUNDS,
        'max_evaluations': design.max_evaluations,
        'thresholds': {
            'local_rate_exclusive': 0.50,
            'progress_rate_inclusive': 0.55,
            'margin_exclusive': 0,
        },
        'parallelism': {
            'd3': 2,
            'd5': 1,
            'mt': 1,
            'batch_size': 2,
            'startup_retry_limit': 1,
            'fallback_workers': 1,
        },
        'time': {
            'startup_s': 5,
            'command_s': 1,
            'genmove_s': 10,
            'target_s': 7,
            'internal_ms': 6500,
            'cpu_ratio': 1.20,
            'stable_recovery_samples': 2,
            'recovery_interval_s': 15,
        },
        'engine': {
            'board': 'bitboard',
            'order': 'static',
            'tt': 0,
            'safety': 'ordinary referee and raw diagnostic; descriptive',
        },
    }
    if staged:
        expected['staged'] = {
            'boundaries': list(STAGED_BOUNDARIES),
            'stage_of': 'leaf_occupied',
            'opponent_evaluation': dict.fromkeys(design.stages[:3], 'staged') | {'c4': 'fixed'},
            'step_shrink': 'max(1, step // 2)',
        }
    for key, value in expected.items():
        if config.get(key) != value:
            raise ValueError(f'preregistered setting differs: {key}')
    if not re.fullmatch('[0-9]{8}-[0-9]{2}', config['experiment']):
        raise ValueError('invalid experiment ID')
    if config['scale']['bootstrap_replicates'] != 20_000:
        raise ValueError('invalid bootstrap count')
    if set(config['pools']) != {*design.stages, 'smoke'}:
        raise ValueError('missing or unknown opening pools')
    orbits = set()
    for name, pool in config['pools'].items():
        if len(pool['populations']) != (2 if name == 'smoke' else 12):
            raise ValueError('incorrect pool size')
        for population in pool['populations']:
            validated = openings.validate_population(population)
            (entry,) = validated['entries']
            orbit = entry['orbit_id']
            if (
                orbit in orbits
                or sum(move['position'] is not None for move in entry['moves']) != 12
            ):
                raise ValueError('duplicate orbit or improper opening length')
            orbits.add(orbit)
    if len(orbits) != 50 or sum(config['caps'].values()) != sum(design.limits.values()):
        raise ValueError('unexpected scale')
    return config


def _anchored(root: Path, name: str) -> Path:
    """登録された相対パスを対応する資産フォルダ内に解決する。"""
    path = (root / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError(f'asset path outside custody root: {name}')
    return path


def _check_hashes(root: Path, entries: dict[str, str]) -> None:
    """実行対象の変更を相対パスとSHA-256で検出する。"""
    for name, expected in entries.items():
        if not SHA256.fullmatch(expected) or sha(_anchored(root, name)) != expected:
            raise ValueError(f'pre-registered asset differs: {name}')


def _current_sources() -> dict[str, str]:
    """ランナー、対局ハーネスと既存ペア管理・OS処理の実行ソースを固定する。"""
    paths = [
        *ROOT.glob('tools/manual_b*.py'),
        *ROOT.glob('harness/*.py'),
        ROOT / 'tools/development_pairs.py',
        ROOT / 'tools/phase7_longrun_os.py',
        ROOT / 'tools/evidence.py',
        ROOT / 'tools/phase9b_compare.py',
    ]
    return {
        p.relative_to(ROOT).as_posix(): hashlib.sha256(
            p.read_bytes().replace(b'\r\n', b'\n')
        ).hexdigest()
        for p in sorted(paths)
    }


class Study:
    """事前登録、排他実行、一致条件キャッシュとペアの受領証を管理する。"""

    def __init__(self, path: Path, assets: Path, *, smoke: bool = False, trial: str = '') -> None:
        self.config = registered(path)
        self.design = _design(self.config)
        self.study_name = 'manual-c' if self.design is STAGED_DESIGN else 'manual-b'
        self.config_path = path
        self.config_sha = sha(path)
        self.assets = assets.resolve()
        self.smoke = smoke
        if trial and (not smoke or not re.fullmatch('[a-z0-9][a-z0-9-]{0,19}', trial)):
            raise ValueError('invalid smoke trial identifier')
        purpose = 'smoke' if smoke else 'production'
        if trial:
            purpose += f'-{trial}'
        self.output = self.assets / self.study_name / self.config['experiment'] / purpose
        self.runner_path = self.output / 'registration.json'
        self.history_path = self.output / 'journal.json'
        self.status_path = self.output / 'status.json'
        self.stop_path = self.output / 'stop-request.json'
        self.environment: Environment | None = None
        self.wait_seconds = 0.0

    def verify_assets(self, *, protection: bool) -> None:
        """凍結したAIと再利用モジュールを読み込み前に照合する。"""
        if (
            sys.version_info[:3] != (3, 13, 5)
            or sys.platform != 'win32'
            or sys.prefix != sys.base_prefix
        ):
            raise ValueError('direct Windows CPython 3.13.5 is required for local study execution')
        _check_hashes(self.assets, self.config['helpers'])
        _check_hashes(self.assets / 'manual-a/20261205-01/runtime', self.config['runtime'])
        if protection:
            _check_hashes(self.assets.parent, self.config['protected'])
            old = self.assets / 'manual-a/20261205-01/publication.json'
            if sha(old) != self.config['prior_quality']['manual_a_publication_sha256']:
                raise ValueError('Manual-A publication evidence differs')

    def prepare(self) -> None:
        """ランタイム、ハーネス、実行条件を固定して再開と照合する。"""
        self.verify_assets(protection=True)
        source = _current_sources()
        planned = self.config.get('source_files', {})
        if planned and source != planned:
            raise ValueError('current source differs from the published plan')
        registration = {
            'configuration_sha256': self.config_sha,
            'runtime': self.config['runtime'],
            'sources': source,
            'executable': str(Path(sys.executable).resolve()),
            'python': sys.version,
            'platform': platform.platform(),
            'computer': platform.node(),
            'purpose': 'smoke' if self.smoke else 'production',
        }
        self.output.mkdir(parents=True, exist_ok=True)
        if self.runner_path.exists():
            if read(self.runner_path) != registration:
                raise ValueError('research source, Python, plan or configuration differs')
        else:
            replace_json(self.runner_path, registration)
        adapter = self.output / 'preregister.json'
        expected = {
            'runtime': self.config['runtime'],
            'seeds': self.config['seeds'],
            'outer_registration': digest(registration),
        }
        if adapter.exists() and read(adapter) != expected:
            raise ValueError('Manual-A adapter registration differs')
        if not adapter.exists():
            replace_json(adapter, expected)

    def journal(self) -> list[Event]:
        """保存済み評価のハッシュと実験の対応を確認する。"""
        if not self.history_path.exists():
            return []
        payload = read(self.history_path)
        if payload['registration'] != sha(self.runner_path) or payload['sha256'] != digest(
            payload['evaluations']
        ):
            raise ValueError('optimization journal is damaged or belongs to another run')
        return cast(list[Event], payload['evaluations'])

    def save(self, events: list[Event]) -> None:
        """完了ペアから組み立てた評価履歴を原子的に置き換える。"""
        replace_json(
            self.history_path,
            {
                'registration': sha(self.runner_path),
                'evaluations': events,
                'sha256': digest(events),
            },
        )

    def _tasks(self, request: Request, pool: str) -> tuple[str, dict[str, PairTask], list[str]]:
        """係数、比較相手、全条件、先後・seed・ランタイムをキャッシュキーに含める。"""
        populations = self.config['pools'][pool]['populations']
        mode = MODES[request.stage]
        if request.stage not in self.design.stages:
            raise ValueError('unexpected research stage')
        if request.stage == 'c4' and request.opponent != self.design.baseline:
            raise ValueError('C4 requires the fixed W0 opponent')
        opponent = BASELINE if request.stage == 'c4' else request.opponent
        if pool == 'smoke':
            populations = [populations[0 if mode == 'D3' else 1]]
        directory = self.output / 'o'
        directory.mkdir(exist_ok=True)
        entries = []
        for index, population in enumerate(populations, 1):
            path = directory / f'{pool}{mode.lower()}{index:02}.json'
            if not path.exists():
                replace_json(path, population)
            elif read(path) != population:
                raise ValueError(f'registered opening file differs: {path}')
            (entry,) = population['entries']
            entries.append(
                {
                    'case': entry['case_id'],
                    'orbit': entry['orbit_id'],
                    'path': path.relative_to(self.output).as_posix(),
                    'sha256': sha(path),
                }
            )
        identity = {
            'spec': self.design.spec,
            'candidate': list(request.candidate),
            'opponent': list(opponent),
            'mode': mode,
            'engine': self.config['engine'],
            'protocol_time': self.config['time'],
            'both_colors': ['A:black', 'A:white'],
            'openings': entries,
            'seeds': self.config['seeds'],
            'registration': sha(self.runner_path),
            'adapter': sha(self.output / 'preregister.json'),
        }
        key = digest(identity)
        tasks: dict[str, PairTask] = {}
        for index, entry in enumerate(entries, 1):
            pair = f'{index:02}-pair'
            tasks[pair] = {
                'assets': str(self.assets),
                'output': str(self.output),
                'mode': mode,
                'candidate': list(request.candidate),
                'opponent': list(opponent),
                'opening': entry,
                'key': pair,
                'registration': identity['adapter'],
            }
        return key, tasks, list(tasks)

    def boundary(self, label: str) -> None:
        """停止を受け付け、対局中でない箇所で環境を観測する。"""
        if self.stop_path.exists():
            raise SafeStop('user requested a stop at the pair boundary')
        if self.environment is not None:
            self.wait_seconds += self.environment.boundary(label)
        if self.stop_path.exists():
            raise SafeStop('user requested a stop during environmental recovery')

    @staticmethod
    def _pair(path: Path, task: PairTask) -> tuple[Path, Raw] | None:
        """完了マーカーの全ファイルを照合する。破損は安全停止にする。"""
        markers = list((path / task['key']).glob('*/complete.json'))
        if len(markers) > 1:
            raise ValueError(f'multiple completed attempts: {path}')
        if not markers:
            return None
        (marker,) = markers
        attempt = marker.parent
        if read(marker) != development_pairs._inventory(attempt):
            raise ValueError(f'completed pair evidence damaged: {attempt}')
        return attempt, verify_pair(attempt, task)

    def _batch(
        self,
        path: Path,
        tasks: dict[str, PairTask],
        key: str,
        workers: int,
        *,
        execute: bool,
    ) -> list[tuple[Path, Raw]]:
        """既存ランナーのスケジュールで、欠けているペアだけを実行する。"""
        observed = [self._pair(path, item) for item in tasks.values()]
        if all(result is not None for result in observed):
            schedule = read(path / 'schedule.json')
            if schedule != {
                'version': 1,
                'workers': workers,
                'pairs': list(tasks),
                'inputs': {'key': key},
            }:
                raise ValueError('saved pair schedule differs')
            return cast(list[tuple[Path, Raw]], observed)
        if not execute:
            raise ValueError(f'missing completed evidence: {path}')
        timing = self.output / 'batch-time'
        timing.mkdir(exist_ok=True)
        attempt_id = uuid4().hex
        wait_start = perf_counter()
        active_start: float | None = None
        complete = False
        try:
            self.boundary(f'{path.parent.name}-{path.name}-{attempt_id[:8]}')
            active_start = perf_counter()
            resumed = (path / 'schedule.json').is_file()
            development_pairs.run_pairs(
                path,
                tasks,
                {'key': key},
                collect_pair,
                verify_pair,
                workers=workers,
                resume=resumed,
            )
            complete = True
        finally:
            end = perf_counter()
            replace_json(
                timing / f'{attempt_id}.json',
                {
                    'evaluation_key': key,
                    'batch': path.name,
                    'retry': path.name.endswith('r'),
                    'workers': workers,
                    'retained_at_boundary': complete,
                    'wait_and_check_s': (active_start or end) - wait_start,
                    'active_s': end - active_start if active_start is not None else 0.0,
                },
            )
        rows = [self._pair(path, item) for item in tasks.values()]
        if not all(row is not None for row in rows):
            raise SafeStop(f'pair runner did not seal all receipts: {path}')
        return cast(list[tuple[Path, Raw]], rows)

    def evaluate(
        self,
        request: Request,
        pool: str,
        *,
        execute: bool = True,
    ) -> tuple[str, Result, bool, float, float]:
        """比較条件の完全一致時だけ過去の完了ペアを原証拠から再利用する。"""
        key, tasks, pairs = self._tasks(request, pool)
        location = self.output / 'cache' / key[:24]
        final = location / 'evaluation.json'
        previous = read(final) if final.exists() else None
        if previous is None and not execute:
            raise ValueError(f'no completed evaluation: {key}')
        # A cache receipt commits the raw pairs. Missing artifacts must not be regenerated.
        execute = execute and previous is None
        started = perf_counter()
        results: list[Raw] = []
        fallback = self.output / 'use-one-worker.json'
        worker_file = location / 'workers.json'
        batch_size = self.config['parallelism']['batch_size']
        mode = MODES[request.stage]
        groups = list(itertools.batched(pairs, batch_size if mode == 'D3' else 1))
        default_workers = 2 if mode == 'D3' and not fallback.exists() else 1
        if not worker_file.exists():
            if not execute:
                raise ValueError(f'missing worker choice: {key}')
            location.mkdir(parents=True, exist_ok=True)
            replace_json(worker_file, {'initial': default_workers})
        workers = int(read(worker_file)['initial'])
        if workers not in (1, 2) or (mode != 'D3' and workers != 1):
            raise ValueError('registered worker count differs')
        for index, group in enumerate(groups, 1):
            items = {name: tasks[name] for name in group}
            # The harness nests raw IDs under attempt/r. Keep Windows paths short.
            pair_root = self.output / 'p'
            if execute:
                pair_root.mkdir(exist_ok=True)
            folder = pair_root / f'{key[:12]}{index:02}'
            choice_file = location / f'{index:02}-workers.json'
            if not choice_file.exists():
                if not execute:
                    raise ValueError(f'missing saved worker choice: {key}')
                replace_json(
                    choice_file, {'workers': min(workers, 1) if fallback.exists() else workers}
                )
            count = int(read(choice_file)['workers'])
            if count not in (1, 2) or (mode != 'D3' and count != 1):
                raise ValueError('invalid per-batch concurrency')
            original = self._batch(folder, items, key, count, execute=execute)
            failed = {
                name: (attempt, row)
                for name, (attempt, row) in zip(items, original, strict=True)
                if not eligible(row)
            }
            candidates = dict(zip(items, original, strict=True))
            if failed:
                if not all(
                    startup_recovery(tasks[name], attempt, row)
                    for name, (attempt, row) in failed.items()
                ):
                    raise SafeStop(f'gameplay or protocol failure requires review: {folder}')
                if execute and not fallback.exists():
                    replace_json(fallback, {'reason': 'name_startup_timeout', 'cache_key': key})
                retried = self._batch(
                    pair_root / f'{key[:12]}{index:02}r',
                    {name: items[name] for name in failed},
                    key,
                    1,
                    execute=execute,
                )
                for name, (attempt, row) in zip(failed, retried, strict=True):
                    if not eligible(row):
                        raise SafeStop(f'startup retry exhausted: {attempt}')
                    prior, diagnostic = failed[name]
                    if not startup_recovery(tasks[name], prior, diagnostic, attempt):
                        raise ValueError(f'inconsistent startup recovery: {name}')
                    candidates[name] = attempt, row
            results.extend(row for _, row in candidates.values())
        result = combine(
            self.assets,
            results,
            self.config['seeds']['bootstrap'],
            self.config['scale']['bootstrap_replicates'],
        )
        elapsed = perf_counter() - started
        if previous is not None:
            if previous['key'] != key or previous['result'] != result:
                raise ValueError(f'cache evidence or result differs: {key}')
            return key, result, True, elapsed, max(0.0, previous['seconds'] - elapsed)
        replace_json(final, {'key': key, 'result': result, 'seconds': elapsed})
        return key, result, False, elapsed, 0.0

    def _progress(self, events: list[Event]) -> Progress:
        """登録した係数設計で履歴を先頭から再現する。"""
        return reconstruct(events, design=self.design)

    def validate_events(self, events: list[Event]) -> None:
        """中断前の係数選定を再導出し、受領証を全件照合する。"""
        checked: dict[str, Result] = {}
        for index, event in enumerate(events):
            state = self._progress(events[:index])
            request = state.next
            if request is None or request.data() != event['request']:
                raise ValueError('event is inconsistent with coordinate search')
            if event['key'] in checked:
                expected_key, _, _ = self._tasks(request, request.stage)
                if (
                    not event['cache_hit']
                    or expected_key != event['key']
                    or checked[expected_key] != event['result']
                ):
                    raise ValueError('duplicate result does not match its cache evidence')
                continue
            if event['cache_hit']:
                raise ValueError('first occurrence cannot be a cache hit')
            key, result, _, _, _ = self.evaluate(request, request.stage, execute=False)
            if key != event['key'] or result != event['result']:
                raise ValueError('checkpoint result differs from original pair evidence')
            checked[key] = result

    def status(
        self, events: list[Event], state: Progress, *, reason: str = '', run_s: float = 0.0
    ) -> Raw:
        """対局を追加せずに確認できる派生状態を作る。"""
        phases = self.design.stages
        played = dict.fromkeys(phases, 0)
        resolved = dict.fromkeys(phases, 0)
        seconds = dict.fromkeys(phases, 0.0)
        for event in events:
            stage = event['request']['stage']
            seconds[stage] += event['seconds']
            resolved[stage] += event['result']['games']
            if not event['cache_hit']:
                played[stage] += event['result']['games']
        scale = self.config['scale']
        baseline = {
            phases[0]: scale['d3_per_hour'],
            phases[1]: scale['d3_per_hour'],
            phases[2]: scale['d3_per_hour'] / scale['d5_multiple'],
            phases[3]: scale['mt_per_hour'],
        }
        rates = {
            phase: played[phase] * 3600 / seconds[phase]
            if played[phase] and seconds[phase]
            else baseline[phase]
            for phase in phases
        }
        future = sum(
            max(0, self.design.limits[stage] - resolved[stage]) / rates[stage] * 3600
            for stage in phases
            if state.phase in phases and phases.index(stage) >= phases.index(state.phase)
        )
        batches = [read(path) for path in (self.output / 'batch-time').glob('*.json')]
        return {
            'experiment': self.config['experiment'],
            'source_registration': self.config_sha,
            'recorded_pair_runner_s': sum(item['active_s'] for item in batches),
            'recorded_boundary_wait_and_check_s': sum(item['wait_and_check_s'] for item in batches),
            'recorded_startup_retry_s': sum(item['active_s'] for item in batches if item['retry']),
            'interrupted_batches_with_timing': sum(
                not item['retained_at_boundary'] for item in batches
            ),
            'stage': state.phase,
            'weights': list(state.weights),
            'steps': list(state.steps),
            'next': state.next.data() if state.next else None,
            'rounds': [list(w) for w in state.rounds],
            'decisions': state.route,
            'stage_rankings': state.rankings,
            'evaluations': len(events),
            f'{phases[0]}_evaluation_budget_remaining': self.design.max_evaluations
            - sum(event['request']['stage'] == phases[0] for event in events),
            'completed_games': played,
            'evaluated_games_including_cache': resolved,
            'maximum_scheduled_games': sum(self.design.limits.values()),
            'elapsed_session_s': run_s,
            'recorded_evaluation_s': sum(seconds.values()),
            'environment_wait_and_check_session_s': self.wait_seconds,
            'cache_hits': sum(event['cache_hit'] for event in events),
            'avoided_games': sum(
                event['result']['games'] for event in events if event['cache_hit']
            ),
            'estimated_saved_s': sum(event['saved_seconds'] for event in events),
            'observed_or_planned_games_per_hour': rates,
            'remaining_upper_schedule_s_estimate': future,
            'remaining_estimate_note': '段階通過・待機・キャッシュ次第で変動する概算',
            'speed_scope': '実運用上の時間。CPU安定区間での絶対速度の認定とは区別する。',
            'stop': reason or state.stop if state.phase == 'complete' else reason,
        }

    def run(self, *, resume: bool) -> None:
        """登録した本番段階を一つのコマンドで実行する。"""
        self.output.mkdir(parents=True, exist_ok=True)
        with development_pairs._lease(self.output / 'campaign.lock'):
            if self.runner_path.exists() != resume:
                raise ValueError('use run --resume for an existing run, or run for a new run')
            self.prepare()
            events = self.journal()
            self.validate_events(events)
            if self.stop_path.exists():
                self.stop_path.rename(self.output / f'previous-stop-{uuid4().hex[:8]}.json')
            started = perf_counter()
            wall_started = time()
            env = Environment(self.assets, self.output, self.study_name)
            self.environment = env
            state = self._progress(events)
            try:
                if state.next is not None:
                    with env.hold():
                        while state.next is not None:
                            request = state.next
                            here = self.status(events, state, run_s=perf_counter() - started)
                            request_key, _, _ = self._tasks(request, request.stage)
                            here.update(
                                {'active_key': request_key, 'session_start_epoch': wall_started}
                            )
                            replace_json(self.status_path, here)
                            print(
                                json.dumps(
                                    {
                                        k: here[k]
                                        for k in ('stage', 'evaluations', 'completed_games', 'next')
                                    },
                                    ensure_ascii=False,
                                ),
                                flush=True,
                            )
                            key, result, reuse, elapsed, saved = self.evaluate(
                                request, request.stage
                            )
                            counted = any(event['key'] == key for event in events)
                            if reuse and not counted:
                                # The pairs finished before an interruption, but the optimizer has not applied the result.
                                elapsed = float(
                                    read(self.output / 'cache' / key[:24] / 'evaluation.json')[
                                        'seconds'
                                    ]
                                )
                            events.append(
                                {
                                    'request': request.data(),
                                    'key': key,
                                    'result': result,
                                    'cache_hit': counted,
                                    'seconds': elapsed,
                                    'saved_seconds': saved if counted else 0.0,
                                }
                            )
                            state = self._progress(events)
                            self.save(events)
                            if self.stop_path.exists() and state.next is not None:
                                raise SafeStop(
                                    'user requested a stop after the completed comparison'
                                )
                        self.boundary('campaign-complete')
            except (OSError, RuntimeError, ValueError, AssertionError, KeyboardInterrupt) as error:
                replace_json(
                    self.status_path,
                    self.status(events, state, reason=str(error), run_s=perf_counter() - started),
                )
                raise
            self.verify_assets(protection=True)
            from tools.manual_b_report import write_report

            completed = self.status(events, state, run_s=perf_counter() - started)
            write_report(self.output, completed, events, state, design=self.design)
            replace_json(self.status_path, completed)

    def smoke_check(self) -> None:
        """別の2序盤でD3とD5を1ペアずつ実行・再照合する。"""
        self.output.mkdir(parents=True, exist_ok=True)
        with development_pairs._lease(self.output / 'campaign.lock'):
            self.prepare()
            self.environment = Environment(self.assets, self.output, self.study_name)
            baseline = self.design.baseline
            candidate = (*baseline[:1], 24, *baseline[2:])
            stats = {}
            with self.environment.hold():
                for stage in (self.design.stages[0], self.design.stages[2]):
                    request = Request(stage, candidate, baseline)
                    key, result, _, elapsed, _ = self.evaluate(request, 'smoke')
                    restored = self.evaluate(request, 'smoke', execute=False)
                    if (
                        key != restored[0]
                        or result != restored[1]
                        or not restored[2]
                        or result['games'] != 2
                    ):
                        raise ValueError('smoke replay differs')
                    stats[stage] = {
                        'candidate': list(candidate),
                        'pinned_evidence': key,
                        'result': result,
                        'evaluation_s': elapsed,
                    }
                self.boundary('smoke-complete')
            self.verify_assets(protection=True)
            replace_json(
                self.output / 'smoke.json',
                {'passed': True, 'plan': self.config_sha, 'stats': stats},
            )


def main() -> int:
    """CLIのエントリポイント。planとstatusではAIを起動しない。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--assets', type=Path)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('plan', 'status', 'pause', 'analyze'):
        sub.add_parser(command)
    smoke = sub.add_parser('smoke')
    smoke.add_argument('--trial', default='')
    start = sub.add_parser('run')
    start.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    try:
        study = Study(
            args.config,
            args.assets or common_assets(),
            smoke=args.command == 'smoke',
            trial=getattr(args, 'trial', ''),
        )
        if args.command == 'plan':
            if study.design is STAGED_DESIGN:
                study.verify_assets(protection=True)
                if study.config.get('source_files') != _current_sources():
                    raise ValueError('current source differs from the published plan')
            result = {
                k: v
                for k, v in study.config.items()
                if k not in ('pools', 'protected', 'runtime', 'helpers', 'source_files')
            }
            result['opening_counts'] = {
                k: len(v['populations']) for k, v in study.config['pools'].items()
            }
            result['file_sha256'] = study.config_sha
            result['output'] = str(study.output)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == 'run':
            study.run(resume=args.resume)
        elif args.command == 'status':
            payload = (
                read(study.status_path)
                if study.status_path.exists()
                else study.status([], study._progress([]))
            )
            env = sorted(
                (study.output / 'environment').glob('*-????.json'),
                key=lambda path: path.stat().st_mtime_ns,
            )
            payload['latest_environment'] = read(env[-1]) if env else None
            payload['stop_requested'] = study.stop_path.exists()
            if active := payload.get('active_key'):
                payload['candidate_pair_markers'] = len(
                    list((study.output / 'p').glob(f'{active[:12]}*/*/*/complete.json'))
                )
                payload['time_since_session_start_s'] = max(
                    0.0, time() - payload['session_start_epoch']
                )
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif args.command == 'pause':
            if not study.runner_path.exists():
                raise ValueError('no production campaign registered')
            replace_json(study.stop_path, {'request': 'stop after pair boundary'})
            print('次の対局ペア群の境界で停止します。')
        elif args.command == 'analyze':
            with development_pairs._lease(study.output / 'campaign.lock'):
                study.prepare()
                journal = study.journal()
                study.validate_events(journal)
                state = study._progress(journal)
                if state.phase != 'complete':
                    raise ValueError('campaign has not completed')
                from tools.manual_b_report import write_report

                saved = read(study.status_path) if study.status_path.is_file() else {}
                if saved and (
                    saved['source_registration'] != study.config_sha
                    or saved['evaluations'] != len(journal)
                ):
                    raise ValueError('saved status differs from the evaluation journal')
                # 対局と決定は履歴から復元し、終了時のセッション計時だけを引き継ぐ。
                study.wait_seconds = saved.get('environment_wait_and_check_session_s', 0.0)
                elapsed = saved.get('elapsed_session_s', 0.0)
                write_report(
                    study.output,
                    study.status(journal, state, run_s=elapsed),
                    journal,
                    state,
                    design=study.design,
                )
        else:
            study.smoke_check()
        return 0
    except (OSError, RuntimeError, ValueError, AssertionError) as error:
        print(f'Manual研究停止 {error}', file=sys.stderr)
        return 75 if isinstance(error, SafeStop) else 1


if __name__ == '__main__':
    raise SystemExit(main())
