"""Ordering-3の6.5秒同条件・先後交換ペア対局を取得し、再開・集計する。"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import statistics
import subprocess
import sys
import tempfile
from time import perf_counter, sleep
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

from harness import contracts, evaluate, openings, protocol, referee
from tools import development_pairs, experiment_environment as environment
from tools.manual_b_backend import Raw, read, sha
from tools.phase7_longrun_os import (
    Busy,
    child,
    identity,
    lease,
    replace_json,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'configs/ordering_3/20261216-01.json'
POWER = environment.PowerPolicy(battery_stop_percent=20, require_ac=True)
LIMITS = {'startup': 5, 'routine': 1, 'genmove': 10}
INTERNAL_LIMIT_NS = 6_500_000_000
TARGET_NS = 7_000_000_000
CPU_RATIO = 1.20
QUALITY_STEPS = ('lint', 'format', 'typing', 'pytest', 'smoke', 'snapshot', 'evidence')
# 起動期限は初回登録の5秒を維持する。劣化は期限延長ではなく、pair前の
# 起動canaryと絶対CPU校正で検出して停止する。閾値は20261216-03の実測
# （正常時CPU中央値18〜31ms、劣化時59〜132ms、正常起動0.33〜2.68秒、
# 異常起動4.5〜5.4秒）に基づく。
CANARY_DEFAULTS = {
    'startup_cap_s': 3.0,
    'cpu_cap_s': 0.050,
    'reference_factor': 2.0,
    'retries': 3,
    'retry_wait_s': 30.0,
}
VARIANTS = ('static', 'killer', 'killer-history', 'adap-int-ekh-m1', 'adap-d3-ekh-m1')
EXPECTED_NAMES = {
    'static': '静的順序',
    'killer': 'Killer',
    'killer-history': 'Killer+History',
    'adap-int-ekh-m1': '適応・内部ノード限定 EKH M1',
    'adap-d3-ekh-m1': '適応・残り深度3以上 EKH M1',
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _file_hash(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _write_new_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def _source_manifest() -> dict[str, str]:
    """実行対象のコードとプレイヤー実行時資産を列挙し、実バイトを固定する。"""
    files = [
        *sorted((ROOT / 'harness').glob('*.py')),
        *sorted((ROOT / 'reversi_player').glob('*.py')),
        *sorted((ROOT / 'reversi_player').glob('*.json')),
        ROOT / 'tools/__init__.py',
        ROOT / 'tools/ordering_3.py',
        ROOT / 'tools/development_pairs.py',
        ROOT / 'tools/experiment_environment.py',
        ROOT / 'tools/manual_b_backend.py',
        ROOT / 'tools/phase7_longrun_os.py',
        ROOT / 'baselines/manual_mt_v1/manifest.json',
        ROOT / 'baselines/manual_mt_v1/response_config.json',
    ]
    return {path.relative_to(ROOT).as_posix(): _file_hash(path) for path in files}


def _runtime_files() -> list[Path]:
    return [
        *sorted((ROOT / 'reversi_player').glob('*.py')),
        *sorted((ROOT / 'reversi_player').glob('*.json')),
    ]


def _git(*arguments: str) -> str:
    return subprocess.check_output(
        ['git', *arguments], cwd=ROOT, text=True, encoding='utf-8'
    ).strip()


def _load(path: Path) -> Raw:
    return read(path)


def _validate_variant(value: object) -> str:
    if value not in VARIANTS:
        raise ValueError(f'unknown move ordering: {value!r}')
    return value


def _validate_canary(value: object) -> Raw:
    """事前登録した性能安全域と完全一致するcanary条件だけを受け付ける。"""
    if not isinstance(value, dict) or set(value) != set(CANARY_DEFAULTS):
        raise ValueError('canary fields differ from the preregistered set')
    canary = cast(Raw, value)
    for key, expected in CANARY_DEFAULTS.items():
        if canary.get(key) != expected:
            raise ValueError(
                f'canary condition differs from the preregistered safety envelope: {key}'
            )
    return canary


def _validate_config(value: object, mode: str) -> Raw:
    if not isinstance(value, dict):
        raise ValueError('config must be an object')
    config = cast(Raw, value)
    experiment = config.get('smoke_experiment') if mode == 'smoke' else config.get('experiment')
    if (
        config.get('format_version') != 1
        or config.get('kind') != 'ordering-game-development'
        or not isinstance(experiment, str)
        or re.fullmatch(r'[0-9]{8}-[0-9]{2}', experiment) is None
        or config.get('status') != 'preregistered'
    ):
        raise ValueError('invalid preregistration config')
    if config.get('workers') != 1:
        raise ValueError('exactly one worker is required')
    fixed = config.get('fixed')
    if not isinstance(fixed, dict):
        raise ValueError('fixed conditions are required')
    if (
        fixed.get('evaluation') != 'manual-mobility'
        or fixed.get('weights') != [100, 32, 5, -6, 25, -35, -12, 0]
        or fixed.get('board_backend') != 'bitboard'
        or fixed.get('algorithm') != 'Alpha-Beta'
        or fixed.get('tt_capacity') != 0
        or fixed.get('internal_limit_ns') != INTERNAL_LIMIT_NS
        or fixed.get('target_ns') != TARGET_NS
        or fixed.get('external_genmove_s') != LIMITS['genmove']
        or fixed.get('startup_s') != LIMITS['startup']
        or fixed.get('routine_s') != LIMITS['routine']
        or fixed.get('depth_policy') != 'time-priority iterative deepening'
    ):
        raise ValueError('fixed conditions differ from the preregistered baseline')
    variants = config.get('variants')
    if not isinstance(variants, list) or tuple(variants) != VARIANTS:
        raise ValueError('variant list differs from the preregistered set')
    matchups = config.get('matchups')
    if not isinstance(matchups, list) or len(matchups) != 5:
        raise ValueError('five matchups are required')
    keys: set[str] = set()
    for item in matchups:
        if not isinstance(item, dict):
            raise ValueError('matchup must be an object')
        key, left, right = item.get('key'), item.get('a'), item.get('b')
        if not isinstance(key, str) or re.fullmatch(r's[1-5]', key) is None or key in keys:
            raise ValueError('invalid matchup key')
        keys.add(key)
        _validate_variant(left)
        _validate_variant(right)
        if left == right:
            raise ValueError('matchup sides must differ')
    if config.get('pairs_per_matchup') != 12:
        raise ValueError('twelve pairs per matchup are preregistered')
    seeds = config.get('seeds')
    if not isinstance(seeds, dict) or any(
        type(seeds.get(name)) is not int for name in ('match', 'harness_selection', 'bootstrap')
    ):
        raise ValueError('fixed seeds are required')
    if config.get('source_manifest') != _source_manifest():
        raise ValueError('source manifest changed after preregistration')
    quality = config.get('quality')
    if quality is not None:
        if (
            not isinstance(quality, dict)
            or set(quality) != {'report'}
            or not isinstance(quality.get('report'), str)
        ):
            raise ValueError('quality gate reference is invalid')
    if config.get('canary') is not None:
        _validate_canary(config['canary'])
    return config


def _quality_evidence(config: Raw, *, root: Path = ROOT) -> Raw:
    """品質FullのPASSと、現在のsource bytesとの一致を検証して証拠を返す。"""
    spec = config.get('quality')
    if not isinstance(spec, dict) or not isinstance(spec.get('report'), str):
        raise ValueError('quality gate evidence is required')
    evidence_root = (root / 'evaluation_results').resolve()
    report_dir = (root / spec['report']).resolve()
    if report_dir.parent != evidence_root or not report_dir.name.startswith('quality-'):
        raise ValueError('quality report must be a quality-* directory under evaluation_results')
    report_path = report_dir / 'quality.json'
    if not report_path.is_file():
        raise ValueError(f'quality report is missing: {report_path}')
    report = _load(report_path)
    if report.get('report_kind') != 'quality_gate' or report.get('passed') is not True:
        raise ValueError('quality gate did not pass')
    if report.get('model_errors') != []:
        raise ValueError('quality model inspection reported errors')
    planned = report.get('planned_steps')
    steps = report.get('steps')
    if not isinstance(planned, list) or not isinstance(steps, list):
        raise ValueError('quality report steps are missing')
    names = [step.get('name') for step in steps if isinstance(step, dict)]
    if names != planned or not set(QUALITY_STEPS).issubset(planned):
        raise ValueError('quality report steps are incomplete')
    failed = [
        step.get('name')
        for step in steps
        if step.get('passed') is not True or step.get('exit_code') != 0 or step.get('error')
    ]
    if failed:
        raise ValueError(f'quality steps did not pass: {failed}')
    hashes = report.get('source_hashes')
    end = report.get('source_hashes_end')
    if not isinstance(hashes, dict) or not hashes or hashes != end:
        raise ValueError('quality source fingerprints are inconsistent')
    mismatched: list[str] = []
    for relative, digest in hashes.items():
        path = Path(relative)
        if (
            path.is_absolute()
            or '..' in path.parts
            or not isinstance(digest, str)
            or not (root / path).is_file()
            or sha(root / path) != digest
        ):
            mismatched.append(str(relative))
    if mismatched:
        raise ValueError(
            'quality gate covers different source bytes: ' + ', '.join(sorted(mismatched)[:5])
        )
    return {
        'report': report_dir.relative_to(root.resolve()).as_posix(),
        'report_sha256': sha(report_path),
        'run': report_dir.name,
        'planned_steps': planned,
        'source_files': len(hashes),
    }


def _canary_limits(config: Raw) -> Raw:
    """本番設定から事前登録済みのcanary条件を取り出す。"""
    value = config.get('canary')
    if value is None:
        raise ValueError('canary conditions are required for a production run')
    return _validate_canary(value)


def _canary_sample(work: Path, runtime: Path, variant: str = 'static') -> Raw:
    """実wrapperを起動してname応答までを測り、同じプロセスでCPU校正も取る。"""
    work.mkdir(parents=True, exist_ok=True)
    runtime = Path(runtime).resolve()
    wrapper = _write_wrapper(work, variant, 'A', runtime)
    started = perf_counter()
    player: protocol.Player | None = None
    error: str | None = None
    try:
        player = protocol.Player(
            wrapper,
            startup_timeout=LIMITS['startup'],
            command_timeout=LIMITS['routine'],
            genmove_timeout=LIMITS['genmove'],
        )
        assert player.startup_seconds is not None
        startup = float(player.startup_seconds)
    except Exception as failure:
        startup = perf_counter() - started
        error = repr(failure)
    finally:
        if player is not None:
            try:
                player.finish()
            except Exception:
                pass
    samples = environment._cpu_probe()
    return {
        'startup_s': startup,
        'cpu_median_s': statistics.median(samples) / 1e9,
        'cpu_samples_s': [value / 1e9 for value in samples],
        'error': error,
        'at': _now(),
    }


def _canary_faults(sample: Raw, reference: Raw | None, canary: Raw) -> list[str]:
    """canary試料が起動上限・絶対CPU上限・基準比のいずれかに違反するか返す。"""
    faults: list[str] = []
    if sample.get('error') is not None:
        faults.append('startup_error')
    if float(sample['startup_s']) > float(canary['startup_cap_s']):
        faults.append('startup_slow')
    value = float(sample['cpu_median_s'])
    if value > float(canary['cpu_cap_s']):
        faults.append('cpu_slow')
    elif reference is not None:
        baseline = reference.get('median_s')
        if (
            isinstance(baseline, (int, float))
            and baseline > 0
            and value > float(baseline) * float(canary['reference_factor'])
        ):
            faults.append('cpu_slow_relative')
    return faults


def _append_canary(output: Path, record: Raw) -> None:
    """canary試料を1行1件のJSONLへ追記する。標準出力は汚さない。"""
    with (output / 'canary.jsonl').open('a', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n')


def _measure_reference(work: Path, runtime: Path, canary: Raw) -> tuple[Raw, list[Raw]]:
    """良好なcanary試料を3件集め、基準CPU中央値を返す。未達なら停止する。"""
    accepted: list[Raw] = []
    attempts: list[Raw] = []
    for attempt in range(int(canary['retries']) + 1):
        sample = _canary_sample(work, runtime)
        faults = _canary_faults(sample, None, canary)
        attempts.append(
            {**sample, 'purpose': 'reference', 'attempt': attempt + 1, 'faults': faults}
        )
        if not faults:
            accepted.append(sample)
        if len(accepted) >= 3:
            break
        if attempt < int(canary['retries']):
            sleep(float(canary['retry_wait_s']))
    if len(accepted) < 3:
        labels = sorted({fault for record in attempts for fault in record['faults']})
        raise environment.EnvironmentStop(
            'performance_degraded: reference ' + (','.join(labels) or 'insufficient_samples')
        )
    values = [float(sample['cpu_median_s']) for sample in accepted]
    reference = {
        'format_version': 1,
        'created_at': _now(),
        'samples': values,
        'median_s': statistics.median(values),
        'max_startup_s': max(float(sample['startup_s']) for sample in accepted),
    }
    return reference, attempts


def _canary_reference(output: Path, runtime: Path, canary: Raw) -> Raw:
    """実行用の基準値を再利用または確立し、試料を原証拠へ保存する。"""
    path = output / 'canary-reference.json'
    if path.is_file():
        reference = _load(path)
        if (
            reference.get('format_version') != 1
            or not isinstance(reference.get('median_s'), (int, float))
            or reference['median_s'] <= 0
        ):
            raise ValueError('canary reference is corrupt')
        return reference
    reference, attempts = _measure_reference(output / 'canary', runtime, canary)
    for record in attempts:
        _append_canary(output, record)
    replace_json(path, reference)
    return reference


def _performance_gate(output: Path, label: str, runtime: Path, canary: Raw) -> Raw:
    """pair前の起動・CPU検査を実施し、劣化が続く場合はEnvironmentStopにする。"""
    reference = _canary_reference(output, runtime, canary)
    last: list[str] = []
    for attempt in range(int(canary['retries']) + 1):
        sample = _canary_sample(output / 'canary', runtime)
        faults = _canary_faults(sample, reference, canary)
        _append_canary(
            output,
            {
                **sample,
                'purpose': 'pair',
                'pair': label,
                'attempt': attempt + 1,
                'faults': faults,
            },
        )
        if not faults:
            return sample
        last = faults
        if attempt < int(canary['retries']):
            sleep(float(canary['retry_wait_s']))
    raise environment.EnvironmentStop('performance_degraded: ' + ','.join(sorted(set(last))))


def _verify_git(config: Raw) -> str:
    head = _git('rev-parse', 'HEAD')
    target = config.get('target_commit')
    if not isinstance(target, str) or re.fullmatch(r'[0-9a-f]{40}', target) is None:
        raise ValueError('target_commit is not a full git hash')
    subprocess.run(
        ['git', 'merge-base', '--is-ancestor', target, head],
        cwd=ROOT,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    status = _git('status', '--porcelain')
    if status:
        raise ValueError('worktree must be clean for byte preservation')
    return head


def _benchmark(config: Raw) -> tuple[Path, Raw, list[Raw], list[Raw]]:
    opening_config = config.get('openings')
    if not isinstance(opening_config, dict):
        raise ValueError('openings configuration is missing')
    path = ROOT / str(opening_config['benchmark_set'])
    if _file_hash(path) != opening_config['benchmark_set_sha256']:
        raise ValueError('benchmark set bytes changed')
    value = _load(path)
    production = value.get('pools', {}).get('production')
    smoke = value.get('pools', {}).get('smoke')
    if not isinstance(production, list) or len(production) != 12:
        raise ValueError('twelve production openings are required')
    if not isinstance(smoke, list) or len(smoke) != 1:
        raise ValueError('one smoke opening is required')
    for population in [*production, *smoke]:
        validated = openings.validate_population(cast('openings._Population', population))
        if (
            validated['purpose'] != 'development'
            or validated['placements'] != 12
            or validated['population_size'] != 1
            or len(validated['entries']) != 1
        ):
            raise ValueError('only registered 12-placement development openings are allowed')
    return path, value, cast(list[Raw], production), cast(list[Raw], smoke)


def _schedule(config: Raw, pools: list[Raw]) -> list[Raw]:
    matchups = cast(list[Raw], config['matchups'])
    jobs: list[Raw] = []
    for index, pool in enumerate(pools):
        (entry,) = pool['entries']
        order = list(matchups)
        shift = index % len(order)
        for matchup in order[shift:] + order[:shift]:
            key = f'{len(jobs) + 1:02}-{matchup["key"]}'
            jobs.append(
                {
                    'key': key,
                    'matchup': matchup['key'],
                    'a': matchup['a'],
                    'b': matchup['b'],
                    'focus': matchup['a'],
                    'reference': matchup['b'],
                    'opening_index': index,
                    'case_id': entry['case_id'],
                    'orbit_id': entry['orbit_id'],
                }
            )
    if len(jobs) != 60:
        raise ValueError('production schedule must contain sixty pairs')
    return jobs


def _smoke_schedule(config: Raw, pools: list[Raw]) -> list[Raw]:
    matchups = cast(list[Raw], config['matchups'])
    chosen = [item for item in matchups if item['key'] in ('s3', 's4')]
    if len(chosen) != 2:
        raise ValueError('smoke matchups require s3 and s4')
    (entry,) = pools[0]['entries']
    jobs: list[Raw] = []
    for matchup in chosen:
        jobs.append(
            {
                'key': f'{len(jobs) + 1:02}-smoke-{matchup["key"]}',
                'matchup': matchup['key'],
                'a': matchup['a'],
                'b': matchup['b'],
                'focus': matchup['a'],
                'reference': matchup['b'],
                'opening_index': 0,
                'case_id': entry['case_id'],
                'orbit_id': entry['orbit_id'],
            }
        )
    return jobs


def _single_opening(
    population: openings._Population, entry: openings._OpeningEntry
) -> openings._Population:
    result = deepcopy(population)
    result['entries'] = [entry]
    result['population_size'] = 1
    result.pop('population_hash', None)
    result['population_hash'] = openings.digest(openings._population_content(result))
    return openings.validate_population(result)


def _collect_history_ids(audit: Raw, a2: Raw) -> tuple[set[str], set[str]]:
    cases = {
        item
        for key in ('historical_case_ids', 'a1_case_ids')
        for item in audit.get(key, [])
        if isinstance(item, str)
    }
    orbits = {
        item
        for key in ('historical_orbit_ids', 'a1_orbit_ids')
        for item in audit.get(key, [])
        if isinstance(item, str)
    }
    for group in ('production', 'smoke'):
        for population in a2.get('pools', {}).get(group, []):
            for entry in population.get('entries', []):
                if isinstance(entry.get('case_id'), str):
                    cases.add(entry['case_id'])
                if isinstance(entry.get('orbit_id'), str):
                    orbits.add(entry['orbit_id'])
    return cases, orbits


def _generate_openings(arguments: argparse.Namespace) -> int:
    audit_path = arguments.history_audit.resolve()
    a2_path = arguments.a2_config.resolve()
    audit = _load(audit_path)
    a2 = _load(a2_path)
    cases, orbits = _collect_history_ids(audit, a2)
    if len(cases) < 2000 or len(orbits) < 50000:
        raise ValueError('history exclusion sets are unexpectedly small')
    generated = openings.generate_population(
        arguments.population_size,
        arguments.placements,
        arguments.generation_seed,
        purpose='development',
    )
    eligible_entries = [
        entry
        for entry in generated['entries']
        if entry['case_id'] not in cases and entry['orbit_id'] not in orbits
    ]
    if len(eligible_entries) < arguments.production + arguments.smoke:
        raise ValueError('not enough fresh openings after history exclusion')
    eligible = deepcopy(generated)
    eligible['entries'] = eligible_entries
    eligible['population_size'] = len(eligible_entries)
    eligible.pop('population_hash', None)
    eligible['population_hash'] = openings.digest(openings._population_content(eligible))
    openings.validate_population(eligible)
    selected, selection = openings.select_entries(
        eligible,
        arguments.production + arguments.smoke,
        arguments.selection_seed,
    )
    if any(entry['case_id'] in cases for entry in selected) or any(
        entry['orbit_id'] in orbits for entry in selected
    ):
        raise ValueError('selected opening overlaps excluded history')
    pools = {
        'production': [
            _single_opening(eligible, entry) for entry in selected[: arguments.production]
        ],
        'smoke': [
            _single_opening(eligible, entry)
            for entry in selected[arguments.production : arguments.production + arguments.smoke]
        ],
    }
    evidence = arguments.evidence.resolve()
    evidence.mkdir(parents=True, exist_ok=False)
    _write_new_json(evidence / 'opening-population.json', generated)
    _write_new_json(evidence / 'opening-eligible-population.json', eligible)
    benchmark = {
        'format_version': 1,
        'experiment': arguments.experiment,
        'generation_seed': arguments.generation_seed,
        'selection_seed': arguments.selection_seed,
        'population_size': arguments.population_size,
        'eligible_population_size': len(eligible_entries),
        'generated_population_sha256': _file_hash(evidence / 'opening-population.json'),
        'generated_population_hash': generated['population_hash'],
        'eligible_population_sha256': _file_hash(evidence / 'opening-eligible-population.json'),
        'eligible_population_hash': eligible['population_hash'],
        'excluded': {
            'historical_cases': len(audit.get('historical_case_ids', [])),
            'historical_orbits': len(audit.get('historical_orbit_ids', [])),
            'a1_cases': len(audit.get('a1_case_ids', [])),
            'a1_orbits': len(audit.get('a1_orbit_ids', [])),
            'a2_cases': len(
                {
                    entry['case_id']
                    for group in ('production', 'smoke')
                    for pop in a2['pools'][group]
                    for entry in pop['entries']
                }
            ),
            'union_cases': len(cases),
            'union_orbits': len(orbits),
        },
        'selection': selection,
        'pools': pools,
    }
    output = arguments.output.resolve()
    _write_new_json(output, benchmark)
    audit_record = {
        'format_version': 1,
        'experiment': arguments.experiment,
        'generated_at': _now(),
        'generation_seed': arguments.generation_seed,
        'selection_seed': arguments.selection_seed,
        'population_size': arguments.population_size,
        'eligible_population_size': len(eligible_entries),
        'generated_population_sha256': benchmark['generated_population_sha256'],
        'generated_population_hash': generated['population_hash'],
        'eligible_population_sha256': benchmark['eligible_population_sha256'],
        'eligible_population_hash': eligible['population_hash'],
        'benchmark_set': str(output.relative_to(ROOT).as_posix()),
        'benchmark_set_sha256': _file_hash(output),
        'history_audit': {
            'path': str(audit_path.relative_to(ROOT).as_posix()),
            'sha256': _file_hash(audit_path),
            'historical_cases': len(audit.get('historical_case_ids', [])),
            'historical_orbits': len(audit.get('historical_orbit_ids', [])),
        },
        'a2_config': {
            'path': str(a2_path.relative_to(ROOT).as_posix()),
            'sha256': _file_hash(a2_path),
        },
        'excluded': benchmark['excluded'],
        'selected': {
            'production': [
                {'case_id': entry['case_id'], 'orbit_id': entry['orbit_id']}
                for pool in pools['production']
                for entry in pool['entries']
            ],
            'smoke': [
                {'case_id': entry['case_id'], 'orbit_id': entry['orbit_id']}
                for pool in pools['smoke']
                for entry in pool['entries']
            ],
        },
        'overlap': {
            'cases': len(cases & {entry['case_id'] for entry in selected}),
            'orbits': len(orbits & {entry['orbit_id'] for entry in selected}),
        },
    }
    _write_new_json(evidence / 'opening-audit.json', audit_record)
    print(
        json.dumps(
            {
                'experiment': arguments.experiment,
                'benchmark_set': str(output),
                'benchmark_set_sha256': audit_record['benchmark_set_sha256'],
                'generated_population_sha256': benchmark['generated_population_sha256'],
                'eligible_population_size': len(eligible_entries),
                'selected': len(selected),
                'overlap': audit_record['overlap'],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _wrapper_text(variant: str, role: str, runtime: Path, attempt: Path) -> str:
    settings = {
        'REVERSI_BOARD_BACKEND': 'bitboard',
        'REVERSI_RESEARCH_DEPTH': 'time',
        'REVERSI_MANUAL_EVALUATION': 'manual-mobility',
        'REVERSI_MOVE_ORDERING': variant,
    }
    return f"""import json, os, runpy, sys
from uuid import uuid4
context = json.loads(os.environ.get('REVERSI_EVAL_TRACE_CONTEXT', '{{}}'))
config_path = os.environ.get('REVERSI_EVAL_CONFIG')
if config_path:
    with open(config_path, encoding='utf-8') as source:
        config = json.load(source)
    if config.get('budget') != {{'kind': 'unknown'}} or config.get('search'):
        raise ValueError('ordering_3_descriptive_profile_required')
for key in tuple(os.environ):
    if key.startswith('REVERSI_'):
        del os.environ[key]
os.environ.update({settings!r})
if context.get('purpose') == 'game' and context.get('player') != {role!r}:
    raise ValueError('ordering_3_role_mismatch')
stem = '-'.join((str(context.get('purpose', 'direct')), str(context.get('leg', 'x')), {role!r}))
os.environ['REVERSI_DEPTH_METRICS'] = {str(attempt)!r} + '/search-' + stem + '-' + uuid4().hex + '.jsonl'
sys.path.insert(0, {str(runtime)!r})
runpy.run_path({str(runtime / 'reversi.py')!r}, run_name='__main__')
"""


def _write_wrapper(attempt: Path, variant: str, role: str, runtime: Path) -> Path:
    path = attempt / f'{role}.py'
    path.write_text(_wrapper_text(variant, role, runtime, attempt), encoding='utf-8', newline='\n')
    return path


def _entry(population: Raw) -> Raw:
    entries = population.get('entries')
    if not isinstance(entries, list) or len(entries) != 1:
        raise ValueError('single-opening population required')
    return cast(Raw, entries[0])


def _commands(game: Raw, role: str, phase: str = 'normal_move') -> list[Raw]:
    player = game['players'][role]
    return [item for item in player['commands'] if item.get('phase') == phase]


def _responses(game: Raw, role: str) -> list[float]:
    return [
        float(command['seconds'])
        for command in game['players'][role]['commands']
        if command['command'].startswith('genmove ') and command.get('seconds') is not None
    ]


def _records(path: Path) -> list[Raw]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def _diagnostic(
    record: Raw,
    board: tuple[str, ...],
    turn: str,
    move: tuple[int, int],
    command: Raw,
    legal: list[tuple[int, int]],
) -> Raw:
    """保存済み探索記録が実通信・実盤面・6.5秒時間優先と整合するか確認する。"""
    recorded_move = record.get('move')
    if recorded_move is None or tuple(recorded_move) != move:
        raise ValueError('diagnostic move differs')
    if record.get('empty_count') != sum(row.count('E') for row in board):
        raise ValueError('diagnostic empty count differs')
    if (
        type(record.get('nodes')) is not int
        or type(record.get('leaves')) is not int
        or record['nodes'] < record['leaves'] < 0
    ):
        raise ValueError('diagnostic node counts are invalid')
    if record['search_end_ns'] - record['search_start_ns'] != record['search_elapsed_ns']:
        raise ValueError('diagnostic elapsed is inconsistent')
    if not 0 <= record['search_elapsed_ns'] <= command['external_response_ns']:
        raise ValueError('diagnostic search exceeds external response')
    if not record['search_start_ns'] <= record['search_end_ns'] <= command['response_read_end_ns']:
        raise ValueError('diagnostic interval is outside the response')
    completed, started = record['completed_depth'], record['max_depth_started']
    if not 0 <= completed <= started:
        raise ValueError('diagnostic depth progression is invalid')
    if started > record['empty_count']:
        raise ValueError('diagnostic depth exceeds remaining placements')
    iterations = record.get('iterations')
    if not isinstance(iterations, list) or len(iterations) != started:
        raise ValueError('diagnostic iteration coverage differs')
    if sum(int(step['nodes']) for step in iterations) != record['nodes']:
        raise ValueError('diagnostic iteration nodes differ')
    if sum(int(step['leaves']) for step in iterations) != record['leaves']:
        raise ValueError('diagnostic iteration leaves differ')
    last = None
    for depth, step in enumerate(iterations, 1):
        if step.get('depth') != depth or type(step.get('elapsed_ns')) is not int:
            raise ValueError('diagnostic iteration order differs')
        if step.get('completed') != (depth <= completed):
            raise ValueError('diagnostic iteration completion differs')
        if step['completed']:
            if step.get('move') is None or step.get('value') is None:
                raise ValueError('completed iteration lacks a value')
            last = step
        elif step.get('move') is not None or step.get('value') is not None:
            raise ValueError('incomplete iteration has a value')
    if last is not None:
        if tuple(last['move']) != move or last['value'] != record['value']:
            raise ValueError('diagnostic final iteration differs')
    else:
        if record.get('value') is not None:
            raise ValueError('fallback move has a value')
        if move != min(legal, key=lambda item: (item[1], item[0])):
            raise ValueError('fallback move is not the deterministic legal move')
    reason = record.get('stop_reason')
    if reason not in (
        'max_depth_completed',
        'new_depth_deadline',
        'time_limit',
        'terminal_depth_completed',
    ):
        raise ValueError('diagnostic stop reason is unsupported')
    if reason == 'time_limit':
        requested = record.get('stop_requested_ns')
        if type(requested) is not int or requested < record['stop_deadline_ns']:
            raise ValueError('time-limit stop is inconsistent')
    deadline = record['stop_deadline_ns'] - record['search_start_ns']
    if deadline > INTERNAL_LIMIT_NS + 10_000_000:
        raise ValueError('search deadline exceeds 6.5 seconds')
    return {
        'external_ns': command['external_response_ns'],
        'deadline_offset_ns': deadline,
        'remaining_ns': record['stop_deadline_ns'] - record['search_end_ns'],
        'over_6_5': record['search_elapsed_ns'] > INTERNAL_LIMIT_NS,
        'over_7': command['external_response_ns'] > TARGET_NS,
    }


def _replay_game(attempt: Path, game: Raw, opening: Raw) -> Raw:
    board = tuple(opening['board'])
    turn = opening['to_move']
    if (
        game.get('case_id') != opening['case_id']
        or tuple(game['opening_start_board']) != board
        or game.get('opening_to_move') != turn
    ):
        raise ValueError('game opening differs from registration')
    roles = ('A', 'B')
    search: dict[str, Any] = {}
    for role in roles:
        paths = sorted(attempt.glob(f'search-game-{game["leg"]}-{role}-*.jsonl'))
        if len(paths) != 1:
            raise ValueError('exactly one search record per leg and role is required')
        search[role] = iter(_records(paths[0]))
    wire = {role: iter(_commands(game, role)) for role in roles}
    moves: list[Raw] = []
    for recorded in game['moves']:
        if recorded['color'] != turn or recorded['player'] != game['colors'][turn]:
            raise ValueError('saved side-to-move evidence differs')
        legal = referee.legal_moves(board, turn)
        other = 'W' if turn == 'B' else 'B'
        if recorded['position'] is None:
            if legal or not referee.legal_moves(board, other):
                raise ValueError('illegal pass')
        else:
            position = tuple(recorded['position'])
            if position not in legal:
                raise ValueError('illegal move in saved game')
            role = recorded['player']
            command = next(wire[role], None)
            if (
                command is None
                or command.get('command') != f'genmove {turn}'
                or command.get('response') != [f'{position[0]} {position[1]}']
            ):
                raise ValueError('saved wire does not match move')
            record = next(search[role], None)
            if record is None:
                raise ValueError('missing search record')
            metrics = _diagnostic(record, board, turn, position, command, legal)
            moves.append(
                {
                    'role': role,
                    'turn': turn,
                    'move': list(position),
                    'empty_count': record['empty_count'],
                    'completed_depth': record['completed_depth'],
                    'max_depth_started': record['max_depth_started'],
                    'nodes': record['nodes'],
                    'leaves': record['leaves'],
                    'search_elapsed_ns': record['search_elapsed_ns'],
                    'stop_reason': record['stop_reason'],
                    **metrics,
                }
            )
            board = referee.apply_move(board, turn, position)
        if tuple(recorded['board']) != board:
            raise ValueError('saved position after move differs')
        turn = other
    if any(next(iterator, None) is not None for iterator in search.values()):
        raise ValueError('unmatched search records')
    if any(next(iterator, None) is not None for iterator in wire.values()):
        raise ValueError('unmatched commands')
    outcome = referee.result(board)
    if outcome == 'NG' or game.get('result') != outcome or tuple(game['final_board']) != board:
        raise ValueError('terminal result differs from referee')
    a_color = next(color for color, role in game['colors'].items() if role == 'A')
    other = 'W' if a_color == 'B' else 'B'
    margin = sum(row.count(a_color) - row.count(other) for row in board)
    point = (1 + (margin > 0) - (margin < 0)) / 2
    if game.get('score_a') != point:
        raise ValueError('saved score differs from terminal board')
    return {
        'leg': game['leg'],
        'a_color': a_color,
        'result': outcome,
        'point': point,
        'margin': margin,
        'moves': moves,
    }


def _pair_result(attempt: Path, job: Raw, config: Raw, population: Raw, config_sha: str) -> Raw:
    record = _load(attempt / 'input.json')
    if (
        record.get('job') != job
        or record.get('config_sha256') != config_sha
        or record.get('opening_sha256') != sha(attempt / 'o.json')
    ):
        raise ValueError('pair input differs from the registration')
    opening = _entry(population)
    if _load(attempt / 'o.json') != population:
        raise ValueError('saved opening differs from the benchmark set')
    report = _load(attempt / 'report.json')
    conditions = report.get('conditions', {})
    if (
        conditions.get('evaluation_profile') != 'descriptive'
        or conditions.get('budget_policy') != 'descriptive'
        or conditions.get('seed') != config['seeds']['match']
        or conditions.get('planned_games') != 2
        or (
            conditions.get('startup_timeout'),
            conditions.get('command_timeout'),
            conditions.get('genmove_timeout'),
        )
        != (LIMITS['startup'], LIMITS['routine'], LIMITS['genmove'])
    ):
        raise ValueError('pair conditions differ from registration')
    if report.get('population', {}).get('selected_case_ids') != [opening['case_id']]:
        raise ValueError('selected opening differs')
    for role in ('A', 'B'):
        wrapper = attempt / f'{role}.py'
        if record['executables'][role]['sha256'] != sha(wrapper) or report['targets'][role][
            'sha256'
        ] != sha(wrapper):
            raise ValueError('pair executable differs')
    inspection = contracts.inspect_evaluation(cast('contracts._SourceReport', report))
    faults: list[str] = list(inspection['integrity_errors'])
    if inspection['gameplay']['status'] != 'verified':
        faults.append('gameplay_not_verified')
    if inspection['coverage']['status'] != 'verified':
        faults.append('coverage_not_verified')
    errors: list[Raw] = []
    legs: list[Raw] = []
    responses: dict[str, list[float]] = {'A': [], 'B': []}
    for game in report['games']:
        if game.get('case_id') != opening['case_id']:
            raise ValueError('game case identity differs')
        for role in ('A', 'B'):
            responses[role].extend(_responses(game, role))
        exits = {
            role: player.get('exit_code')
            for role, player in game['players'].items()
            if player.get('exit_code') not in (0, None)
        }
        if (
            game.get('game_status') != 'complete'
            or game.get('protocol_status') != 'verified'
            or game.get('error')
            or exits
        ):
            errors.append(
                {
                    'leg': game.get('leg'),
                    'game_status': game.get('game_status'),
                    'protocol': game.get('protocol_status'),
                    'error': game.get('error'),
                    'abnormal_exit_codes': exits,
                }
            )
        else:
            legs.append(_replay_game(attempt, game, opening))
    if errors:
        faults.append('game_protocol_or_exit_failure')
    if (
        len(legs) != 2
        or [leg['leg'] for leg in legs] != [0, 1]
        or {leg['a_color'] for leg in legs} != {'B', 'W'}
    ):
        faults.append('complete_color_pair_required')
    over7 = sum(value > TARGET_NS for values in responses.values() for value in values)
    over65 = sum(
        move['search_elapsed_ns'] > INTERNAL_LIMIT_NS for leg in legs for move in leg['moves']
    )
    if over7:
        faults.append('response_over_7s')
    return {
        'status': 'eligible' if not faults else 'diagnostic',
        'faults': faults,
        'errors': errors,
        'job': job,
        'opening': {
            'case_id': opening['case_id'],
            'orbit_id': opening['orbit_id'],
        },
        'legs': legs,
        'responses': responses,
        'over7': over7,
        'over6_5': over65,
        'wall_s': float(_load(attempt / 'elapsed.json')['wall_s']),
        'report_sha256': sha(attempt / 'report.json'),
        'attempt': attempt.name,
    }


def _collect_pair(
    attempt: Path,
    job: Raw,
    *,
    config: Raw,
    config_path: Path,
    pools: list[Raw],
    runtime: Path,
    runtime_files: list[Path],
) -> Raw:
    population = pools[job['opening_index']]
    _write_new_json(attempt / 'o.json', population)
    left = _write_wrapper(attempt, job['a'], 'A', runtime)
    right = _write_wrapper(attempt, job['b'], 'B', runtime)
    _write_new_json(
        attempt / 'input.json',
        {
            'job': job,
            'config_sha256': sha(config_path),
            'opening_sha256': sha(attempt / 'o.json'),
            'executables': {
                'A': {'argv_entry': str(left), 'sha256': sha(left)},
                'B': {'argv_entry': str(right), 'sha256': sha(right)},
            },
            'runtime_files': {
                path.relative_to(ROOT).as_posix(): sha(path) for path in runtime_files
            },
            'argv': sys.orig_argv,
            'started_at': _now(),
        },
    )
    process_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith('REVERSI_') and key != 'PYTHONPATH'
    }
    process_env.update(PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
    started = perf_counter()
    with patch.dict(os.environ, process_env, clear=True):
        report = evaluate.evaluate(
            left,
            right,
            games=2,
            seed=int(config['seeds']['match']),
            selection_seed=int(config['seeds']['harness_selection']),
            startup_timeout=LIMITS['startup'],
            command_timeout=LIMITS['routine'],
            genmove_timeout=LIMITS['genmove'],
            openings_file=attempt / 'o.json',
            assets_a=[*runtime_files, left],
            assets_b=[*runtime_files, right],
            config_a={'format_version': 2, 'budget': {'kind': 'unknown'}, 'search': {}},
            config_b={'format_version': 2, 'budget': {'kind': 'unknown'}, 'search': {}},
            evaluation_profile='descriptive',
            budget_policy='descriptive',
            evidence_dir=attempt / 'r',
        )
    _write_new_json(attempt / 'report.json', report)
    _write_new_json(attempt / 'elapsed.json', {'wall_s': perf_counter() - started})
    checked = _pair_result(attempt, job, config, population, sha(config_path))
    _write_new_json(attempt / 'pair-result.json', checked)
    print(
        f'{job["key"]} {job["a"]}–{job["b"]} {checked["status"]} {checked["wall_s"]:.1f}s',
        flush=True,
    )
    return checked


def _verify_pair(
    attempt: Path,
    job: Raw,
    *,
    config: Raw,
    config_sha: str,
    pools: list[Raw],
) -> Raw:
    population = pools[job['opening_index']]
    checked = _classify_pair_environment(
        attempt, _pair_result(attempt, job, config, population, config_sha)
    )
    saved = _load(attempt / 'pair-result.json')
    if saved != checked:
        raise ValueError('saved pair result differs from re-verification')
    return checked


def _classify_pair_environment(attempt: Path, result: Raw) -> Raw:
    """登録済みAC条件の逸脱を完了ペアのdiagnostic分類へ反映する。"""
    path = attempt / 'environment.json'
    if not path.is_file():
        return result
    observation = _load(path)
    if observation.get('require_ac') is not True:
        return result
    reason = observation.get('stop_reason')
    if reason is None:
        return result
    if not isinstance(reason, str):
        raise ValueError('pair_environment_stop_reason_invalid')
    faults = result.get('faults')
    if not isinstance(faults, list):
        raise ValueError('pair_environment_result_faults_invalid')
    fault = (
        'ac_power_violation' if reason == 'ac_power_required' else (f'environment_stop:{reason}')
    )
    updated = {**result, 'status': 'diagnostic', 'faults': [*faults, fault]}
    return updated


def _finalize_pair_environment(
    attempt: Path, result: Raw, observation: environment.PairObservation
) -> Raw:
    """完了receiptを作る前に環境違反をpair-resultへ記録する。"""
    updated = _classify_pair_environment(attempt, result)
    if updated.get('status') != 'diagnostic':
        raise ValueError('pair_environment_stop_not_classified')
    replace_json(attempt / 'pair-result.json', updated)
    return updated


def _output(config: Raw, mode: str) -> Path:
    experiment = config['smoke_experiment'] if mode == 'smoke' else config['experiment']
    return ROOT / 'evaluation_results/ordering-3' / str(experiment)


def _registration_payload(
    config: Raw,
    config_path: Path,
    mode: str,
    head: str,
    benchmark_path: Path,
    pools: list[Raw],
    jobs: list[Raw],
    quality: Raw,
) -> Raw:
    return {
        'format_version': 1,
        'experiment': config['smoke_experiment'] if mode == 'smoke' else config['experiment'],
        'mode': mode,
        'config_path': config_path.relative_to(ROOT).as_posix(),
        'config_sha256': sha(config_path),
        'target_commit': config['target_commit'],
        'head_commit': head,
        'source_manifest': config['source_manifest'],
        'quality_gate': quality,
        'baseline_manifest_sha256': _file_hash(ROOT / 'baselines/manual_mt_v1/manifest.json'),
        'benchmark_set': benchmark_path.relative_to(ROOT).as_posix(),
        'benchmark_set_sha256': sha(benchmark_path),
        'schedule_sha256': hashlib.sha256(
            json.dumps(jobs, ensure_ascii=False, sort_keys=True).encode('utf-8')
        ).hexdigest(),
        'openings': {
            'production': [_entry(pool)['case_id'] for pool in pools[:12]],
            'smoke': [_entry(pool)['case_id'] for pool in pools[12:]],
        },
        'seeds': config['seeds'],
        'fixed': config['fixed'],
        'python': {
            'version': sys.version,
            'executable': sys.executable,
            'platform': platform.platform(),
            'computer': platform.node(),
        },
        'created_at': _now(),
    }


def _schedule_payload(
    config: Raw, config_path: Path, mode: str, benchmark_path: Path, jobs: list[Raw]
) -> Raw:
    return {
        'format_version': 1,
        'experiment': config['smoke_experiment'] if mode == 'smoke' else config['experiment'],
        'mode': mode,
        'workers': 1,
        'config_sha256': sha(config_path),
        'benchmark_set_sha256': sha(benchmark_path),
        'jobs': jobs,
    }


def _ensure_registration(
    output: Path,
    config: Raw,
    config_path: Path,
    mode: str,
    head: str,
    benchmark_path: Path,
    pools: list[Raw],
    jobs: list[Raw],
    quality: Raw,
    *,
    resume: bool,
) -> Raw:
    payload = _registration_payload(
        config, config_path, mode, head, benchmark_path, pools, jobs, quality
    )
    path = output / 'registration.json'
    schedule = output / 'schedule.json'
    schedule_payload = _schedule_payload(config, config_path, mode, benchmark_path, jobs)
    if resume:
        if not path.is_file() or not schedule.is_file():
            raise ValueError('registration and schedule are required for resume')
        existing = _load(path)
        expected = {key: value for key, value in payload.items() if key != 'created_at'}
        observed = {key: value for key, value in existing.items() if key != 'created_at'}
        if observed != expected:
            raise ValueError('registration differs from the current source or config')
        if _load(schedule) != schedule_payload:
            raise ValueError('schedule differs from the current registration')
        return existing
    output.mkdir(parents=True, exist_ok=True)
    if not resume:
        allowed = {
            'logs',
            'launch.json',
            'launch.lock',
            'run.lock',
            'status.json',
            'pause.request',
        }
        unexpected = sorted(item.name for item in output.iterdir() if item.name not in allowed)
        if unexpected:
            raise ValueError(f'new run output contains unexpected entries: {unexpected}')
    _write_new_json(path, payload)
    _write_new_json(schedule, schedule_payload)
    return payload


def _update_state(output: Path, payload: Raw) -> None:
    replace_json(output / 'run-state.json', {**payload, 'updated_at': _now()})


def _run(
    config_path: Path,
    mode: str,
    *,
    resume: bool,
) -> int:
    config = _validate_config(_load(config_path), mode)
    head = _verify_git(config)
    benchmark_path, _benchmark_value, production_pools, smoke_pools = _benchmark(config)
    pools = smoke_pools if mode == 'smoke' else production_pools
    jobs = _smoke_schedule(config, pools) if mode == 'smoke' else _schedule(config, pools)
    output = _output(config, mode)
    quality = _quality_evidence(config)
    canary = _canary_limits(config)
    output.mkdir(parents=True, exist_ok=True)
    with development_pairs._lease(output / 'run.lock'):
        _ensure_registration(
            output,
            config,
            config_path,
            mode,
            head,
            benchmark_path,
            production_pools + smoke_pools,
            jobs,
            quality,
            resume=resume,
        )
        if resume and (output / 'pause.request').is_file():
            pause = _load(output / 'pause.request')
            replace_json(output / f'pause-ack-{uuid4().hex[:10]}.json', pause)
            (output / 'pause.request').unlink()
        runtime = ROOT / 'reversi_player'
        runtime_files = _runtime_files()
        pairs_root = output / 'pairs'
        pairs_root.mkdir(exist_ok=True)
        completed: list[str] = []
        previous_state = (
            _load(output / 'run-state.json')
            if resume and (output / 'run-state.json').is_file()
            else {}
        )
        started_at = str(previous_state.get('started_at') or _now())
        state: Raw = {
            'experiment': config['smoke_experiment'] if mode == 'smoke' else config['experiment'],
            'mode': mode,
            'status': 'running',
            'pid': os.getpid(),
            'started_at': started_at,
            'current_pair': None,
            'completed_pairs': completed,
            'total_pairs': len(jobs),
            'stop_reason': None,
        }
        _update_state(output, state)

        def collect_attempt(attempt: Path, task: Raw) -> Raw:
            return _collect_pair(
                attempt,
                task,
                config=config,
                config_path=config_path,
                pools=pools,
                runtime=runtime,
                runtime_files=runtime_files,
            )

        def verify_attempt(attempt: Path, task: Raw) -> Raw:
            return _verify_pair(
                attempt,
                task,
                config=config,
                config_sha=sha(config_path),
                pools=pools,
            )

        guard = environment.Environment(output, POWER, stage=mode)
        try:
            with guard.hold():
                for job in jobs:
                    if (output / 'pause.request').is_file():
                        state.update(
                            status='paused', current_pair=None, stop_reason='operator_pause'
                        )
                        _update_state(output, state)
                        replace_json(
                            output / 'pause-ack.json',
                            {'requested_at': _now(), 'completed_pairs': completed},
                        )
                        return 0
                    state.update(current_pair=job['key'])
                    _update_state(output, state)
                    guard.boundary(
                        f'pair:{job["key"]}',
                        stop_requested=lambda: (output / 'pause.request').is_file(),
                    )
                    _performance_gate(output, job['key'], runtime, canary)
                    result = development_pairs._pair(
                        (job['key'], job),
                        root=pairs_root,
                        collect=collect_attempt,
                        verify=verify_attempt,
                        environment=POWER,
                        workers=1,
                        reuse_completed=lambda attempt, value: True,
                        finalize_environment=_finalize_pair_environment,
                    )
                    completed.append(job['key'])
                    state.update(
                        completed_pairs=list(completed),
                        current_pair=None,
                        last_status=result['status'],
                        last_faults=result['faults'],
                    )
                    _update_state(output, state)
        except environment.EnvironmentStop as error:
            reason = str(error)
            current_pair = state.get('current_pair')
            if (
                error.pair_complete
                and isinstance(current_pair, str)
                and current_pair not in completed
            ):
                completed.append(current_pair)
            paused = (
                reason.startswith('user requested')
                or reason.startswith('performance_degraded')
                or reason == 'operator_pause'
            )
            state.update(
                status='paused' if paused else 'stopped',
                current_pair=None,
                stop_reason=reason,
                completed_pairs=list(completed),
            )
            _update_state(output, state)
            replace_json(
                output / ('pause-ack.json' if paused else 'stopped.json'),
                {
                    'reason': reason,
                    'pair': current_pair,
                    'pair_complete': error.pair_complete,
                    'completed_pairs': completed,
                    'at': _now(),
                },
            )
            return 0 if paused else 2
        except BaseException as error:
            reason = repr(error)
            state.update(status='stopped', current_pair=None, stop_reason=reason)
            _update_state(output, state)
            replace_json(
                output / 'stopped.json',
                {'reason': reason, 'completed_pairs': completed, 'at': _now()},
            )
            raise
        state.update(status='completed', current_pair=None, completed_pairs=list(completed))
        _update_state(output, state)
        _write_analysis(output, config, jobs, pools, sha(config_path))
        return 0


def _status(config_path: Path, mode: str, *, as_json: bool) -> int:
    config = _validate_config(_load(config_path), mode)
    output = _output(config, mode)
    if not output.exists():
        print(json.dumps({'experiment': output.name, 'status': 'not_started'}, ensure_ascii=False))
        return 1
    state: Raw = _load(output / 'run-state.json') if (output / 'run-state.json').is_file() else {}
    launch: Raw = _load(output / 'launch.json') if (output / 'launch.json').is_file() else {}
    live = False
    if isinstance(launch.get('pid'), int):
        current = identity(launch['pid'])
        live = current is not None and current.get('created') == launch.get('created')
    pairs_root = output / 'pairs'
    completed: list[Path] = (
        sorted(pairs_root.glob('*/*/complete.json')) if pairs_root.is_dir() else []
    )
    eligible = diagnostic = 0
    for marker in completed:
        result_path = marker.parent / 'pair-result.json'
        if result_path.is_file():
            if _load(result_path).get('status') == 'eligible':
                eligible += 1
            else:
                diagnostic += 1
    scheduled = (
        len(_load(output / 'schedule.json')['jobs'])
        if (output / 'schedule.json').is_file()
        else (1 if mode == 'smoke' else 60)
    )
    average = None
    if completed:
        values = [
            float(_load(marker.parent / 'elapsed.json')['wall_s'])
            for marker in completed
            if (marker.parent / 'elapsed.json').is_file()
        ]
        if values:
            average = sum(values) / len(values)
    remaining = max(0, scheduled - len(completed))
    eta = None if average is None else average * remaining
    registration = (
        _load(output / 'registration.json') if (output / 'registration.json').is_file() else {}
    )
    reference_path = output / 'canary-reference.json'
    reference = _load(reference_path) if reference_path.is_file() else {}
    payload = {
        'experiment': output.name,
        'mode': mode,
        'status': state.get('status', 'unknown'),
        'live': live,
        'pid': launch.get('pid'),
        'started_at': state.get('started_at'),
        'updated_at': state.get('updated_at'),
        'current_pair': state.get('current_pair'),
        'scheduled_pairs': scheduled,
        'completed_pairs': len(completed),
        'eligible_pairs': eligible,
        'diagnostic_pairs': diagnostic,
        'remaining_pairs': remaining,
        'average_pair_seconds': average,
        'eta_seconds': eta,
        'stop_reason': state.get('stop_reason'),
        'log': launch.get('log'),
        'quality_gate': registration.get('quality_gate'),
        'performance_reference_s': reference.get('median_s'),
    }
    replace_json(output / 'status.json', payload)
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            f'{payload["experiment"]} status={payload["status"]} live={live} '
            f'pairs={len(completed)}/{scheduled} eligible={eligible} '
            f'diagnostic={diagnostic} current={payload["current_pair"]} '
            f'eta_s={eta if eta is None else round(eta)}'
        )
    return 0 if live or payload['status'] in ('completed', 'paused') else 2


def _pause(config_path: Path, mode: str) -> int:
    config = _validate_config(_load(config_path), mode)
    output = _output(config, mode)
    launch = _load(output / 'launch.json') if (output / 'launch.json').is_file() else {}
    current = identity(launch['pid']) if isinstance(launch.get('pid'), int) else None
    if current is None or current.get('created') != launch.get('created'):
        raise ValueError('no live run to pause')
    replace_json(
        output / 'pause.request',
        {'requested_at': _now(), 'pid': launch['pid'], 'mode': mode},
    )
    print(f'pause requested at the next pair boundary: {output / "pause.request"}')
    return 0


def _launch(config_path: Path, mode: str, *, resume: bool) -> int:
    config = _validate_config(_load(config_path), mode)
    _verify_git(config)
    _benchmark_path, _benchmark_value, production_pools, smoke_pools = _benchmark(config)
    if mode == 'smoke':
        _smoke_schedule(config, smoke_pools)
    else:
        _schedule(config, production_pools)
    quality = _quality_evidence(config)
    canary = _canary_limits(config)
    output = _output(config, mode)
    output.mkdir(parents=True, exist_ok=True)
    with development_pairs._lease(output / 'launch.lock'):
        if (output / 'launch.json').is_file():
            previous = _load(output / 'launch.json')
            if isinstance(previous.get('pid'), int):
                current = identity(previous['pid'])
                if current is not None and current.get('created') == previous.get('created'):
                    raise ValueError('a live run already exists')
        if not resume:
            allowed = {
                'logs',
                'launch.json',
                'launch.lock',
                'run.lock',
                'status.json',
                'pause.request',
            }
            unexpected = sorted(item.name for item in output.iterdir() if item.name not in allowed)
            if unexpected:
                raise ValueError(f'new run requires an empty output directory; found: {unexpected}')
        state_path = output / 'run-state.json'
        if resume and state_path.is_file() and _load(state_path).get('status') == 'completed':
            raise ValueError('the registered run is already complete')
        try:
            with lease(output / 'run.lock'):
                pass
        except Busy as error:
            raise ValueError('run lock is already held') from error
        if resume and not (output / 'registration.json').is_file():
            raise ValueError('resume requires an existing registration')
        if not resume and (output / 'registration.json').is_file():
            raise ValueError('use resume for an existing registration')
        logs = output / 'logs'
        logs.mkdir(exist_ok=True)
        runtime = ROOT / 'reversi_player'
        try:
            with tempfile.TemporaryDirectory(prefix='ordering3-canary-') as name:
                reference, attempts = _measure_reference(Path(name), runtime, canary)
        except environment.EnvironmentStop as error:
            raise ValueError(f'launch precheck failed: {error}') from error
        precheck = logs / f'precheck-{datetime.now().strftime("%Y%m%d-%H%M%S")}.json'
        replace_json(
            precheck,
            {
                'format_version': 1,
                'created_at': _now(),
                'quality_gate': quality,
                'reference': reference,
                'attempts': attempts,
            },
        )
        log = logs / f'run-{datetime.now().strftime("%Y%m%d-%H%M%S")}-{uuid4().hex[:6]}.log'
        arguments = [
            sys.executable,
            '-B',
            '-X',
            'utf8',
            '-m',
            'tools.ordering_3',
            'run',
            '--config',
            str(config_path),
            '--mode',
            mode,
        ]
        if resume:
            arguments.append('--resume')
        process = child(arguments, cwd=ROOT, log=log, detached=True)
        created = None
        for _ in range(50):
            current = identity(process.pid)
            if current is not None:
                created = current['created']
                break
            sleep(0.1)
        payload = {
            'experiment': config['smoke_experiment'] if mode == 'smoke' else config['experiment'],
            'mode': mode,
            'pid': process.pid,
            'created': created,
            'launched_at': _now(),
            'argv': arguments,
            'cwd': str(ROOT),
            'log': str(log),
            'config_sha256': sha(config_path),
            'target_commit': config['target_commit'],
            'quality_gate': quality,
            'precheck': str(precheck),
            'resume': resume,
        }
        replace_json(output / 'launch.json', payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if created is not None else 2


def _bootstrap(values: list[float], *, seed: int, replicates: int, confidence: float) -> Raw:
    if not values:
        return {'n': 0, 'mean': None, 'lower': None, 'upper': None}
    generator = random.Random(seed)
    count = len(values)
    samples = [
        sum(values[generator.randrange(count)] for _ in range(count)) / count
        for _ in range(replicates)
    ]
    samples.sort()

    def quantile(q: float) -> float:
        position = (len(samples) - 1) * q
        lower = int(position)
        upper = min(lower + 1, len(samples) - 1)
        fraction = position - lower
        return samples[lower] * (1 - fraction) + samples[upper] * fraction

    tail = (1 - confidence) / 2
    return {
        'n': count,
        'mean': sum(values) / count,
        'lower': quantile(tail),
        'upper': quantile(1 - tail),
        'replicates': replicates,
        'seed': seed,
    }


def _analysis(config: Raw, jobs: list[Raw], pools: list[Raw], output: Path, config_sha: str) -> Raw:
    by_key: dict[str, Raw] = {}
    for job in jobs:
        pair = output / 'pairs' / job['key']
        markers = sorted(pair.glob('*/complete.json')) if pair.is_dir() else []
        if not markers:
            continue
        marker = markers[0].parent
        result = _load(marker / 'pair-result.json')
        by_key[job['key']] = result
    matchups: dict[str, list[Raw]] = defaultdict(list)
    for job in jobs:
        saved = by_key.get(job['key'])
        if saved is not None:
            matchups[job['matchup']].append(saved)
    statistics = config['statistics']
    seed = int(config['seeds']['bootstrap'])
    replicates = int(statistics['replicates'])
    confidence = float(statistics['confidence'])
    summary: dict[str, Raw] = {}
    for index, matchup in enumerate(cast(list[Raw], config['matchups'])):
        rows = matchups.get(matchup['key'], [])
        valid = [row for row in rows if row['status'] == 'eligible']
        points = [sum(leg['point'] for leg in row['legs']) / len(row['legs']) for row in valid]
        margins = [sum(leg['margin'] for leg in row['legs']) / len(row['legs']) for row in valid]
        moves = [move for row in valid for leg in row['legs'] for move in leg['moves']]
        point_interval = _bootstrap(
            points, seed=seed + index, replicates=replicates, confidence=confidence
        )
        margin_interval = _bootstrap(
            margins, seed=seed + 100 + index, replicates=replicates, confidence=confidence
        )
        summary[matchup['key']] = {
            'label': f'{matchup["a"]} vs {matchup["b"]}',
            'focus': matchup['a'],
            'reference': matchup['b'],
            'scheduled_pairs': len(rows),
            'eligible_pairs': len(valid),
            'diagnostic_pairs': len(rows) - len(valid),
            'games': sum(len(row['legs']) for row in valid),
            'point_rate': point_interval,
            'margin': margin_interval,
            'over7': sum(row['over7'] for row in rows),
            'over6_5': sum(row['over6_5'] for row in rows),
            'faults': [fault for row in rows for fault in row['faults']],
            'error_count': sum(len(row['errors']) for row in rows),
            'depth': {
                'moves': len(moves),
                'mean_completed_depth': (
                    sum(move['completed_depth'] for move in moves) / len(moves) if moves else None
                ),
                'stop_reasons': dict(Counter(move['stop_reason'] for move in moves)),
                'mean_search_seconds': (
                    sum(move['search_elapsed_ns'] for move in moves) / len(moves) / 1e9
                    if moves
                    else None
                ),
            },
        }
    all_rows = [row for rows in matchups.values() for row in rows]
    payload = {
        'format_version': 1,
        'experiment': config['smoke_experiment']
        if output.name == config['smoke_experiment']
        else config['experiment'],
        'generated_at': _now(),
        'config_sha256': config_sha,
        'statistics': {
            **statistics,
            'unit': 'opening pair (two color-swapped games)',
            'interval': 'percentile bootstrap over eligible pairs',
        },
        'protocol': {
            'scheduled_pairs': len(jobs),
            'completed_pairs': len(all_rows),
            'eligible_pairs': sum(1 for row in all_rows if row['status'] == 'eligible'),
            'diagnostic_pairs': sum(1 for row in all_rows if row['status'] != 'eligible'),
            'games': sum(len(row['legs']) for row in all_rows),
            'faults': [fault for row in all_rows for fault in row['faults']],
            'fault_labels': sum(len(row['faults']) for row in all_rows),
            'error_records': sum(len(row['errors']) for row in all_rows),
        },
        'matchups': summary,
        'decisions': {},
        'scope': 'development only; not a formal Candidate-C evaluation',
    }
    decisions = payload['decisions']
    for key, row in summary.items():
        point = row['point_rate']
        if point['n'] == 0:
            decisions[key] = 'undetermined_no_eligible_pairs'
        elif point['lower'] is not None and point['lower'] > 0.5:
            decisions[key] = 'focus_superiority_supported'
        elif point['upper'] is not None and point['upper'] < 0.5:
            decisions[key] = 'focus_inferiority_supported'
        elif point['lower'] is not None and point['lower'] > 0.45:
            decisions[key] = 'focus_noninferiority_supported'
        else:
            decisions[key] = 'undetermined'
    replace_json(output / 'analysis.json', payload)
    lines = [
        f'# Ordering-3 開発対局集計 {payload["experiment"]}',
        '',
        '正式なCandidate-C評価ではなく、開発用の記述的比較である。',
        '',
        '| 比較 | 完了ペア | 適格ペア | 勝点率 (95% CI) | 平均石差 (95% CI) | 判定 |',
        '|---|---:|---:|---|---|---|',
    ]
    for key, row in summary.items():
        point, margin = row['point_rate'], row['margin']
        point_text = (
            f'{point["mean"]:.3f} [{point["lower"]:.3f}, {point["upper"]:.3f}]'
            if point['mean'] is not None
            else 'n/a'
        )
        margin_text = (
            f'{margin["mean"]:.2f} [{margin["lower"]:.2f}, {margin["upper"]:.2f}]'
            if margin['mean'] is not None
            else 'n/a'
        )
        lines.append(
            f'| {row["label"]} | {row["scheduled_pairs"]} | {row["eligible_pairs"]} | '
            f'{point_text} | {margin_text} | {decisions[key]} |'
        )
    lines.extend(
        [
            '',
            f'診断ペア: {payload["protocol"]["diagnostic_pairs"]}件。',
            f'faultラベル延べ: {payload["protocol"]["fault_labels"]}件'
            '（1ペアに複数のラベルが付く場合がある）。',
            f'実エラー記録: {payload["protocol"]["error_records"]}件'
            '（timeout・異常終了など、対局単位の記録）。',
            f'7秒超: {sum(row["over7"] for row in summary.values())}件。',
            '採用判断は行わない。正式評価の前に、別の独立した事前登録が必要である。',
        ]
    )
    (output / 'analysis.md').write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    return payload


def _write_analysis(
    output: Path, config: Raw, jobs: list[Raw], pools: list[Raw], config_sha: str
) -> Raw:
    return _analysis(config, jobs, pools, output, config_sha)


def _analyze(config_path: Path, mode: str) -> int:
    config = _validate_config(_load(config_path), mode)
    _benchmark_path, _value, production, smoke = _benchmark(config)
    pools = smoke if mode == 'smoke' else production
    jobs = _smoke_schedule(config, pools) if mode == 'smoke' else _schedule(config, pools)
    output = _output(config, mode)
    payload = _analysis(config, jobs, pools, output, sha(config_path))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    generate = subparsers.add_parser('openings')
    generate.add_argument('--generation-seed', type=int, required=True)
    generate.add_argument('--selection-seed', type=int, required=True)
    generate.add_argument('--population-size', type=int, default=512)
    generate.add_argument('--placements', type=int, default=12)
    generate.add_argument('--production', type=int, default=12)
    generate.add_argument('--smoke', type=int, default=1)
    generate.add_argument('--experiment', required=True)
    generate.add_argument(
        '--history-audit',
        type=Path,
        default=ROOT / 'evaluation_results/submission-a/20261213-01/opening-audit.json',
    )
    generate.add_argument(
        '--a2-config',
        type=Path,
        default=ROOT / 'benchmark_sets/submission_candidate_a2/20261213-01.json',
    )
    generate.add_argument('--output', type=Path, required=True)
    generate.add_argument('--evidence', type=Path, required=True)
    for name in ('status', 'pause', 'resume', 'analyze', 'check'):
        sub = subparsers.add_parser(name)
        sub.add_argument('--config', type=Path, default=CONFIG)
        sub.add_argument('--mode', choices=('production', 'smoke'), default='production')
        if name == 'status':
            sub.add_argument('--json', action='store_true')
    for name in ('launch', 'run'):
        sub = subparsers.add_parser(name)
        sub.add_argument('--config', type=Path, default=CONFIG)
        sub.add_argument('--mode', choices=('production', 'smoke'), default='production')
        if name == 'run':
            sub.add_argument('--resume', action='store_true')
    return parser


def main() -> int:
    parser = _parser()
    arguments = parser.parse_args()
    try:
        if arguments.command == 'openings':
            return _generate_openings(arguments)
        config_path = arguments.config.resolve()
        if arguments.command == 'check':
            config = _validate_config(_load(config_path), arguments.mode)
            head = _verify_git(config)
            benchmark_path, _value, production, smoke = _benchmark(config)
            quality = _quality_evidence(config)
            canary = _canary_limits(config)
            pools = smoke if arguments.mode == 'smoke' else production
            jobs = (
                _smoke_schedule(config, pools)
                if arguments.mode == 'smoke'
                else _schedule(config, pools)
            )
            print(
                json.dumps(
                    {
                        'experiment': config['smoke_experiment']
                        if arguments.mode == 'smoke'
                        else config['experiment'],
                        'head_commit': head,
                        'target_commit': config['target_commit'],
                        'benchmark_set': str(benchmark_path),
                        'pairs': len(jobs),
                        'games': len(jobs) * 2,
                        'openings': len(pools),
                        'source_files': len(config['source_manifest']),
                        'quality_gate': quality,
                        'canary': canary,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if arguments.command == 'status':
            return _status(config_path, arguments.mode, as_json=arguments.json)
        if arguments.command == 'pause':
            return _pause(config_path, arguments.mode)
        if arguments.command == 'launch':
            return _launch(config_path, arguments.mode, resume=False)
        if arguments.command == 'resume':
            return _launch(config_path, arguments.mode, resume=True)
        if arguments.command == 'run':
            return _run(config_path, arguments.mode, resume=arguments.resume)
        if arguments.command == 'analyze':
            return _analyze(config_path, arguments.mode)
        raise ValueError('unsupported command')
    except (OSError, ValueError, json.JSONDecodeError, KeyError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
