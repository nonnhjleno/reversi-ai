"""Candidate-Bの時間制限付きconfirmatory評価をpair単位で取得・検証する。"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from time import perf_counter
from typing import TYPE_CHECKING, cast
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from harness import analysis, contracts, evaluate, openings, search_budget, statistics
from tools import development_pairs, experiment_environment as environment, quality, research_assets
from tools.manual_b_backend import Raw, legacy, read, sha
from tools.phase7_longrun_os import replace_json
from tools.submission_candidate_b_setup import (
    A2_CONFIG,
    ASSETS,
    CONFIG,
    EXPERIMENT,
    PAIR_COUNT,
    ROOT as SETUP_ROOT,
)

if TYPE_CHECKING:
    from harness.contracts import _SourceReport
    from harness.openings import _OpeningEntry, _Population

ROOT = SETUP_ROOT
REPLACEMENT_EXPERIMENT = '20261214-02'
TRACE_ADAPTER = ROOT / 'tools/submission_candidate_b_preflight.py'
POWER = environment.PowerPolicy(battery_stop_percent=20)
LIMITS = {'startup': 5, 'routine': 1, 'genmove': 10, 'target': 7, 'mt_internal': 6.5}
CAMPAIGN = ASSETS / 'submission-b' / EXPERIMENT / 'campaign'
# 初回SmokeはRSS採取adapter欠落でfailedとして保全したため、修正後を別領域へ保存する。
SMOKE_CAMPAIGN = ASSETS / 'submission-b' / EXPERIMENT / 'smoke-runner-fix-06'
RAW_EVIDENCE = ASSETS / 'sb' / 'candidate-b-runs'


def _source_hashes() -> dict[str, str]:
    """登録と取得・再検証が同じソースを照合するための実バイトhash。"""
    return {
        'runner': sha(Path(__file__)),
        'setup': sha(ROOT / 'tools/submission_candidate_b_setup.py'),
        'evaluate': sha(ROOT / 'harness/evaluate.py'),
        'analysis': sha(ROOT / 'harness/analysis.py'),
        'contracts': sha(ROOT / 'harness/contracts.py'),
        'statistics': sha(ROOT / 'harness/statistics.py'),
        'environment': sha(ROOT / 'tools/experiment_environment.py'),
        'development_pairs': sha(ROOT / 'tools/development_pairs.py'),
        'referee': sha(ROOT / 'harness/referee.py'),
    }


def _role_records(entries: list[_OpeningEntry], seed: int) -> list[Raw]:
    """登録順でcaseごとの両role seedと先後交換ペアIDを返す。"""
    records = []
    for entry in entries:
        case_id = entry['case_id']
        seeds = {role: contracts.seed_for(seed, case_id, role) for role in ('A', 'B')}
        records.append(
            {'case_id': case_id, 'pair_id': contracts.pair_id_for(case_id, seeds), **seeds}
        )
    return records


def _selected(config: Raw) -> list[_OpeningEntry]:
    """登録済みのeligible母集団とseedから、50序盤を再現する。"""
    path = research_assets.resolve_asset(
        str(config['openings']['population_path']),
        expected_sha256=str(config['openings']['population_sha256']),
    )
    population = openings.load_population(path)
    if (
        sha(path) != config['openings']['population_sha256']
        or population['population_hash'] != config['openings']['population_hash']
        or population['purpose'] != 'held_out'
        or population['population_size'] < PAIR_COUNT
    ):
        raise ValueError('registered_candidate_b_population_mismatch')
    entries, manifest = openings.select_entries(
        population, PAIR_COUNT, int(config['openings']['selection_seed'])
    )
    if manifest != config['openings']['selection_manifest']:
        raise ValueError('registered_candidate_b_selection_mismatch')
    return entries


def _config_pair(f_hash: str) -> tuple[Raw, Raw]:
    """MTの6.5秒予算と凍結Fのhash限定none免除を返す。"""
    return (
        {
            'format_version': 2,
            'budget': {'kind': 'time', 'limit_ns': 6_500_000_000},
            'search': {'deterministic': False},
        },
        {
            'format_version': 2,
            'budget': {
                'kind': 'none',
                'exemption': {
                    'reason': '凍結済みFの既登録6.5秒時間探索を変更せずbaselineとして比較する',
                    'target_sha256': f_hash,
                },
            },
            'search': {},
        },
    )


def _mt_search_environment(settings: Mapping[str, object]) -> dict[str, str]:
    """Depth登録profileがManual/timeのときだけMTの既存環境変数を返す。"""
    profile = settings.get('MT')
    if (
        not isinstance(profile, (list, tuple))
        or len(profile) != 2
        or profile[0] != 'manual'
        or profile[1] != 'time'
    ):
        raise ValueError('candidate_b_registered_mt_profile_mismatch')
    return {
        'REVERSI_BOARD_BACKEND': 'bitboard',
        'REVERSI_MANUAL_EVALUATION': 'manual-mobility',
        'REVERSI_RESEARCH_DEPTH': 'time',
    }


def _write_mt_entry(
    path: Path, *, role: str, runtime: Path, search_environment: Mapping[str, str]
) -> Path:
    """登録済み6.5秒予算を照合して、凍結MTを起動する薄いwrapperを保存する。"""
    target = runtime / 'reversi.py'
    code = f"""import json, os, runpy, sys
from uuid import uuid4
context = json.loads(os.environ.get('REVERSI_EVAL_TRACE_CONTEXT', '{{}}'))
config_path = os.environ.get('REVERSI_EVAL_CONFIG')
if not config_path:
    raise ValueError('candidate_b_mt_budget_missing')
with open(config_path, encoding='utf-8') as source:
    config = json.load(source)
if config.get('budget') != {{'kind': 'time', 'limit_ns': 6500000000}} or config.get('search') != {{'deterministic': False}}:
    raise ValueError('candidate_b_mt_budget_mismatch')
if context.get('purpose') == 'game' and context.get('player') != {role!r}:
    raise ValueError('candidate_b_mt_role_mismatch')
for key in tuple(os.environ):
    if key.startswith('REVERSI_'):
        del os.environ[key]
os.environ.update({dict(search_environment)!r})
stem = '-'.join((str(context.get('purpose','direct')),str(context.get('leg','x')),{role!r},uuid4().hex))
os.environ['REVERSI_DEPTH_METRICS'] = {str(path.parent)!r} + '/search-' + stem + '.jsonl'
sys.path.insert(0, {str(runtime)!r})
runpy.run_path({str(target)!r}, run_name='__main__')
"""
    with path.open('x', encoding='utf-8') as opened:
        opened.write(code)
    return path


def _power_stratum(power: object) -> tuple[object, object] | None:
    """電源sourceと省電力状態の両方が既知なら層を返す。"""
    if not isinstance(power, dict):
        return None
    source, saver = power.get('source'), power.get('power_saver')
    if source not in ('ac', 'battery', 'no_battery') or type(saver) is not bool:
        return None
    return source, saver


def _retry_cause(environment_record: Raw, report: Raw) -> str | None:
    """勝敗・AI faultを使わず、記録された電源またはstandby変化だけを分類する。"""
    games = report.get('games')
    if (
        not isinstance(games, list)
        or len(games) != 2
        or any(
            not isinstance(game, dict)
            or game.get('game_status') != 'complete'
            or game.get('protocol_status') != 'verified'
            or game.get('error') is not None
            for game in games
        )
    ):
        return None
    blockers = set(environment_record.get('blockers', [])) - {'cpu_unstable'}
    if blockers == {'standby_event'}:
        before, after = environment_record.get('before'), environment_record.get('after')
        if isinstance(before, dict) and isinstance(after, dict):
            before_events, after_events = before.get('events'), after.get('events')
            if (
                isinstance(before_events, list)
                and isinstance(after_events, list)
                and max(
                    (event.get('record', 0) for event in before_events if isinstance(event, dict)),
                    default=0,
                )
                != max(
                    (event.get('record', 0) for event in after_events if isinstance(event, dict)),
                    default=0,
                )
            ):
                return 'verified_standby_transition'
    if blockers == {'mixed_or_unknown_power'}:
        powers = [environment_record.get('before'), *environment_record.get('observations', [])]
        after = environment_record.get('after')
        if after is not None:
            powers.append(after)
        strata = {
            _power_stratum(item.get('power') if isinstance(item, dict) else item)
            for item in powers
            if isinstance(item, dict)
        }
        if None not in strata and len(strata) > 1:
            return 'verified_power_or_saver_transition'
    return None


def _report_eligible(report: Raw, environment_record: Raw) -> tuple[bool, str | None]:
    """schema5原報告をfresh検証し、CPU比単独を環境失格から除外する。"""
    blockers = set(environment_record.get('blockers', [])) - {'cpu_unstable'}
    if blockers:
        return False, 'environment:' + ','.join(sorted(blockers))
    if report.get('conditions', {}).get('evaluation_profile') == 'smoke':
        games = report.get('games')
        if (
            isinstance(games, list)
            and len(games) == 2
            and all(
                isinstance(game, dict)
                and game.get('game_status') == 'complete'
                and game.get('protocol_status') == 'verified'
                and game.get('error') is None
                for game in games
            )
        ):
            return True, None
        return False, 'smoke_game_or_protocol_failed'
    eligible, reason = analysis.statistical_eligibility(cast('_SourceReport', report))
    return eligible, reason


def _require_trace_after_complete_pair(report: Raw) -> None:
    """対局が成立しても必須の計測が欠けた場合は、その原証拠を残して収集を止める。"""
    games = report['games']
    if len(games) != 2 or any(
        game.get('game_status') != 'complete'
        or game.get('protocol_status') != 'verified'
        or game.get('error') is not None
        for game in games
    ):
        return
    for role in ('A', 'B'):
        if report.get('determinism', {}).get(role, {}).get('status') != 'verified':
            raise RuntimeError(f'candidate_b_probe_failed:{role}')
        for game in games:
            trace = game['players'][role]['budget_trace'].get('artifact')
            if not isinstance(trace, dict) or trace.get('exists') is not True:
                raise RuntimeError(f'candidate_b_game_trace_missing:{role}')


def _quantiles(values: list[float]) -> Raw:
    """観測値を変更せず、平均・p50・p95・範囲を返す。"""
    if not values:
        return {
            'count': 0,
            'minimum': None,
            'median': None,
            'p95': None,
            'maximum': None,
            'mean': None,
        }
    ordered = sorted(values)

    def quantile(probability: float) -> float:
        position = probability * (len(ordered) - 1)
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        fraction = position - lower
        return ordered[lower] * (1 - fraction) + ordered[upper] * fraction

    return {
        'count': len(ordered),
        'minimum': ordered[0],
        'median': quantile(0.5),
        'p95': quantile(0.95),
        'maximum': ordered[-1],
        'mean': sum(ordered) / len(ordered),
    }


def _diagnostics(rows: list[Raw]) -> Raw:
    """外部応答、MT trace、Fの取得不能診断、CPU/電源/RSSを集計する。"""
    external: dict[str, list[float]] = {'MT': [], 'F': []}
    internal: dict[str, list[float]] = {
        'completed_depth': [],
        'nodes': [],
        'nps': [],
        'leaves': [],
        'search_seconds': [],
    }
    rss_values: list[float] = []
    cpu_ratios: list[float] = []
    power_states = []
    for row in rows:
        report = cast(Raw, row['report'])
        evidence_root = Path(str(report['evidence']['root']))
        for game in report['games']:
            for role, arm in (('A', 'MT'), ('B', 'F')):
                player = game['players'][role]
                external[arm].extend(
                    float(command['seconds'])
                    for command in player['commands']
                    if command['command'].startswith('genmove ')
                    and type(command.get('seconds')) in (int, float)
                )
            artifact = game['budget']['A'].get('artifact')
            if isinstance(artifact, dict) and isinstance(artifact.get('path'), str):
                trace_path = evidence_root / artifact['path']
                if trace_path.is_file() and artifact.get('sha256') == sha(trace_path):
                    for line in trace_path.read_text(encoding='utf-8').splitlines():
                        event = json.loads(line)
                        if event.get('type') != 'genmove' or event.get('phase') != 'normal_move':
                            continue
                        for field in ('completed_depth', 'nodes', 'leaves'):
                            value = event.get(field)
                            if type(value) is int and value >= 0:
                                internal[field].append(float(value))
                        elapsed_ns = event.get('search_elapsed_ns')
                        nodes = event.get('nodes')
                        if type(elapsed_ns) is int and elapsed_ns > 0 and type(nodes) is int:
                            elapsed = elapsed_ns / 1_000_000_000
                            internal['search_seconds'].append(elapsed)
                            internal['nps'].append(nodes / elapsed)
        facts = cast(Raw, row['environment'])
        ratio = facts.get('cpu_ratio')
        if type(ratio) in (int, float):
            cpu_ratios.append(cast(float, ratio))
        power_states.append(
            {
                'case_id': row['case_id'],
                'stratum': facts.get('stratum'),
                'before': cast(Raw, facts.get('before', {})).get('power'),
                'after': (
                    cast(Raw, facts['after']).get('power')
                    if isinstance(facts.get('after'), dict)
                    else None
                ),
                'process_cpu_before': cast(Raw, facts.get('before', {})).get('process_cpu'),
                'process_cpu_after': (
                    cast(Raw, facts['after']).get('process_cpu')
                    if isinstance(facts.get('after'), dict)
                    else None
                ),
                'standby_blockers': [
                    blocker
                    for blocker in facts.get('blockers', [])
                    if blocker in ('standby_event', 'standby_log_unavailable')
                ],
            }
        )
        attempt_path = Path(str(row['path']))
        rss_path = attempt_path / 'rss.json'
        if rss_path.is_file():
            samples = json.loads(rss_path.read_text(encoding='utf-8'))
            if isinstance(samples, list):
                rss_values.extend(
                    float(sample['rss'])
                    for sample in samples
                    if isinstance(sample, dict) and type(sample.get('rss')) in (int, float)
                )
    return {
        'external_genmove_seconds': {role: _quantiles(values) for role, values in external.items()},
        'target_7_seconds_overruns': {
            role: sum(value > 7 for value in values) for role, values in external.items()
        },
        'mt_search': {key: _quantiles(values) for key, values in internal.items()},
        'f_internal_search': {
            'status': 'unavailable',
            'reason': 'frozen_submission_has_no_internal_trace',
        },
        'rss_bytes': _quantiles(rss_values),
        'cpu_ratio': {
            **_quantiles(cpu_ratios),
            'above_1_20_count': sum(value > 1.20 for value in cpu_ratios),
            'qualification_effect': 'diagnostic_only',
        },
        'power_and_process_cpu_by_pair': power_states,
    }


class Campaign:
    """50序盤pairの原報告・環境観測・採用attemptを再検証できる形で管理する。"""

    def __init__(
        self,
        config_path: Path = CONFIG,
        *,
        smoke: bool = False,
        quality_report: Path | None = None,
    ) -> None:
        self.config_path = config_path.resolve()
        self.config = read(self.config_path)
        self.config_sha = sha(self.config_path)
        self.quality_report = None if quality_report is None else quality_report.resolve()
        self.experiment = str(self.config['experiment'])
        if self.experiment not in (EXPERIMENT, REPLACEMENT_EXPERIMENT):
            raise ValueError('candidate_b_experiment_id_mismatch')
        self.instrumented = self.experiment == REPLACEMENT_EXPERIMENT
        if self.instrumented and smoke:
            raise ValueError('candidate_b_replacement_uses_separate_development_preflight')
        self.smoke = smoke
        population_spec = self.config['smoke'] if smoke else self.config['openings']
        self.population_path = research_assets.resolve_asset(
            str(population_spec['population_path']),
            expected_sha256=str(population_spec['population_sha256']),
        )
        self.entries = self._entries()
        self.output = (
            ASSETS / 'submission-b' / self.experiment / 'campaign'
            if self.instrumented
            else SMOKE_CAMPAIGN
            if smoke
            else CAMPAIGN
        )
        self.pairs = self.output / 'pairs'
        self.registration = self.output / 'registration.json'
        self.pause_file = self.output / 'pause-request.json'
        self.frozen = self.output / 'frozen'
        a2 = read(A2_CONFIG)
        runtime_path = str(a2['depth']['runtime_path'])
        self.runtime = research_assets.resolve_asset(
            f'{runtime_path}/reversi.py',
            expected_sha256=str(a2['depth']['runtime_files']['reversi.py']),
        ).parent
        self.frozen_zip = research_assets.resolve_asset(
            str(self.config['frozen_f']['zip_path']),
            expected_sha256=str(self.config['frozen_f']['sha256']),
        )
        self.jobs = self._jobs()

    def _entries(self) -> list[_OpeningEntry]:
        """本番50件か、登録済み開発Smoke一件を順序固定で返す。"""
        if self.smoke:
            smoke_path = self.population_path
            if sha(smoke_path) != self.config['smoke']['population_sha256']:
                raise ValueError('registered_candidate_b_smoke_hash_mismatch')
            (entry,) = openings.load_population(smoke_path)['entries']
            if (
                entry['case_id'] != self.config['smoke']['case_id']
                or entry['orbit_id'] != self.config['smoke']['orbit_id']
            ):
                raise ValueError('registered_candidate_b_smoke_case_mismatch')
            return [entry]
        return _selected(self.config)

    def _jobs(self) -> dict[str, Raw]:
        """先後交換順をselection manifest順に固定する。"""
        return {
            f'{index + 1:02}-mt-f': {
                'key': f'{index + 1:02}-mt-f',
                'index': index,
                'case_id': entry['case_id'],
                'orbit_id': entry['orbit_id'],
                'entry': entry,
                'population_path': str(self.population_path),
                'candidate_a': 'MT',
                'candidate_b': 'F',
                'legs': [0, 1],
            }
            for index, entry in enumerate(self.entries)
        }

    def _frozen_members(self) -> dict[str, Path]:
        """凍結F ZIP内全memberのhashを検証して隔離領域へ展開する。"""
        if sha(self.frozen_zip) != self.config['frozen_f']['sha256']:
            raise ValueError('candidate_b_frozen_f_hash_mismatch')
        expected: dict[str, str] = self.config['frozen_f']['members']
        self.frozen.mkdir(parents=True, exist_ok=True)
        with ZipFile(self.frozen_zip) as archive:
            names = archive.namelist()
            if len(names) != len(expected) or set(names) != set(expected):
                raise ValueError('candidate_b_frozen_f_members_mismatch')
            for name in names:
                if Path(name).name != name:
                    raise ValueError('candidate_b_frozen_f_unsafe_member')
                data = archive.read(name)
                if __import__('hashlib').sha256(data).hexdigest() != expected[name]:
                    raise ValueError(f'candidate_b_frozen_f_member_hash_mismatch:{name}')
                target = self.frozen / name
                if target.exists():
                    if target.read_bytes() != data:
                        raise ValueError(f'candidate_b_frozen_f_extracted_bytes_changed:{name}')
                else:
                    with target.open('xb') as stream:
                        stream.write(data)
        return {name: self.frozen / name for name in expected}

    def _launchers(self) -> dict[str, Path]:
        """事前固定した起動ファイルと計測アダプターの実バイトを照合する。"""
        binding = self.config['instrumentation']
        if sha(TRACE_ADAPTER) != binding['adapter_sha256']:
            raise ValueError('candidate_b_trace_adapter_hash_changed')
        directory = self.output.parent / 'launchers'
        launchers = {'MT': directory / 'MT.py', 'F': directory / 'F.py'}
        for label, path in launchers.items():
            if sha(path) != binding['entrypoint_sha256'][label]:
                raise ValueError(f'candidate_b_trace_launcher_hash_changed:{label}')
        if tuple(binding['budgets']) != _config_pair(sha(launchers['F'])):
            raise ValueError('candidate_b_trace_budget_binding_changed')
        return launchers

    def _entrance(self, attempt: Path) -> tuple[dict[str, Path], dict[str, list[Path]]]:
        """旧試行と新規登録の起動経路を読み分け、実行対象と付属ファイルを返す。"""
        frozen = self._frozen_members()
        assets = {
            'MT': [self.runtime / name for name in read(A2_CONFIG)['depth']['runtime_files']],
            'F': list(frozen.values()),
        }
        if self.instrumented:
            for paths in assets.values():
                paths.append(TRACE_ADAPTER)
            return self._launchers(), assets
        mt_entry = attempt / 'MT.py'
        _write_mt_entry(
            mt_entry,
            role='A',
            runtime=self.runtime,
            search_environment=_mt_search_environment(legacy(ASSETS).depth.SETTINGS),
        )
        return {'MT': mt_entry, 'F': frozen['reversi.py']}, assets

    def inputs(self) -> Raw:
        """登録、runtime、seed、candidate bytes、制限と環境方針を検証用に固定する。"""
        if (
            sys.platform != 'win32'
            or sys.version_info[:3] != (3, 13, 5)
            or sys.prefix != sys.base_prefix
        ):
            raise ValueError('direct Windows CPython 3.13.5 is required')
        if not self.smoke and len(self.entries) != PAIR_COUNT:
            raise ValueError('candidate_b_requires_50_registered_pairs')
        if self.smoke and len(self.entries) != 1:
            raise ValueError('candidate_b_smoke_requires_one_pair')
        a2 = read(A2_CONFIG)
        if sha(A2_CONFIG) != self.config['mt_config_sha256']:
            raise ValueError('candidate_a2_configuration_hash_changed')
        if (
            sha(research_assets.resolve_asset('submission-a/20261213-01/p/analysis.json'))
            != self.config['candidate_a2_result_sha256']
        ):
            raise ValueError('candidate_a2_result_hash_changed')
        if a2['depth']['profiles']['MT'] != self.config['mt']:
            raise ValueError('candidate_a2_mt_profile_changed')
        for name, digest in self.config['mt_runtime_files'].items():
            if sha(self.runtime / name) != digest:
                raise ValueError(f'candidate_a2_mt_runtime_changed:{name}')
        frozen = self._frozen_members()
        if sha(frozen['reversi.py']) != self.config['frozen_f']['members']['reversi.py']:
            raise ValueError('candidate_b_frozen_f_entrypoint_changed')
        source_population = openings.load_population(self.population_path)
        if self.smoke:
            audit = read(
                research_assets.resolve_asset(
                    str(self.config['audit_path']),
                    expected_sha256=str(self.config['audit_sha256']),
                )
            )
            selection_manifest: Raw = {
                'selection_algorithm': 'preregistered_single_development_smoke_v1',
                'selection_seed': audit['smoke_selection_seed'],
                'selected_case_ids': [entry['case_id'] for entry in self.entries],
            }
            role_seeds = [
                {
                    'case_id': entry['case_id'],
                    'A': contracts.seed_for(int(self.config['match_seed']), entry['case_id'], 'A'),
                    'B': contracts.seed_for(int(self.config['match_seed']), entry['case_id'], 'B'),
                }
                for entry in self.entries
            ]
        else:
            selection_manifest = self.config['openings']['selection_manifest']
            role_seeds = self.config['role_seeds']
        record: Raw = {
            'experiment': self.experiment,
            'smoke': self.smoke,
            'registration_sha256': self.config_sha,
            'candidate_a2_reference_only': self.config['candidate_a2_reference_only'],
            'candidate_a2_config_sha256': sha(A2_CONFIG),
            'frozen_f_zip_sha256': sha(self.frozen_zip),
            'frozen_f_entrypoint_sha256': sha(frozen['reversi.py']),
            'mt_profile': self.config['mt'],
            'mt_runtime_files': self.config['mt_runtime_files'],
            'opening_population_hash': source_population['population_hash'],
            'raw_evidence_root': str(RAW_EVIDENCE),
            'selected_case_ids': [entry['case_id'] for entry in self.entries],
            'selection_manifest': selection_manifest,
            'role_seeds': role_seeds,
            'match_seed': self.config['match_seed'],
            'bootstrap_seed': self.config['bootstrap_seed'],
            'timeouts_s': LIMITS,
            'workers': 1,
            'power_policy': {
                'ac_allowed': True,
                'battery_above_percent': 20,
                'stop_at_or_below_percent': 20,
                'pair_power_and_saver_constant': True,
                'cpu_probe_ratio_over_1_20': 'diagnostic_only',
            },
            'retry_limit_per_pair': 1,
            'retry_causes': self.config['retry'],
            'runtime': {
                'python': sys.version,
                'executable': str(Path(sys.executable).resolve()),
                'computer': platform.node(),
                'platform': platform.platform(),
            },
            'source_hashes': _source_hashes(),
            'quality_evidence': self._quality_evidence(required=False),
        }
        if self.instrumented:
            self._launchers()
            if self.config['source_hashes'] != record['source_hashes']:
                raise ValueError('candidate_b_preregistered_source_hashes_changed')
            if (
                sha(
                    research_assets.resolve_asset(
                        str(self.config['audit_path']),
                        expected_sha256=str(self.config['audit_sha256']),
                    )
                )
                != self.config['audit_sha256']
            ):
                raise ValueError('candidate_b_replacement_audit_hash_changed')
            if role_seeds != _role_records(self.entries, int(self.config['match_seed'])):
                raise ValueError('candidate_b_preregistered_role_seeds_changed')
            record['instrumentation'] = self.config['instrumentation']
        return record

    def _quality_evidence(self, *, required: bool) -> Raw | None:
        """run/resumeに必要なResearch Fullのscope・資産・source証拠を検証する。"""
        if self.quality_report is None:
            if required:
                raise ValueError('candidate_b_research_full_quality_evidence_required')
            return None
        return quality.verify_quality_report(
            self.quality_report,
            ROOT,
            required_scope='research-full',
            research_group='research-candidate-b',
        )

    def plan(self) -> Raw:
        """書込みなしで候補、序盤、budget policyと予定量を表示する。"""
        return {
            'inputs': self.inputs(),
            'output': str(self.output),
            'planned_pairs': len(self.jobs),
            'planned_games': len(self.jobs) * 2,
            'profile': 'smoke' if self.smoke else 'confirmatory-time',
            'production_start_authorized': self.config['status'] == 'preregistered',
        }

    def _register(self, *, resume: bool) -> None:
        """取得前に実bytes、source、config、計画を一度だけ登録する。"""
        inputs = self.inputs()
        if self.registration.exists():
            if not resume or read(self.registration).get('inputs') != inputs:
                raise ValueError('candidate_b_registered_inputs_differ')
        else:
            if resume:
                raise ValueError('candidate_b_campaign_has_no_registration')
            if self.config['status'] != 'preregistered' and not self.smoke:
                raise ValueError('candidate_b_registration_is_not_sealed')
            existing = (
                {path.name for path in self.output.iterdir()} if self.output.exists() else set()
            )
            if existing - {'frozen'}:
                raise ValueError('unregistered_candidate_b_campaign_has_unexpected_files')
            self.output.mkdir(parents=True, exist_ok=True)
            replace_json(
                self.registration,
                {
                    'format_version': 1,
                    'inputs': inputs,
                    'source_commit': subprocess.check_output(
                        ['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True
                    ).strip(),
                },
            )

    def _attempt_collect(self, attempt: Path, job: Raw) -> Raw:
        """schema5 confirmatory-timeで先後交換2局を独立refereeから取得する。"""
        attempt.mkdir(parents=True, exist_ok=True)
        entrypoints, assets = self._entrance(attempt)
        mt_entry, f_entry = entrypoints['MT'], entrypoints['F']
        depth = legacy(ASSETS).depth
        population = setup_population(job['entry'], Path(str(job['population_path'])))
        opening_path = attempt / 'opening.json'
        replace_json(opening_path, population)
        config_a, config_b = _config_pair(sha(f_entry))
        runtime_assets, f_assets = assets['MT'], assets['F']
        input_record = {
            'job': {
                key: value for key, value in job.items() if key not in ('entry', 'population_path')
            },
            'opening_population_path': str(self.population_path),
            'registration_sha256': sha(self.registration),
            'opening_sha256': sha(opening_path),
            'executables': {'MT': sha(mt_entry), 'F': sha(f_entry)},
            'assets': {
                'MT': {path.name: sha(path) for path in runtime_assets},
                'F': {path.name: sha(path) for path in f_assets},
            },
            'budget_configs': {'MT': config_a, 'F': config_b},
            'started_utc': datetime.now(UTC).isoformat(),
            'argv': sys.orig_argv,
        }
        replace_json(attempt / 'input.json', input_record)
        process_env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith('REVERSI_') and key != 'PYTHONPATH'
        }
        process_env.update(PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
        started = perf_counter()
        with (
            patch.dict(os.environ, process_env, clear=True),
            patch.object(depth, '_peak_bytes', legacy(ASSETS).native_peak_bytes),
            depth.observe_rss() as rss,
        ):
            report = evaluate.evaluate(
                mt_entry,
                f_entry,
                games=2,
                seed=int(self.config['match_seed']),
                startup_timeout=LIMITS['startup'],
                command_timeout=LIMITS['routine'],
                genmove_timeout=LIMITS['genmove'],
                assets_a=runtime_assets,
                assets_b=f_assets,
                openings_file=opening_path,
                selection_seed=(
                    int(
                        read(
                            research_assets.resolve_asset(
                                str(self.config['audit_path']),
                                expected_sha256=str(self.config['audit_sha256']),
                            )
                        )['smoke_selection_seed']
                    )
                    if self.smoke
                    else int(self.config['openings']['selection_seed'])
                ),
                config_a=config_a,
                config_b=config_b,
                budget_policy='descriptive' if self.smoke else 'baseline-asymmetric',
                evaluation_profile='smoke' if self.smoke else 'confirmatory-time',
                require_budget_verification=not self.smoke,
                confidence=0.95,
                evidence_dir=RAW_EVIDENCE,
                bootstrap_seed=None if self.smoke else int(self.config['bootstrap_seed']),
            )
        replace_json(attempt / 'report.json', report)
        replace_json(attempt / 'rss.json', rss)
        replace_json(attempt / 'elapsed.json', {'wall_s': perf_counter() - started})
        return cast(Raw, report)

    def _verify_attempt(self, attempt: Path, job: Raw) -> Raw:
        """complete marker、入出力hashとschema5の正式な全軸検査を再実行する。"""
        marker = attempt / 'complete.json'
        if not marker.is_file() or read(marker) != development_pairs._inventory(attempt):
            raise ValueError(f'candidate_b_attempt_inventory_mismatch:{attempt}')
        record = read(attempt / 'input.json')
        report = cast('_SourceReport', read(attempt / 'report.json'))
        conditions = report['conditions']
        entrypoints = (
            self._launchers()
            if self.instrumented
            else {'MT': attempt / 'MT.py', 'F': self.frozen / 'reversi.py'}
        )
        expected_config_hashes = {
            label: sha256(
                search_budget.canonical_json(
                    search_budget.normalize_config(record['budget_configs'][key])
                ).encode('utf-8')
            ).hexdigest()
            for label, key in (('A', 'MT'), ('B', 'F'))
        }
        if (
            record['registration_sha256'] != sha(self.registration)
            or record['job']['case_id'] != job['case_id']
            or sha(attempt / 'opening.json') != record['opening_sha256']
            or read(attempt / 'opening.json')
            != setup_population(job['entry'], Path(str(job['population_path'])))
            or record['executables']['MT'] != sha(entrypoints['MT'])
            or record['executables']['F'] != sha(entrypoints['F'])
            or report['targets']['A']['sha256'] != record['executables']['MT']
            or report['targets']['B']['sha256'] != record['executables']['F']
            or conditions['evaluation_profile'] != ('smoke' if self.smoke else 'confirmatory-time')
            or conditions['games'] != 2
            or conditions['planned_games'] != 2
            or conditions['seed'] != int(self.config['match_seed'])
            or (
                conditions['startup_timeout'],
                conditions['command_timeout'],
                conditions['genmove_timeout'],
            )
            != (LIMITS['startup'], LIMITS['routine'], LIMITS['genmove'])
            or conditions['budget_config_hashes'] != expected_config_hashes
            or conditions['budget_policy']
            != ('descriptive' if self.smoke else 'baseline-asymmetric')
            or report['population']['selected_case_ids'] != [job['case_id']]
            or [game['leg'] for game in report['games']] != [0, 1]
            or {game['case_id'] for game in report['games']} != {job['case_id']}
            or {game['colors']['B'] for game in report['games']} != {'A', 'B'}
            or len({tuple(sorted(game['seeds'].items())) for game in report['games']}) != 1
        ):
            raise ValueError(f'candidate_b_attempt_input_mismatch:{attempt}')
        inspection = contracts.inspect_evaluation(report)
        if self.smoke:
            eligible, reason = _report_eligible(
                cast(Raw, report), read(attempt / 'environment.json')
            )
        else:
            eligible, reason = analysis.statistical_eligibility(report)
        environment_record = read(attempt / 'environment.json')
        return {
            'attempt': attempt.name,
            'path': str(attempt),
            'report': cast(Raw, report),
            'inspection': inspection,
            'environment': environment_record,
            'wall_s': float(read(attempt / 'elapsed.json')['wall_s']),
            'eligible': eligible and _report_eligible(cast(Raw, report), environment_record)[0],
            'formal_reason': reason,
        }

    def _completed_attempt(self, root: Path, job: Raw) -> Raw | None:
        markers = sorted(root.glob(f'{job["key"]}/*/complete.json')) if root.exists() else []
        if not markers:
            return None
        if len(markers) != 1:
            raise ValueError(f'candidate_b_duplicate_attempts:{root}')
        return self._verify_attempt(markers[0].parent, job)

    def _incomplete_objective_cause(self, root: Path, job: Raw) -> str | None:
        """未完attemptは客観的環境記録がある場合だけ1回の再実行候補とする。"""
        folders = list(root.glob(f'{job["key"]}/*')) if root.exists() else []
        for folder in folders:
            if not folder.is_dir() or (folder / 'complete.json').exists():
                continue
            error_path, env_path, report_path = (
                folder / 'error.json',
                folder / 'environment.json',
                folder / 'report.json',
            )
            if not error_path.is_file() or not env_path.is_file():
                raise ValueError(f'unresolved_incomplete_attempt_requires_review:{folder}')
            error = read(error_path).get('error', '')
            env_record = read(env_path)
            if 'battery_at_or_below_threshold' in error:
                return 'verified_low_battery_safety_stop'
            if report_path.is_file():
                report = read(report_path)
                cause = _retry_cause(env_record, report)
                if cause:
                    return cause
            if env_record.get('stop_reason') == 'battery_at_or_below_threshold':
                return 'verified_low_battery_safety_stop'
            raise ValueError(f'incomplete_attempt_is_not_retryable:{folder}')
        return None

    def _pair_resolution(self, job: Raw) -> Raw:
        """保存されたattempt列と最初の適格attemptをfresh検証する。"""
        path = self.pairs / job['key'] / 'pair_resolution.json'
        return read(path) if path.is_file() else {}

    def _verify_resolution(self, job: Raw) -> Raw | None:
        """attempt全列を検証し、最初の適格attemptだけを選択しているか確認する。"""
        resolution = self._pair_resolution(job)
        if not resolution:
            return None
        if resolution.get('pair') != job['key'] or resolution.get('case_id') != job['case_id']:
            raise ValueError(f'candidate_b_pair_resolution_identity_mismatch:{job["key"]}')
        history = resolution.get('attempts')
        if not isinstance(history, list) or len(history) > 2:
            raise ValueError(f'candidate_b_retry_history_invalid:{job["key"]}')
        selected_row: Raw | None = None
        first_attempt_retryable = False
        second_attempt_present = False
        for attempt_index in range(2):
            root = self.pairs / job['key'] / f'attempt-{attempt_index}'
            markers = list(root.glob(f'{job["key"]}/*/complete.json')) if root.exists() else []
            incomplete = (
                [
                    folder
                    for folder in root.glob(f'{job["key"]}/*')
                    if folder.is_dir() and not (folder / 'complete.json').is_file()
                ]
                if root.exists()
                else []
            )
            entries = [
                item
                for item in history
                if isinstance(item, dict) and item.get('attempt_index') == attempt_index
            ]
            if len(markers) > 1 or len(incomplete) > 1 or len(entries) > 1:
                raise ValueError(f'candidate_b_attempt_cardinality_invalid:{job["key"]}')
            has_evidence = bool(markers or incomplete)
            if entries and not has_evidence:
                raise ValueError(f'candidate_b_attempt_record_without_evidence:{job["key"]}')
            if attempt_index == 1 and has_evidence:
                second_attempt_present = True
                if not first_attempt_retryable:
                    raise ValueError(
                        f'candidate_b_retry_without_objective_environment_cause:{job["key"]}'
                    )
            if markers:
                if incomplete or len(entries) != 1:
                    raise ValueError(f'candidate_b_attempt_history_mismatch:{job["key"]}')
                row = self._verify_attempt(markers[0].parent, job)
                history_item = entries[0]
                if history_item.get('report_sha256') != sha(
                    markers[0].parent / 'report.json'
                ) or history_item.get('environment_sha256') != sha(
                    markers[0].parent / 'environment.json'
                ):
                    raise ValueError(f'candidate_b_attempt_resolution_hash_mismatch:{job["key"]}')
                if row['eligible']:
                    if history_item.get('status') != 'eligible' or selected_row is not None:
                        raise ValueError(
                            f'candidate_b_first_eligible_attempt_rule_failed:{job["key"]}'
                        )
                    selected_row = row
                else:
                    report = cast(Raw, row['report'])
                    cause = _retry_cause(cast(Raw, row['environment']), report)
                    if attempt_index == 0:
                        first_attempt_retryable = cause is not None
                    expected_status = 'environment_ineligible' if cause else 'diagnostic_final'
                    if (
                        history_item.get('status') != expected_status
                        or history_item.get('retry_cause') != cause
                    ):
                        raise ValueError(
                            f'candidate_b_nonselected_attempt_rule_failed:{job["key"]}'
                        )
            elif incomplete:
                if len(entries) != 1:
                    raise ValueError(f'candidate_b_incomplete_attempt_unrecorded:{job["key"]}')
                cause = self._incomplete_objective_cause(root, job)
                if (
                    attempt_index != 0
                    or cause is None
                    or entries[0].get('status') != 'incomplete_environment_retry'
                    or entries[0].get('retry_cause') != cause
                ):
                    raise ValueError(f'candidate_b_incomplete_attempt_not_retryable:{job["key"]}')
                if attempt_index == 0:
                    first_attempt_retryable = True
        status = resolution.get('status')
        selected = resolution.get('selected_attempt')
        if selected_row is not None:
            if status != 'eligible_final' or selected != selected_row['attempt']:
                raise ValueError(f'candidate_b_selected_attempt_not_first_eligible:{job["key"]}')
            return selected_row
        if status == 'eligible_final' or selected is not None:
            raise ValueError(f'candidate_b_resolution_selects_missing_attempt:{job["key"]}')
        if status == 'retry_limit_reached' and not second_attempt_present:
            raise ValueError(f'candidate_b_retry_limit_without_second_attempt:{job["key"]}')
        if first_attempt_retryable and not second_attempt_present and status != 'retry_pending':
            raise ValueError(f'candidate_b_retryable_attempt_left_unresolved:{job["key"]}')
        if status == 'retry_pending' and not first_attempt_retryable:
            raise ValueError(f'candidate_b_retry_pending_without_objective_cause:{job["key"]}')
        if status not in ('diagnostic_final', 'retry_limit_reached', 'retry_pending'):
            raise ValueError(f'candidate_b_resolution_status_invalid:{job["key"]}')
        return None

    def _set_resolution(
        self, job: Raw, attempts: list[Raw], status: str, selected: str | None, reason: str | None
    ) -> None:
        """pairの採点状態と原証拠inventoryを原子的に保存する。"""
        pair = self.pairs / job['key']
        replace_json(
            pair / 'pair_resolution.json',
            {
                'format_version': 1,
                'pair': job['key'],
                'case_id': job['case_id'],
                'status': status,
                'retry_limit': 1,
                'attempts': attempts,
                'selected_attempt': selected,
                'reason': reason,
            },
        )

    def _run_one(self, job: Raw) -> None:
        """一序盤ずつ順序実行し、登録した環境原因だけ一度再取得する。"""
        existing = self._pair_resolution(job)
        if existing.get('status') in ('eligible_final', 'diagnostic_final', 'retry_limit_reached'):
            return
        pair = self.pairs / job['key']
        pair.mkdir(parents=True, exist_ok=True)
        history = list(existing.get('attempts', []))
        if self.pause_file.exists():
            raise environment.EnvironmentStop('operator_pause_at_pair_boundary')
        if environment.stop_reason(environment.read_power(), POWER):
            raise environment.EnvironmentStop('battery_or_power_safety_stop')
        retry_cause = None
        chosen: str | None = None
        for attempt_index in range(2):
            attempt_root = pair / f'attempt-{attempt_index}'
            incomplete_cause = self._incomplete_objective_cause(attempt_root, job)
            if incomplete_cause:
                history.append(
                    {
                        'attempt_index': attempt_index,
                        'status': 'incomplete_environment_retry',
                        'retry_cause': incomplete_cause,
                    }
                )
                retry_cause = incomplete_cause
                if attempt_index >= 1:
                    self._set_resolution(job, history, 'retry_limit_reached', None, retry_cause)
                    return
                attempt_index = 1
                attempt_root = pair / 'attempt-1'
            task = {job['key']: job}
            plan_inputs = {
                'registration_sha256': sha(self.registration),
                'job': {
                    key: value
                    for key, value in job.items()
                    if key not in ('entry', 'population_path')
                },
                'attempt_index': attempt_index,
                'config_sha256': self.config_sha,
            }
            resume_this = attempt_root.exists()
            if resume_this and not (attempt_root / 'schedule.json').is_file():
                raise ValueError(f'partial_attempt_root_requires_review:{attempt_root}')
            result = development_pairs.run_pairs(
                attempt_root,
                task,
                plan_inputs,
                lambda attempt, _task: self._attempt_collect(attempt, job),
                lambda attempt, _task: self._verify_attempt(attempt, job),
                workers=1,
                resume=resume_this,
                environment=POWER,
            )
            if len(result) != 1:
                raise ValueError('candidate_b_pair_runner_result_count_mismatch')
            row = self._completed_attempt(attempt_root, job)
            if row is None:
                raise ValueError('candidate_b_completed_attempt_missing')
            if not self.smoke:
                _require_trace_after_complete_pair(cast(Raw, row['report']))
            if row.get('eligible'):
                resolution_attempt = {
                    'attempt_index': attempt_index,
                    'status': 'eligible',
                    'report_sha256': sha(
                        attempt_root / job['key'] / row['attempt'] / 'report.json'
                    ),
                    'environment_sha256': sha(
                        attempt_root / job['key'] / row['attempt'] / 'environment.json'
                    ),
                }
                history.append(resolution_attempt)
                chosen = str(row['attempt'])
                self._set_resolution(job, history, 'eligible_final', chosen, None)
                return
            environment_record = cast(Raw, row.get('environment', {}))
            report = cast(Raw, row.get('report', {}))
            cause = _retry_cause(environment_record, report)
            history.append(
                {
                    'attempt_index': attempt_index,
                    'status': 'environment_ineligible' if cause else 'diagnostic_final',
                    'retry_cause': cause,
                    'report_sha256': sha(
                        attempt_root / job['key'] / row['attempt'] / 'report.json'
                    ),
                    'environment_sha256': sha(
                        attempt_root / job['key'] / row['attempt'] / 'environment.json'
                    ),
                }
            )
            if cause is None:
                self._set_resolution(job, history, 'diagnostic_final', None, 'not_retryable')
                return
            retry_cause = cause
            if attempt_index == 1:
                self._set_resolution(job, history, 'retry_limit_reached', None, retry_cause)
                return
        self._set_resolution(job, history, 'retry_limit_reached', chosen, retry_cause)

    def run(self, *, resume: bool = False) -> Raw:
        """sleep hold内でpair境界停止を守り、1 workerで登録順に進める。"""
        self._quality_evidence(required=True)
        self._register(resume=resume)
        guard = environment.Environment(
            self.output, POWER, stage='candidate-b-smoke' if self.smoke else 'candidate-b'
        )
        try:
            with development_pairs._lease(self.output / 'campaign.lock'), guard.hold():
                if resume and self.pause_file.exists():
                    self.pause_file.unlink()
                for job in self.jobs.values():
                    self._run_one(job)
                    if self.pause_file.exists():
                        raise environment.EnvironmentStop('operator_pause_at_pair_boundary')
        except environment.EnvironmentStop as error:
            replace_json(self.output / f'stop-{uuid4().hex[:10]}.json', {'reason': str(error)})
            return {'status': 'stopped_safely', 'reason': str(error), **self.status()}
        return self.status()

    def status(self) -> Raw:
        """pair resolutionを原ファイルから数え、資格判定と区別して示す。"""
        resolutions = {}
        for key in self.jobs:
            path = self.pairs / key / 'pair_resolution.json'
            if path.is_file():
                resolutions[key] = read(path)
        complete = sum(value.get('status') == 'eligible_final' for value in resolutions.values())
        return {
            'experiment': self.experiment,
            'campaign': str(self.output),
            'registered': self.registration.is_file(),
            'planned_pairs': len(self.jobs),
            'planned_games': len(self.jobs) * 2,
            'eligible_pairs': complete,
            'next_pair': next(
                (
                    key
                    for key in self.jobs
                    if key not in resolutions
                    or resolutions[key].get('status')
                    not in ('eligible_final', 'diagnostic_final', 'retry_limit_reached')
                ),
                None,
            ),
            'pause_requested': self.pause_file.exists(),
            'pair_resolution': resolutions,
        }

    def pause(self) -> Raw:
        """実行中の現在pairが完了した境界で停止する要求を保存する。"""
        if not self.registration.is_file():
            raise ValueError('candidate_b_campaign_not_started')
        replace_json(
            self.pause_file,
            {'request': 'stop after current pair', 'time': datetime.now(UTC).isoformat()},
        )
        return self.status()

    def verify(self) -> Raw:
        """全attemptをinventory・schema5・refereeから再検証し、資格を新規判定する。"""
        if not self.registration.is_file():
            raise ValueError('candidate_b_campaign_not_started')
        if read(self.registration).get('inputs') != self.inputs():
            raise ValueError('candidate_b_registered_inputs_changed')
        if self.smoke:
            job = next(iter(self.jobs.values()))
            resolution = self._pair_resolution(job)
            if resolution.get('status') != 'eligible_final':
                return {
                    'status': 'smoke_failed_or_incomplete',
                    'qualified': False,
                    'resolution': resolution,
                    'independent_evaluation_authorized': False,
                }
            row = self._verify_resolution(job)
            if row is None:
                raise ValueError('candidate_b_smoke_attempt_missing')
            return {
                'status': 'smoke_passed' if row['eligible'] else 'smoke_failed',
                'qualified': False,
                'independent_evaluation_authorized': False,
                'case_id': job['case_id'],
                'report_sha256': sha(Path(str(row['path'])) / 'report.json'),
            }
        rows: list[Raw] = []
        selected_ids = [entry['case_id'] for entry in self.entries]
        for job in self.jobs.values():
            row = self._verify_resolution(job)
            if row is not None:
                rows.append(row)
        if len(rows) != len(self.jobs):
            return {
                'status': 'incomplete',
                'qualified': False,
                'verified_pairs': len(rows),
                'planned_pairs': len(self.jobs),
                'pair_resolutions': {
                    job['key']: self._pair_resolution(job).get('status', 'missing')
                    for job in self.jobs.values()
                },
                'reasons': ['all_registered_pairs_and_games_required'],
            }
        reports = [cast(Raw, row['report']) for row in rows]
        inspected_games = []
        axes: list[Raw] = []
        for report in reports:
            inspection = contracts.inspect_evaluation(cast('_SourceReport', report))
            axes.append(
                {
                    key: inspection[key]['status']
                    for key in (
                        'population',
                        'selection',
                        'coverage',
                        'gameplay',
                        'budget',
                        'timing',
                        'metrics',
                        'source_consistency',
                    )
                }
            )
            if inspection['decoded']['source_schema'] != 5 or inspection['status'] != 'verified':
                return {
                    'status': 'ineligible',
                    'qualified': False,
                    'reason': 'schema5_or_full_axis_verification_failed',
                    'axes': axes,
                }
            eligible, reason = analysis.statistical_eligibility(cast('_SourceReport', report))
            if not eligible:
                return {'status': 'ineligible', 'qualified': False, 'reason': reason, 'axes': axes}
            games = inspection['derived']['games']
            inspected_games.extend(cast(list[Raw], list(games)))
        stats = statistics.estimate_pair_scores_bootstrap(
            inspected_games,
            int(self.config['openings']['eligible_population_size']),
            confidence=0.95,
            seed=int(self.config['bootstrap_seed']),
            replicates=20_000,
            expected_pair_count=len(self.jobs),
            expected_case_ids=selected_ids,
        )
        if stats['status'] != 'computed':
            return {
                'status': 'ineligible',
                'qualified': False,
                'reason': stats.get('reason'),
                'statistics': stats,
            }
        if type(stats.get('point_rate')) not in (int, float) or type(
            stats.get('mean_margin')
        ) not in (int, float):
            return {
                'status': 'ineligible',
                'qualified': False,
                'reason': 'aggregate_point_estimates_unavailable',
                'statistics': stats,
            }
        safety_faults = []
        for row in rows:
            env_record = cast(Raw, row['environment'])
            blockers = set(env_record.get('blockers', [])) - {'cpu_unstable'}
            if blockers:
                safety_faults.append({'attempt': row['attempt'], 'blockers': sorted(blockers)})
        score = cast(float, stats['point_rate'])
        margin = cast(float, stats['mean_margin'])
        score_interval = cast(Raw, stats['interval'])
        margin_interval = cast(Raw, stats['margin_interval'])
        criterion = (
            score >= 0.55
            and score_interval['lower'] > 0.5
            and margin > 0
            and margin_interval['lower'] > 0
        )
        qualified = criterion and not safety_faults and len(inspected_games) == 100
        result: Raw = {
            'format_version': 1,
            'experiment': self.experiment,
            'profile': 'confirmatory-time',
            'source_schema': 5,
            'status': 'qualified_for_independent_evaluation' if qualified else 'not_qualified',
            'qualified': qualified,
            'decision': 'undetermined',
            'criterion': {
                'score_rate_at_least_0_55': score >= 0.55,
                'score_interval_lower_above_0_5': score_interval['lower'] > 0.5,
                'mean_margin_positive': margin > 0,
                'margin_interval_lower_above_0': margin_interval['lower'] > 0,
                'all_schema5_reports_fully_verified': True,
                'protocol_and_budget_verified': all(
                    all(v == 'verified' for v in axis.values()) for axis in axes
                ),
                'all_pairs_and_games_present': len(rows) == len(self.jobs)
                and len(inspected_games) == 100,
                'environment_safe': not safety_faults,
            },
            'statistics': stats,
            'diagnostics': _diagnostics(rows),
            'recorded_pair_acquisition_seconds': sum(float(row['wall_s']) for row in rows),
            'verified_pair_count': len(rows),
            'verified_game_count': len(inspected_games),
            'axis_statuses': axes,
            'environment_faults': safety_faults,
            'candidate_a_a2_not_combined': True,
            'source_reports': [],
        }
        source_reports = []
        for job in self.jobs.values():
            resolution = self._pair_resolution(job)
            selected_record = next(
                (
                    item
                    for item in resolution.get('attempts', [])
                    if item.get('status') == 'eligible' and item.get('attempt_index') in (0, 1)
                ),
                None,
            )
            if selected_record is None:
                raise ValueError(f'candidate_b_selected_attempt_record_missing:{job["key"]}')
            path = (
                self.pairs
                / job['key']
                / f'attempt-{selected_record["attempt_index"]}'
                / job['key']
                / str(resolution['selected_attempt'])
                / 'report.json'
            )
            source_reports.append(
                {
                    'case_id': job['case_id'],
                    'attempt_index': selected_record['attempt_index'],
                    'attempt': resolution['selected_attempt'],
                    'report_sha256': sha(path),
                }
            )
        result['source_reports'] = source_reports
        replace_json(self.output / 'analysis.json', result)
        return result

    def analyze(self) -> Raw:
        """原証拠のみから資格・50 pair bootstrapを再構築する。"""
        return self.verify()


def setup_population(entry: _OpeningEntry, population_path: Path) -> _Population:
    """登録母集団のgenerator metadataを保ち、1序盤のhashを再計算する。"""
    population = openings.load_population(population_path)
    if entry not in population['entries']:
        raise ValueError('opening_not_in_registered_source_population')
    subset = cast('_Population', dict(population))
    subset['entries'] = [entry]
    subset['population_size'] = 1
    subset.pop('population_hash', None)
    subset['population_hash'] = openings.digest(openings._population_content(subset))
    return openings.validate_population(subset)


def main() -> int:
    """PowerShell用Candidate-B plan/run/status/pause/resume/analyze/verify CLI。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=CONFIG)
    parser.add_argument('--smoke', action='store_true')
    parser.add_argument(
        '--quality-report',
        type=Path,
        help='Research Fullのevaluation_results/quality-* directory（run/resume必須）',
    )
    parser.add_argument(
        'command', choices=('plan', 'run', 'status', 'pause', 'resume', 'analyze', 'verify')
    )
    args = parser.parse_args()
    try:
        campaign = Campaign(args.config, smoke=args.smoke, quality_report=args.quality_report)
        if args.command == 'plan':
            result = campaign.plan()
        elif args.command == 'status':
            result = campaign.status()
        elif args.command == 'pause':
            result = campaign.pause()
        elif args.command == 'run':
            result = campaign.run(resume=False)
        elif args.command == 'resume':
            result = campaign.run(resume=True)
        elif args.command == 'analyze':
            result = campaign.analyze()
        else:
            result = campaign.verify()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError) as error:
        print(f'{type(error).__name__}: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
