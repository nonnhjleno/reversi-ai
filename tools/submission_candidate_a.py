"""Submission Candidate-Aの固定対局を登録・取得・再解析する。"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from time import perf_counter
from typing import TYPE_CHECKING, cast
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from harness import contracts, evaluate, openings
from tools import (
    development_pairs,
    experiment_environment as environment,
    submission_candidate_a_report as reports,
)
from tools.manual_b_backend import Raw, legacy, read, sha
from tools.phase7_longrun_os import replace_json

if TYPE_CHECKING:
    from collections.abc import Iterator
    from harness.contracts import _SourceReport
    from harness.openings import _Population

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'benchmark_sets/submission_candidate_a/20261212-01.json'
MATCHUPS = {'S1': ('MT', 'F'), 'S2': ('R6', 'F'), 'S3': ('MT', 'R6')}
WORKERS = 1
POWER = environment.PowerPolicy(battery_stop_percent=20)
LIMITS = {'startup': 5, 'routine': 1, 'genmove': 10, 'target': 7, 'internal': 6.5}
PAIRS = {'smoke': 1, 'production': 12}


def _git(*args: str) -> str:
    """取得用コードのGit識別子を確認する。"""
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def _schedule(
    mode: str, populations: list[Raw], matchups: tuple[str, ...] = tuple(MATCHUPS)
) -> dict[str, Raw]:
    """登録された比較を序盤ごとに循環させ、各タスクへ先後交換の2局を割り当てる。"""
    if len(populations) != PAIRS[mode]:
        raise ValueError(f'invalid opening count: {mode}')
    if (
        not matchups
        or len(set(matchups)) != len(matchups)
        or any(match not in MATCHUPS for match in matchups)
    ):
        raise ValueError('invalid comparison selection')
    jobs: dict[str, Raw] = {}
    for index, population in enumerate(populations):
        validated = openings.validate_population(cast('_Population', population))
        if validated['purpose'] != 'development' or validated['placements'] != 12:
            raise ValueError('only registered 12-placement development openings are allowed')
        (entry,) = validated['entries']
        order = list(matchups)
        shift = index % len(order)
        for match in order[shift:] + order[:shift]:
            left, right = MATCHUPS[match]
            key = f'{len(jobs) + 1:02}-{match.lower()}'
            jobs[key] = {
                'key': key,
                'comparison': match,
                'a': left,
                'b': right,
                'opening_index': index,
                'case_id': entry['case_id'],
                'orbit_id': entry['orbit_id'],
            }
    return jobs


def _standby_during(
    before: list[environment._StandbyEvent] | None,
    after: list[environment._StandbyEvent] | None,
    started: datetime,
    ended: datetime,
) -> list[environment._StandbyEvent]:
    """対局区間内に新しく記録されたWindowsのスタンバイ遷移を返す。"""
    if before is None or after is None:
        return []
    prior_records = {item['record'] for item in before}
    observed = []
    for event in after:
        if event['id'] not in (506, 507) or event['record'] in prior_records:
            continue
        if event['utc'] is None:
            continue
        occurred = datetime.fromisoformat(event['utc'].replace('Z', '+00:00'))
        if started <= occurred <= ended:
            observed.append(event)
    return observed


def _standby_timeout_evidence(report: Raw, events: list[environment._StandbyEvent]) -> list[Raw]:
    """観測したスタンバイとgenmove期限超過が同じペアにある場合だけ再取得理由を返す。"""
    if not events:
        return []
    return [
        {'leg': game['leg'], 'error': game['error']}
        for game in report['games']
        if isinstance(game.get('error'), dict)
        and game['error'].get('kind') == 'timeout'
        and str(game['error'].get('command', '')).startswith('genmove ')
    ]


def _sources() -> dict[str, str]:
    """共有ハーネスとランナーの実バイトを保存し、再開時に照合する。"""
    filenames = (
        '__init__',
        'development_pairs',
        'experiment_environment',
        'manual_b_backend',
        'phase11_compare',
        'phase7_longrun_os',
        'phase9b_compare',
        'submission_candidate_a',
        'submission_candidate_a2_setup',
        'submission_candidate_a_report',
    )
    files = [*ROOT.glob('harness/*.py'), *(ROOT / f'tools/{name}.py' for name in filenames)]
    return {p.relative_to(ROOT).as_posix(): sha(p) for p in sorted(files)}


def _existing_attempts(pair: Path) -> list[Path]:
    """未作成のペアを空の試行一覧として扱い、既存attemptだけを返す、E"""
    return [path for path in pair.iterdir() if path.is_dir()] if pair.exists() else []


def _confirmed_environment_retry_reason(row: Raw) -> str | None:
    """正常なAI結果を保ち、観測できた環境異常だけを再試行対象にする。"""

    def _known_event_id(sample: object) -> int | None:
        if not isinstance(sample, dict):
            return None
        events = sample.get('events')
        if not isinstance(events, list):
            return None
        records: list[int] = []
        for event in events:
            if isinstance(event, dict):
                record = event.get('record')
                if type(record) is int:
                    records.append(record)
        return max(records, default=0)

    def _known_power_stratum(value: object) -> str | None:
        if not isinstance(value, dict):
            return None
        source = value.get('source')
        saver = value.get('power_saver')
        if source not in {'ac', 'battery', 'no_battery'} or not isinstance(saver, bool):
            return None
        return f'{source}:saver_{"on" if saver else "off"}'

    facts = row.get('environment')
    if not isinstance(facts, dict) or row.get('faults') or row.get('over7'):
        return None
    blockers = set(facts.get('blockers', []))
    if 'cpu_unstable' in blockers:
        ratio = facts.get('cpu_ratio')
        if isinstance(ratio, (int, float)) and ratio > environment.CPU_RATIO:
            return 'cpu_ratio_exceeded_registered_limit'
    if 'standby_event' in blockers:
        before_id = _known_event_id(facts.get('before'))
        after_id = _known_event_id(facts.get('after'))
        if before_id is not None and after_id is not None and before_id != after_id:
            return 'standby_event_during_pair'
    if 'mixed_or_unknown_power' in blockers:
        points = facts.get('observations')
        observations = points if isinstance(points, list) else []
        samples = [facts.get('before'), *observations, facts.get('after')]
        powers = [sample.get('power') if isinstance(sample, dict) else None for sample in samples]
        strata = [_known_power_stratum(power) for power in powers]
        if len(strata) == len(powers) and None not in strata and len(set(strata)) > 1:
            return 'power_state_changed_during_pair'
    return None


def _write_pair_resolution(
    pair: Path,
    *,
    pair_key: str,
    status: str,
    retry_limit: int,
    retry_count: int,
    attempts: list[Raw],
    selected_attempt: str | None,
    reason: str | None,
) -> None:
    """attempt原証拠の外側に、再開可能なペア判定を原子的に保存する。"""
    for item in attempts:
        attempt = pair / str(item['attempt'])
        marker = attempt / 'complete.json'
        item['complete_marker_sha256'] = sha(marker)
    replace_json(
        pair / 'pair_resolution.json',
        {
            'format_version': 1,
            'pair': pair_key,
            'status': status,
            'retry_limit': retry_limit,
            'retry_count': retry_count,
            'attempts': attempts,
            'selected_attempt': selected_attempt,
            'reason': reason,
        },
    )


class Study:
    """実験条件・凍結資産・保存先をシリーズ全体で固定する。"""

    def __init__(self, path: Path, assets: Path, mode: str) -> None:
        """事前登録と既存資産を読み、Smokeと本番の保存先を確定する。"""
        self.config_path = path.resolve()
        self.config = read(path)
        self.config_sha = sha(path)
        if (
            self.config['format_version'] != 1
            or re.fullmatch(r'20[0-9]{6}-[0-9]{2}', self.config['experiment']) is None
        ):
            raise ValueError('unknown registration')
        if self.config['limits_s'] != LIMITS or self.config['workers'] != WORKERS:
            raise ValueError('registered time limits or concurrency differ')
        self.matchups = tuple(self.config.get('matchups', MATCHUPS))
        if (
            not self.matchups
            or len(set(self.matchups)) != len(self.matchups)
            or any(match not in MATCHUPS for match in self.matchups)
        ):
            raise ValueError('invalid registered comparisons')
        self.max_environment_retries = self.config.get('max_environment_retries_per_pair', 0)
        if (
            type(self.max_environment_retries) is not int
            or not 0 <= self.max_environment_retries <= 1
        ):
            raise ValueError('environment retry limit must be 0 or 1')
        self.assets = assets.resolve()
        self.mode = mode
        self.output = (
            self.assets
            / 'submission-a'
            / self.config['experiment']
            / ('s' if mode == 'smoke' else 'p')
        )
        self.pairs = self.output / 'g'
        self.registration = self.output / 'registration.json'
        self.stop = self.output / 'stop-request.json'
        self.frozen = self.output / 'f'
        self.runtime = self.assets / self.config['depth']['runtime_path']
        self.model = self.assets / self.config['depth']['model_path']
        self.archive = self.assets / self.config['frozen']['zip_path']
        self.populations: list[Raw] = self.config['pools'][mode]
        self.jobs = _schedule(mode, self.populations, self.matchups)
        smoke_cases = {
            entry['orbit_id']
            for entry in _schedule('smoke', self.config['pools']['smoke'], self.matchups).values()
        }
        prod_cases = {
            entry['orbit_id']
            for entry in _schedule(
                'production', self.config['pools']['production'], self.matchups
            ).values()
        }
        if len(prod_cases) != 12 or smoke_cases & prod_cases:
            raise ValueError('duplicate production or smoke D4 opening')

    def _zip_members(self) -> dict[str, bytes]:
        """照合済み提出ZIPの直下ファイルだけを、保存されたmanifestで検証する。"""
        expected: dict[str, str] = self.config['frozen']['members']
        if sha(self.archive) != self.config['frozen']['sha256']:
            raise ValueError('frozen submission ZIP hash mismatch')
        with ZipFile(self.archive) as archive:
            names = archive.namelist()
            if len(names) != len(expected) or set(names) != set(expected):
                raise ValueError('frozen submission ZIP members differ')
            contents = {}
            for name in names:
                if Path(name).name != name or not re.fullmatch(r'[a-z_]+\.(py|json)', name):
                    raise ValueError(f'invalid frozen ZIP member name: {name}')
                data = archive.read(name)
                if hashlib.sha256(data).hexdigest() != expected[name]:
                    raise ValueError(f'frozen ZIP member hash mismatch: {name}')
                contents[name] = data
        return contents

    def inputs(self) -> Raw:
        """計画確認・再開時に用いる実ファイルと動作条件を照合する。"""
        if (
            sys.platform != 'win32'
            or sys.version_info[:3] != (3, 13, 5)
            or sys.prefix != sys.base_prefix
        ):
            raise ValueError('direct Windows CPython 3.13.5 is required')
        self._zip_members()
        checked: dict[str, str] = self.config['local_assets']
        for name, digest in checked.items():
            if sha(self.assets / name) != digest:
                raise ValueError(f'dependency hash mismatch: {name}')
        if read(self.output.parent / 'opening-pools.json') != self.config['pools']:
            raise ValueError('config openings differ from the audited selection')
        for name, digest in self.config['depth']['runtime_files'].items():
            if sha(self.runtime / name) != digest:
                raise ValueError(f'Depth frozen file hash mismatch: {name}')
        if (
            any('R6' in (job['a'], job['b']) for job in self.jobs.values())
            and sha(self.model) != self.config['depth']['model_sha256']
        ):
            raise ValueError('Ridge model hash mismatch')
        return {
            'experiment': self.config['experiment'],
            'mode': self.mode,
            'configuration_sha256': self.config_sha,
            'source_files': _sources(),
            'python': sys.version,
            'executable': str(Path(sys.executable).resolve()),
            'computer': platform.node(),
            'platform': platform.platform(),
            'workers': WORKERS,
            'timeouts_s': LIMITS,
            'battery_stop_percent': POWER.battery_stop_percent,
            'matchups': list(self.matchups),
            'max_environment_retries_per_pair': self.max_environment_retries,
            'jobs': list(self.jobs.values()),
        }

    def _prepare(self) -> None:
        """識別子と展開済み資産を保存し、中断後は同じ内容を確認する。"""
        inputs = self.inputs()
        if self.registration.exists():
            if read(self.registration)['inputs'] != inputs:
                raise ValueError('registered acquisition inputs differ')
        else:
            if _git(
                'status',
                '--porcelain',
                '--',
                *inputs['source_files'],
                self.config_path.relative_to(ROOT).as_posix(),
            ):
                raise ValueError('acquisition sources and plan must be committed before launch')
            replace_json(
                self.registration, {'inputs': inputs, 'source_commit': _git('rev-parse', 'HEAD')}
            )
        contents = self._zip_members()
        self.frozen.mkdir(exist_ok=True)
        if set(p.name for p in self.frozen.iterdir()) - contents.keys():
            raise ValueError('unexpected files in isolated F runtime')
        for name, data in contents.items():
            target = self.frozen / name
            if not target.exists():
                with target.open('xb') as stream:
                    stream.write(data)
            if target.read_bytes() != data:
                raise ValueError(f'isolated F bytes differ: {target}')
        self.pairs.mkdir(exist_ok=True)

    def _sealed(self, job: Raw, *, verify: bool) -> Raw | None:
        """完了マーカーがあるペアだけを読み、分析時は原証拠を再検証する。"""
        pair = self.pairs / job['key']
        markers = sorted(pair.glob('*/complete.json'))
        if not markers:
            return None
        resolution_path = pair / 'pair_resolution.json'
        if resolution_path.is_file():
            resolution = read(resolution_path)
            if (
                resolution.get('format_version') != 1
                or resolution.get('pair') != job['key']
                or resolution.get('retry_limit') != self.max_environment_retries
            ):
                raise ValueError(f'invalid pair resolution: {resolution_path}')
            history = resolution.get('attempts')
            if not isinstance(history, list):
                raise ValueError(f'invalid pair attempt history: {resolution_path}')
            for item in history:
                if not isinstance(item, dict) or not isinstance(item.get('attempt'), str):
                    raise ValueError(f'invalid pair attempt entry: {resolution_path}')
                marker = pair / item['attempt'] / 'complete.json'
                if (
                    not marker.is_file()
                    or sha(marker) != item.get('complete_marker_sha256')
                    or read(marker) != development_pairs._inventory(marker.parent)
                ):
                    raise ValueError(f'changed resolved attempt: {marker.parent}')
            selected = resolution.get('selected_attempt')
            selected_entry = next(
                (item for item in history if item.get('attempt') == selected), None
            )
            if resolution.get('status') == 'eligible_final':
                if selected_entry is None or selected_entry.get('status') != 'eligible':
                    raise ValueError(f'invalid selected attempt: {resolution_path}')
            elif selected is not None:
                raise ValueError(f'ineligible pair has a selected attempt: {resolution_path}')
            if selected is None:
                return None
            if selected not in {item['attempt'] for item in history}:
                raise ValueError(f'selected attempt is absent from history: {pair}')
            markers = [marker for marker in markers if marker.parent.name == selected]
            if len(markers) != 1:
                raise ValueError(f'resolved attempt is missing or ambiguous: {pair}')
        elif len(markers) != 1:
            raise ValueError(f'ambiguous complete pair: {pair}')
        (marker,) = markers
        attempt = marker.parent
        if not verify:
            return {'attempt': attempt.name}
        if read(marker) != development_pairs._inventory(attempt):
            raise ValueError(f'changed complete pair: {attempt}')
        row = self._read_pair(attempt, job)
        if row.get('environment', {}).get('blockers'):
            raise ValueError(f'environment-ineligible attempt was selected: {attempt}')
        return row

    def _entry(self, attempt: Path, arm: str, role: str) -> tuple[Path, list[Path]]:
        """Fは直接起動し、研究構成はDepthの既存起動設定をそのまま使う。"""
        if arm == 'F':
            return self.frozen / 'reversi.py', sorted(self.frozen.iterdir())
        depth = legacy(self.assets).depth
        entry = attempt / f'{role}.py'
        depth.write_entry(entry, arm, role=role, runtime=self.runtime)
        runtime = [self.runtime / name for name in self.config['depth']['runtime_files']]
        return entry, [*runtime, *([self.model] if arm == 'R6' else [])]

    def _collect(self, attempt: Path, job: Raw) -> Raw:
        """独立AI・審判による2局と原ログを保存する。"""
        left, assets_left = self._entry(attempt, job['a'], 'A')
        right, assets_right = self._entry(attempt, job['b'], 'B')
        population = self.populations[job['opening_index']]
        opening_path = attempt / 'o.json'
        replace_json(opening_path, population)
        replace_json(
            attempt / 'input.json',
            {
                'job': job,
                'registration_sha256': sha(self.registration),
                'opening_sha256': sha(opening_path),
                'executables': {
                    r: {'argv_entry': str(p), 'sha256': sha(p)}
                    for r, p in (('A', left), ('B', right))
                },
                'argv': sys.orig_argv,
            },
        )
        depth = legacy(self.assets).depth
        process_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith('REVERSI_') and k != 'PYTHONPATH'
        }
        process_env.update(PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
        started = perf_counter()
        standby_before = standby_error_before = None
        if self.max_environment_retries:
            standby_before, standby_error_before = environment._sleep_events()
        started_utc = datetime.now(UTC)
        with (
            patch.dict(os.environ, process_env, clear=True),
            patch.object(depth, '_peak_bytes', legacy(self.assets).native_peak_bytes),
            depth.observe_rss() as rss,
        ):
            report = evaluate.evaluate(
                left,
                right,
                games=2,
                seed=self.config['seeds']['match'],
                selection_seed=self.config['seeds']['harness_selection'],
                startup_timeout=LIMITS['startup'],
                command_timeout=LIMITS['routine'],
                genmove_timeout=LIMITS['genmove'],
                openings_file=opening_path,
                assets_a=assets_left,
                assets_b=assets_right,
                evaluation_profile='descriptive',
                budget_policy='descriptive',
                evidence_dir=attempt / 'r',
            )
        ended_utc = datetime.now(UTC)
        standby_after = standby_error_after = None
        if self.max_environment_retries:
            standby_after, standby_error_after = environment._sleep_events()
        replace_json(attempt / 'report.json', report)
        replace_json(attempt / 'rss.json', rss)
        replace_json(attempt / 'elapsed.json', {'wall_s': perf_counter() - started})
        if self.max_environment_retries:
            standby_events = _standby_during(standby_before, standby_after, started_utc, ended_utc)
            timed_out_moves = _standby_timeout_evidence(cast(Raw, report), standby_events)
            if timed_out_moves and standby_events:
                replace_json(
                    attempt / 'environment_retry_evidence.json',
                    {
                        'format_version': 1,
                        'reason': 'genmove_timeout_during_recorded_standby_transition',
                        'started_utc': started_utc.isoformat(),
                        'ended_utc': ended_utc.isoformat(),
                        'standby_before': standby_before,
                        'standby_after': standby_after,
                        'standby_read_errors': [
                            error
                            for error in (standby_error_before, standby_error_after)
                            if error is not None
                        ],
                        'standby_events_during_pair': standby_events,
                        'genmove_timeouts': timed_out_moves,
                    },
                )
                raise environment.EnvironmentStop('confirmed_standby_with_genmove_timeout')
        checked = self._read_pair(attempt, job, new=True)
        print(f'{job["key"]} {job["a"]}–{job["b"]} {checked["wall_s"]:.1f}s', flush=True)
        return checked

    def _read_pair(self, attempt: Path, job: Raw, *, new: bool = False) -> Raw:
        """登録、起動ファイル、序盤、レフェリー、計測ログを原本から照合する。"""
        record = read(attempt / 'input.json')
        if record['job'] != job or record['registration_sha256'] != sha(self.registration):
            raise ValueError(f'pair belongs to another registration: {attempt}')
        path = attempt / 'o.json'
        if (
            sha(path) != record['opening_sha256']
            or read(path) != self.populations[job['opening_index']]
        ):
            raise ValueError(f'saved opening differs: {attempt}')
        (opening,) = openings.load_population(path)['entries']
        report = cast('_SourceReport', read(attempt / 'report.json'))
        conditions = report['conditions']
        if (
            conditions['evaluation_profile'] != 'descriptive'
            or conditions['budget_policy'] != 'descriptive'
            or conditions['seed'] != self.config['seeds']['match']
            or conditions['planned_games'] != 2
            or (
                conditions['startup_timeout'],
                conditions['command_timeout'],
                conditions['genmove_timeout'],
            )
            != (LIMITS['startup'], LIMITS['routine'], LIMITS['genmove'])
        ):
            raise ValueError(f'pair conditions differ from registration: {attempt}')
        if report['population']['selected_case_ids'] != [opening['case_id']]:
            raise ValueError(f'selected opening differs: {attempt}')
        for role, slot in (('A', 'a'), ('B', 'b')):
            script = self.frozen / 'reversi.py' if job[slot] == 'F' else attempt / f'{role}.py'
            digest = sha(script)
            if (
                record['executables'][role]['sha256'] != digest
                or report['targets'][role]['sha256'] != digest
            ):
                raise ValueError(f'pair executable differs: {attempt}')
        inspection = contracts.inspect_evaluation(report)
        wall = float(read(attempt / 'elapsed.json')['wall_s'])
        result = reports.pair_result(
            attempt, job, opening, report, inspection, wall, legacy(self.assets).depth
        )
        if not new:
            result['environment'] = read(attempt / 'environment.json')
        return result

    def _start(self, resume: bool) -> None:
        """明示されたモードの対局だけを進め、停止要求はペア境界で反映する。"""
        if resume != self.registration.exists():
            raise ValueError('use run for a new campaign or resume for a registered campaign')
        self.output.mkdir(parents=True, exist_ok=True)
        guard = environment.Environment(self.output, POWER, stage=self.mode)
        with development_pairs._lease(self.output / 'campaign.lock'):
            if resume != self.registration.exists():
                raise ValueError('campaign state changed before acquiring lock')
            self._prepare()
            if resume and self.stop.exists():
                replace_json(self.output / f'ack-{uuid4().hex[:10]}.json', read(self.stop))
                self.stop.unlink()
            with guard.hold():
                for job in self.jobs.values():
                    if self.stop.exists():
                        raise environment.EnvironmentStop('operator_pause_at_pair_boundary')
                    pair = self.pairs / job['key']
                    resolution_path = pair / 'pair_resolution.json'
                    resolution = read(resolution_path) if resolution_path.is_file() else {}
                    if resolution.get('status') in {
                        'eligible_final',
                        'diagnostic_final',
                        'retry_limit_reached',
                    }:
                        continue
                    sealed = self._sealed(job, verify=True)
                    if sealed is not None and not resolution:
                        reason = _confirmed_environment_retry_reason(sealed)
                        if not sealed.get('environment', {}).get('blockers'):
                            _write_pair_resolution(
                                pair,
                                pair_key=job['key'],
                                status='eligible_final',
                                retry_limit=self.max_environment_retries,
                                retry_count=0,
                                attempts=[
                                    {
                                        'attempt': sealed['attempt'],
                                        'status': 'eligible',
                                        'blockers': [],
                                    }
                                ],
                                selected_attempt=sealed['attempt'],
                                reason=None,
                            )
                            continue
                        if reason is None or self.max_environment_retries == 0:
                            _write_pair_resolution(
                                pair,
                                pair_key=job['key'],
                                status='diagnostic_final',
                                retry_limit=self.max_environment_retries,
                                retry_count=0,
                                attempts=[
                                    {
                                        'attempt': sealed['attempt'],
                                        'status': 'environment_ineligible',
                                        'blockers': sealed['environment']['blockers'],
                                    }
                                ],
                                selected_attempt=None,
                                reason=reason,
                            )
                            continue
                        resolution = {
                            'attempts': [
                                {
                                    'attempt': sealed['attempt'],
                                    'status': 'environment_ineligible_retrying',
                                    'blockers': sealed['environment']['blockers'],
                                    'reason': reason,
                                }
                            ],
                            'retry_count': 1,
                            'status': 'retry_pending',
                        }
                        _write_pair_resolution(
                            pair,
                            pair_key=job['key'],
                            status='retry_pending',
                            retry_limit=self.max_environment_retries,
                            retry_count=1,
                            attempts=resolution['attempts'],
                            selected_attempt=None,
                            reason=reason,
                        )
                    attempts = _existing_attempts(pair)
                    retryable_attempts = []
                    for attempt in attempts:
                        if not (attempt / 'error.json').is_file():
                            continue
                        environment_path = attempt / 'environment.json'
                        has_stop = environment_path.is_file() and bool(
                            read(environment_path).get('stop_reason')
                        )
                        has_standby_retry = (attempt / 'environment_retry_evidence.json').is_file()
                        if has_stop or has_standby_retry:
                            retryable_attempts.append(attempt)
                    attempts_used = len(retryable_attempts) + len(resolution.get('attempts', []))
                    if attempts_used > self.max_environment_retries + 1:
                        raise ValueError(f'environment retry limit exceeded: {pair}')
                    for prior in pair.glob('*/error.json'):
                        evidence = prior.parent / 'environment.json'
                        confirmed_retry = (
                            prior.parent / 'environment_retry_evidence.json'
                        ).is_file()
                        if not confirmed_retry and (
                            not evidence.exists() or not read(evidence).get('stop_reason')
                        ):
                            raise ValueError(f'unsealed failure requires review: {prior.parent}')
                    remaining_attempts = self.max_environment_retries + 1 - attempts_used
                    for retry_index in range(remaining_attempts):
                        boundary_start = perf_counter()
                        try:
                            guard.boundary(
                                job['key'],
                                stop_requested=self.stop.exists,
                            )
                        finally:
                            receipt = (
                                self.output / 'environment' / f'boundary-{uuid4().hex[:12]}.json'
                            )
                            replace_json(
                                receipt,
                                {
                                    'pair': job['key'],
                                    'retry_index': retry_index,
                                    'wall_s': perf_counter() - boundary_start,
                                },
                            )
                        try:
                            result = development_pairs._pair(
                                (job['key'], job),
                                root=self.pairs,
                                collect=self._collect,
                                verify=self._read_pair,
                                environment=POWER,
                                workers=WORKERS,
                                reuse_completed=lambda _attempt, row: (
                                    not row.get('environment', {}).get('blockers')
                                ),
                            )
                        except environment.EnvironmentStop:
                            current_retryable = []
                            for attempt in pair.iterdir():
                                if not attempt.is_dir() or not (attempt / 'error.json').is_file():
                                    continue
                                environment_path = attempt / 'environment.json'
                                has_stop = environment_path.is_file() and bool(
                                    read(environment_path).get('stop_reason')
                                )
                                has_standby_retry = (
                                    attempt / 'environment_retry_evidence.json'
                                ).is_file()
                                if has_stop or has_standby_retry:
                                    current_retryable.append(attempt)
                            if len(current_retryable) != len(retryable_attempts) + retry_index + 1:
                                raise
                            previous_attempts = {
                                attempt.resolve() for attempt in retryable_attempts
                            }
                            new_standby_retry = [
                                attempt
                                for attempt in current_retryable
                                if attempt.resolve() not in previous_attempts
                                and (attempt / 'environment_retry_evidence.json').is_file()
                            ]
                            if not new_standby_retry:
                                raise
                            if len(current_retryable) > self.max_environment_retries:
                                raise environment.EnvironmentStop(
                                    'registered_environment_retry_limit_reached'
                                )
                            continue
                        attempt = pair / result['attempt']
                        row = self._read_pair(attempt, job)
                        facts = row.get('environment', {})
                        blockers = facts.get('blockers', [])
                        attempts_history = list(resolution.get('attempts', []))
                        if not any(
                            item.get('attempt') == attempt.name for item in attempts_history
                        ):
                            attempts_history.append(
                                {
                                    'attempt': attempt.name,
                                    'status': 'eligible'
                                    if not blockers
                                    else 'environment_ineligible',
                                    'blockers': blockers,
                                    'reason': _confirmed_environment_retry_reason(row),
                                }
                            )
                        retry_count = max(0, len(retryable_attempts) + len(attempts_history) - 1)
                        if not blockers:
                            _write_pair_resolution(
                                pair,
                                pair_key=job['key'],
                                status='eligible_final',
                                retry_limit=self.max_environment_retries,
                                retry_count=retry_count,
                                attempts=attempts_history,
                                selected_attempt=attempt.name,
                                reason=None,
                            )
                            break
                        reason = _confirmed_environment_retry_reason(row)
                        attempt_count = len(retryable_attempts) + len(attempts_history)
                        if reason is not None and attempt_count <= self.max_environment_retries:
                            retry_count = attempt_count
                            attempts_history[-1]['status'] = 'environment_ineligible_retrying'
                            _write_pair_resolution(
                                pair,
                                pair_key=job['key'],
                                status='retry_pending',
                                retry_limit=self.max_environment_retries,
                                retry_count=retry_count,
                                attempts=attempts_history,
                                selected_attempt=None,
                                reason=reason,
                            )
                            resolution = {
                                'attempts': attempts_history,
                                'retry_count': retry_count,
                                'status': 'retry_pending',
                            }
                            continue
                        terminal_status = (
                            'retry_limit_reached' if reason is not None else 'diagnostic_final'
                        )
                        _write_pair_resolution(
                            pair,
                            pair_key=job['key'],
                            status=terminal_status,
                            retry_limit=self.max_environment_retries,
                            retry_count=retry_count,
                            attempts=attempts_history,
                            selected_attempt=None,
                            reason=reason or 'environment_ineligible_without_confirmed_cause',
                        )
                        break

    def _rows(self) -> Iterator[tuple[str, Raw]]:
        """保存済みペアだけを予定順に再検証する。"""
        for key, job in self.jobs.items():
            row = self._sealed(job, verify=True)
            if row is not None:
                yield key, row

    def status(self) -> Raw:
        """マーカーに基づく進捗を取得し、検証済み棋力と区別する。"""
        done = [key for key, job in self.jobs.items() if self._sealed(job, verify=False)]
        pair_states = {}
        for key in self.jobs:
            path = self.pairs / key / 'pair_resolution.json'
            if path.is_file():
                pair_states[key] = read(path)
        return {
            'mode': self.mode,
            'campaign': str(self.output),
            'registered': self.registration.exists(),
            'planned_pairs': len(self.jobs),
            'complete_markers': done,
            'next_pair': next((key for key in self.jobs if key not in done), None),
            'pause_requested': self.stop.exists(),
            'pair_resolution': pair_states,
        }

    def analyze(self) -> Raw:
        """保存済みの原証拠だけを読み、出力は別のJSONに保存する。"""
        if not self.registration.exists():
            raise ValueError('no recorded campaign')
        with development_pairs._lease(self.output / 'campaign.lock'):
            if read(self.registration)['inputs'] != self.inputs():
                raise ValueError('recorded analysis inputs differ')
            rows = dict(self._rows())
            retries = {}
            for key in self.jobs:
                pair = self.pairs / key
                attempts = [p for p in pair.iterdir() if p.is_dir()] if pair.exists() else []
                stopped = {}
                for attempt in attempts:
                    path = attempt / 'environment.json'
                    if path.exists() and (reason := read(path).get('stop_reason')):
                        stopped[attempt.name] = reason
                    retry_path = attempt / 'environment_retry_evidence.json'
                    if retry_path.exists():
                        stopped[attempt.name] = {
                            'reason': read(retry_path)['reason'],
                            'sha256': sha(retry_path),
                        }
                retries[key] = {
                    'attempts': len(attempts),
                    'retries': max(0, len(attempts) - 1),
                    'environment_stops': stopped,
                    'pair_resolution': (
                        read(pair / 'pair_resolution.json')
                        if (pair / 'pair_resolution.json').is_file()
                        else None
                    ),
                }
            summary = reports.summarize(
                rows,
                self.jobs,
                self.mode,
                self.config['seeds']['bootstrap'],
                legacy(self.assets).depth,
            )
            boundaries = sorted((self.output / 'environment').glob('boundary-*.json'))
            summary.update(
                registration_sha256=sha(self.registration),
                retries=retries,
                recorded_pair_acquisition_s=sum(float(row['wall_s']) for row in rows.values()),
                recorded_environment_check_and_wait_s=sum(
                    float(read(p)['wall_s']) for p in boundaries
                ),
            )
            replace_json(self.output / 'analysis.json', summary)
        return summary


def main() -> int:
    """PowerShellから計画確認・取得・再開・再集計を操作する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=CONFIG)
    parser.add_argument('--assets', type=Path, default=ROOT / 'evaluation_results')
    parser.add_argument('--smoke', action='store_true')
    parser.add_argument('command', choices=('plan', 'run', 'status', 'pause', 'resume', 'analyze'))
    args = parser.parse_args()
    try:
        study = Study(args.config, args.assets, 'smoke' if args.smoke else 'production')
        if args.command == 'plan':
            result = study.inputs()
            result.update(
                output=str(study.output), planned_pairs=len(study.jobs), games=len(study.jobs) * 2
            )
        elif args.command == 'status':
            result = study.status()
        elif args.command == 'pause':
            if not study.registration.exists():
                raise ValueError('no started campaign')
            replace_json(study.stop, {'request': 'stop after current pair'})
            result = study.status()
        elif args.command == 'analyze':
            analysis = study.analyze()
            result = {
                k: analysis[k] for k in ('mode', 'planned_pairs', 'recorded_pairs', 'decision')
            }
            result['report'] = str(study.output / 'analysis.json')
        else:
            try:
                study._start(args.command == 'resume')
            except environment.EnvironmentStop as error:
                replace_json(study.output / f'stop-{uuid4().hex[:10]}.json', {'reason': str(error)})
                print(f'PAUSED: {error}', file=sys.stderr)
                return 1
            result = study.status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError) as error:
        print(f'{type(error).__name__}: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
