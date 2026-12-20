"""Candidate-Cの正式独立評価を、候補差し替え可能な事前登録と起動ゲートで管理する。

このモジュールはCandidate-Bの対局取得・集計手順を一般化した薄いランナーである。
候補Aと凍結比較対象Bの実体、序盤母集合、品質証拠、canary条件、予算、解析条件は
設定ファイルで固定する。候補や比較対象をこのコードへ埋め込まない。

起動条件は ``register`` と ``run`` の双方で実bytesへ照合する。独立評価用の序盤は
登録・実行時にだけ読み、開発比較や事前探索には使わない。
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
import gzip
from hashlib import file_digest, sha256
import io
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from typing import Any, Protocol, cast
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from harness import analysis, contracts, evaluate, openings, protocol, search_budget
from harness import statistics as harness_statistics
from tools import development_pairs, experiment_environment as environment, quality, research_assets
from tools.phase7_longrun_os import Busy, Identity, child, identity, replace_json

type Raw = dict[str, Any]

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / 'benchmark_sets/submission_candidate_c/template.json'
RESEARCH_GROUP = 'research-candidate-c'
LIMITS = {'startup': 5.0, 'routine': 1.0, 'genmove': 10.0}
FORMAL_PAIRS = 50
FORMAL_GAMES = 100
FORMAL_PLACEMENTS = 12
FORMAL_CONFIDENCE = 0.95
FORMAL_REPLICATES = 20_000
MAX_INTERNAL_LIMIT_NS = 6_500_000_000
TARGET_S = 7.0
POWER = environment.PowerPolicy(battery_stop_percent=20, require_ac=True)
SEED_KEYS = frozenset(
    {
        'seed',
        'match_seed',
        'selection_seed',
        'bootstrap_seed',
        'opening_seed',
        'generation_seed',
        'smoke_selection_seed',
        'audit_seed',
    }
)
CANDIDATE_ENVIRONMENT_KEYS = frozenset(
    {
        'REVERSI_BOARD_BACKEND',
        'REVERSI_RESEARCH_DEPTH',
        'REVERSI_MANUAL_EVALUATION',
        'REVERSI_MOVE_ORDERING',
        'REVERSI_MAX_DEPTH',
        'REVERSI_TT_CAPACITY',
        'REVERSI_DEPTH_METRICS',
        'REVERSI_PHASE',
        'REVERSI_SEARCH_MODEL',
        'REVERSI_NTUPLE_BACKEND',
        'REVERSI_NTUPLE_MODEL',
    }
)
NATIVE_SEARCH_ENV = {
    'REVERSI_BOARD_BACKEND': 'board_backend',
    'REVERSI_MANUAL_EVALUATION': 'manual_evaluation',
    'REVERSI_MOVE_ORDERING': 'move_ordering',
    'REVERSI_RESEARCH_DEPTH': 'research_depth',
    'REVERSI_NTUPLE_BACKEND': 'ntuple_backend',
}
HEX64 = re.compile(r'[0-9a-f]{64}')
COMMIT = re.compile(r'[0-9a-f]{40}')
EXPERIMENT = re.compile(r'[0-9]{8}-[0-9]{2}')


class Probe(Protocol):
    """canary用に候補または比較対象の起動時間とCPU校正値を返す。"""

    def __call__(self, entrypoint: Path, config: Path, *, role: str) -> Raw:
        """起動・name応答・CPU試料を計測する。失敗は記録して返す。"""
        ...


def _now() -> str:
    """UTCのISO-8601文字列を返す。"""
    return datetime.now(UTC).isoformat()


def _sha(path: Path) -> str:
    """実ファイルbytesのSHA-256を返す。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _read(path: Path) -> Raw:
    """UTF-8 JSONオブジェクトを読み、辞書以外を拒否する。"""
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError(f'json_object_required:{path}')
    return cast(Raw, value)


def _safe_relative(value: object, label: str) -> str:
    """ルート配下の相対POSIXパスだけを受け付ける。"""
    if not isinstance(value, str) or not value:
        raise ValueError(f'{label}_required')
    path = Path(value)
    if path.is_absolute() or '..' in path.parts or path.as_posix() != value:
        raise ValueError(f'{label}_must_be_relative_posix')
    return value


def _require_dict(value: object, label: str, keys: set[str]) -> Raw:
    """辞書の必須キー集合が完全一致することを確認して返す。"""
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(f'{label}_fields_mismatch')
    return cast(Raw, value)


def _require_str(value: object, label: str) -> str:
    """空でない文字列だけを受け付ける。"""
    if not isinstance(value, str) or not value:
        raise ValueError(f'{label}_required')
    return value


def _require_int(value: object, label: str, *, minimum: int = 0) -> int:
    """boolを除く整数を範囲付きで受け付ける。"""
    if type(value) is not int or value < minimum:
        raise ValueError(f'{label}_invalid')
    return value


def _require_number(value: object, label: str, *, minimum: float | None = 0.0) -> float:
    """boolを除く数値を範囲付きで受け付ける。minimum=Noneは下限なし。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{label}_invalid')
    if minimum is not None and float(value) < minimum:
        raise ValueError(f'{label}_invalid')
    return float(value)


def _require_sha(value: object, label: str) -> str:
    """64桁小文字16進のSHA-256だけを受け付ける。"""
    if not isinstance(value, str) or HEX64.fullmatch(value) is None:
        raise ValueError(f'{label}_sha256_invalid')
    return value


def _environment_map(value: object, label: str) -> dict[str, str]:
    """環境変数の文字列辞書だけを受け付ける。"""
    if not isinstance(value, dict):
        raise ValueError(f'{label}_must_be_an_object')
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key or not isinstance(item, str):
            raise ValueError(f'{label}_must_map_strings')
        result[key] = item
    return result


def _directory_files(source_root: Path) -> dict[str, str]:
    """凍結ディレクトリ内の全ファイルを相対パス順にハッシュ化する。"""
    if not source_root.is_dir():
        raise ValueError(f'source_root_missing:{source_root}')
    result: dict[str, str] = {}
    for path in sorted(source_root.rglob('*')):
        if not path.is_file() or '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        result[path.relative_to(source_root).as_posix()] = _sha(path)
    return result


def _source_manifest(root: Path) -> dict[str, str]:
    """実行系・ハーネス・ツールの現在bytesを登録用に列挙する。"""
    files: list[Path] = []
    for pattern in (
        'harness/*.py',
        'reversi_player/*.py',
        'reversi_player/*.json',
        'tools/*.py',
        'baselines/manual_mt_v1/*.json',
    ):
        files.extend(sorted(root.glob(pattern)))
    files.append(root / 'pyproject.toml')
    return {
        path.relative_to(root).as_posix(): _sha(path)
        for path in sorted(set(files))
        if path.is_file()
    }


def _git(root: Path, *arguments: str) -> str:
    """Gitの標準出力をUTF-8で返す。"""
    return subprocess.check_output(
        ['git', *arguments], cwd=root, text=True, encoding='utf-8'
    ).strip()


def verify_git(root: Path, target: object) -> str:
    """対象commitがHEADの祖先で、作業ツリーがcleanであることを確認する。"""
    if not isinstance(target, str) or COMMIT.fullmatch(target) is None:
        raise ValueError('target_commit_invalid')
    head = _git(root, 'rev-parse', 'HEAD')
    subprocess.run(
        ['git', 'merge-base', '--is-ancestor', target, head],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if _git(root, 'status', '--porcelain'):
        raise ValueError('worktree_must_be_clean_for_byte_preservation')
    return head


def _quality_evidence(
    config: Raw, root: Path, research_group: str = RESEARCH_GROUP
) -> Raw:
    """正式評価用Research Fullのscope・資産・source・publicationを共通検証で照合する。"""
    spec = _require_dict(config['quality'], 'quality', {'report'})
    report_dir = (root / _safe_relative(spec['report'], 'quality.report')).resolve()
    return cast(
        Raw,
        quality.verify_quality_report(
            report_dir,
            root,
            required_scope='research-full',
            research_group=research_group,
        ),
    )


def _validate_shape(config: Raw, root: Path) -> None:
    """設定の全キー・型・固定条件を、ファイルを読まずに検証する。"""
    _require_dict(
        config,
        'config',
        {
            'format_version',
            'kind',
            'status',
            'experiment',
            'target_commit',
            'candidates',
            'openings',
            'conditions',
            'quality',
            'canary',
            'retry',
            'analysis',
            'paths',
            'instrumentation',
        },
    )
    if config['format_version'] != 1:
        raise ValueError('format_version_must_be_1')
    if config['kind'] != 'submission-candidate-independent-evaluation':
        raise ValueError('config_kind_mismatch')
    if config['status'] != 'preregistered':
        raise ValueError('candidate_c_preregistration_status_required')
    experiment = config['experiment']
    if not isinstance(experiment, str) or EXPERIMENT.fullmatch(experiment) is None:
        raise ValueError('experiment_id_invalid')
    target = config['target_commit']
    if not isinstance(target, str) or COMMIT.fullmatch(target) is None:
        raise ValueError('target_commit_invalid')

    candidates = _require_dict(config['candidates'], 'candidates', {'A', 'B'})
    a = _require_dict(
        candidates['A'],
        'candidates.A',
        {
            'id',
            'source_root',
            'entrypoint',
            'source_sha256',
            'external_assets',
            'budget',
            'search',
            'environment',
        },
    )
    b = _require_dict(
        candidates['B'],
        'candidates.B',
        {
            'id',
            'source_root',
            'entrypoint',
            'source_sha256',
            'external_assets',
            'budget',
            'search',
            'environment',
            'frozen',
        },
    )
    for label, value in (('A', a), ('B', b)):
        _require_str(value['id'], f'candidates.{label}.id')
        if value['source_root'] is not None:
            _safe_relative(value['source_root'], f'candidates.{label}.source_root')
        elif label == 'A':
            raise ValueError('candidates.A.source_root_required')
        _safe_relative(value['entrypoint'], f'candidates.{label}.entrypoint')
        expected = value['source_sha256']
        if not isinstance(expected, dict) or not expected:
            raise ValueError(f'candidates.{label}.source_sha256_required')
        for name, digest in expected.items():
            _safe_relative(name, f'candidates.{label}.source_sha256')
            _require_sha(digest, f'candidates.{label}.source_sha256.{name}')
        assets = value['external_assets']
        if not isinstance(assets, dict):
            raise ValueError(f'candidates.{label}.external_assets_must_be_an_object')
        for name, digest in assets.items():
            _safe_relative(name, f'candidates.{label}.external_assets')
            _require_sha(digest, f'candidates.{label}.external_assets.{name}')
        environment_values = _environment_map(
            value['environment'], f'candidates.{label}.environment'
        )
        if any(
            key.startswith('REVERSI_') and key not in CANDIDATE_ENVIRONMENT_KEYS
            for key in environment_values
        ):
            raise ValueError(f'candidates.{label}.environment_must_not_override_harness')
    if a['entrypoint'] not in a['source_sha256']:
        raise ValueError('candidates.A.entrypoint_must_be_in_source_sha256')
    if b['entrypoint'] not in b['source_sha256']:
        raise ValueError('candidates.B.entrypoint_must_be_in_source_sha256')
    if b['environment']:
        raise ValueError('frozen_baseline_environment_must_be_empty')
    a_budget = _require_dict(a['budget'], 'candidates.A.budget', {'kind', 'limit_ns'})
    if a_budget['kind'] != 'time':
        raise ValueError('candidate_c_budget_must_be_time')
    limit_ns = _require_int(a_budget['limit_ns'], 'candidates.A.budget.limit_ns', minimum=1)
    if limit_ns / 1e9 >= TARGET_S:
        raise ValueError('candidate_budget_must_keep_safety_margin_below_target')
    if limit_ns > MAX_INTERNAL_LIMIT_NS:
        raise ValueError('candidate_c_internal_budget_exceeds_formal_contract')
    _require_dict(a['search'], 'candidates.A.search', {'deterministic'})
    if a['search']['deterministic'] is not False:
        raise ValueError('confirmatory_time_requires_nondeterministic_search')
    b_budget = _require_dict(b['budget'], 'candidates.B.budget', {'kind', 'exemption_reason'})
    if b_budget['kind'] != 'none':
        raise ValueError('frozen_baseline_budget_must_be_none')
    _require_str(b_budget['exemption_reason'], 'candidates.B.budget.exemption_reason')
    _require_dict(b['search'], 'candidates.B.search', set())
    frozen = _require_dict(
        b['frozen'], 'candidates.B.frozen', {'kind', 'path', 'sha256', 'members'}
    )
    if frozen['kind'] not in ('zip', 'baseline_manifest'):
        raise ValueError('frozen_baseline_kind_invalid')
    _safe_relative(frozen['path'], 'candidates.B.frozen.path')
    _require_sha(frozen['sha256'], 'candidates.B.frozen.sha256')
    members = frozen['members']
    if not isinstance(members, dict):
        raise ValueError('candidates.B.frozen.members_must_be_an_object')
    for name, digest in members.items():
        _safe_relative(name, 'candidates.B.frozen.members')
        _require_sha(digest, f'candidates.B.frozen.members.{name}')
    if frozen['kind'] == 'zip' and members != b['source_sha256']:
        raise ValueError('frozen_zip_members_must_match_b_source_sha256')
    if frozen['kind'] == 'baseline_manifest' and b['source_root'] is None:
        raise ValueError('baseline_manifest_source_root_required')

    instrumentation_keys = {'mode', 'adapter', 'adapter_sha256'}
    if 'baseline_adapter_sha256' in config['instrumentation']:
        instrumentation_keys.add('baseline_adapter_sha256')
    instrumentation = _require_dict(
        config['instrumentation'], 'instrumentation', instrumentation_keys
    )
    if 'baseline_adapter_sha256' in instrumentation:
        _require_sha(instrumentation['baseline_adapter_sha256'], 'baseline_adapter_sha256')
        if frozen['kind'] != 'zip' or b['entrypoint'] != 'reversi.py':
            raise ValueError('candidate_c_baseline_adapter_requires_frozen_zip')
    if instrumentation['mode'] not in ('native', 'adapter'):
        raise ValueError('instrumentation_mode_invalid')
    if instrumentation['mode'] == 'native':
        if instrumentation['adapter'] is not None or instrumentation['adapter_sha256'] is not None:
            raise ValueError('native_trace_must_not_declare_adapter')
    else:
        _safe_relative(instrumentation['adapter'], 'instrumentation.adapter')
        _require_sha(instrumentation['adapter_sha256'], 'instrumentation.adapter_sha256')

    opening = _require_dict(
        config['openings'],
        'openings',
        {
            'population',
            'population_sha256',
            'population_hash',
            'population_size',
            'pair_count',
            'placements',
            'purpose',
            'audit',
            'audit_sha256',
            'selection_seed',
            'match_seed',
            'bootstrap_seed',
            'selection_manifest',
        },
    )
    _safe_relative(opening['population'], 'openings.population')
    _require_sha(opening['population_sha256'], 'openings.population_sha256')
    _require_sha(opening['population_hash'], 'openings.population_hash')
    population_size = _require_int(
        opening['population_size'], 'openings.population_size', minimum=1
    )
    pair_count = _require_int(opening['pair_count'], 'openings.pair_count', minimum=1)
    placements = _require_int(opening['placements'], 'openings.placements', minimum=1)
    if pair_count != FORMAL_PAIRS or placements != FORMAL_PLACEMENTS:
        raise ValueError('candidate_c_requires_50_pairs_and_12_placements')
    if population_size < pair_count:
        raise ValueError('opening_population_smaller_than_pair_count')
    if opening['purpose'] != 'held_out':
        raise ValueError('independent_evaluation_population_must_be_held_out')
    _safe_relative(opening['audit'], 'openings.audit')
    _require_sha(opening['audit_sha256'], 'openings.audit_sha256')
    for name in ('selection_seed', 'match_seed', 'bootstrap_seed'):
        _require_int(opening[name], f'openings.{name}', minimum=1)
    if len({opening['selection_seed'], opening['match_seed'], opening['bootstrap_seed']}) != 3:
        raise ValueError('candidate_c_seeds_must_be_distinct')
    manifest = _require_dict(
        opening['selection_manifest'],
        'openings.selection_manifest',
        {
            'format_version',
            'selection_algorithm',
            'selection_seed',
            'population_hash',
            'population_size',
            'selected_case_ids',
            'sample_size',
            'selection_hash',
        },
    )
    if manifest['format_version'] != 1:
        raise ValueError('selection_manifest_format_version_mismatch')
    if manifest['selection_algorithm'] != 'python_random_sample_without_replacement_v1':
        raise ValueError('selection_algorithm_mismatch')
    if manifest['selection_seed'] != opening['selection_seed']:
        raise ValueError('selection_seed_manifest_mismatch')
    if manifest['population_hash'] != opening['population_hash']:
        raise ValueError('selection_population_hash_mismatch')
    if manifest['population_size'] != population_size:
        raise ValueError('selection_population_size_mismatch')
    if manifest['sample_size'] != pair_count:
        raise ValueError('selection_sample_size_mismatch')
    selected = manifest['selected_case_ids']
    if (
        not isinstance(selected, list)
        or len(selected) != pair_count
        or any(not isinstance(item, str) or not item for item in selected)
        or len(set(selected)) != len(selected)
    ):
        raise ValueError('selection_case_ids_invalid')
    expected_selection_hash = openings.digest(
        {key: value for key, value in manifest.items() if key != 'selection_hash'}
    )
    if manifest['selection_hash'] != expected_selection_hash:
        raise ValueError('selection_manifest_hash_mismatch')

    conditions = _require_dict(
        config['conditions'],
        'conditions',
        {
            'profile',
            'budget_policy',
            'workers',
            'confidence',
            'bootstrap_replicates',
            'startup_timeout_s',
            'command_timeout_s',
            'genmove_timeout_s',
            'target_s',
        },
    )
    if conditions['profile'] != 'confirmatory-time':
        raise ValueError('profile_must_be_confirmatory_time')
    if conditions['budget_policy'] != 'baseline-asymmetric':
        raise ValueError('budget_policy_must_be_baseline_asymmetric')
    if conditions['workers'] != 1:
        raise ValueError('formal_evaluation_requires_one_worker')
    if conditions['confidence'] != FORMAL_CONFIDENCE:
        raise ValueError('confidence_must_be_0_95')
    if conditions['bootstrap_replicates'] != FORMAL_REPLICATES:
        raise ValueError('bootstrap_replicates_must_be_20000')
    if (
        conditions['startup_timeout_s'] != LIMITS['startup']
        or conditions['command_timeout_s'] != LIMITS['routine']
        or conditions['genmove_timeout_s'] != LIMITS['genmove']
        or conditions['target_s'] != TARGET_S
    ):
        raise ValueError('formal_timeout_contract_changed')

    canary = _require_dict(
        config['canary'],
        'canary',
        {'startup_cap_s', 'cpu_cap_s', 'reference_factor', 'retries', 'retry_wait_s'},
    )
    _require_number(canary['startup_cap_s'], 'canary.startup_cap_s', minimum=0.0)
    _require_number(canary['cpu_cap_s'], 'canary.cpu_cap_s', minimum=0.0)
    _require_number(canary['reference_factor'], 'canary.reference_factor', minimum=1.0)
    _require_int(canary['retries'], 'canary.retries', minimum=0)
    _require_number(canary['retry_wait_s'], 'canary.retry_wait_s', minimum=0.0)
    _require_dict(config['retry'], 'retry', {'environment_max'})
    _require_int(config['retry']['environment_max'], 'retry.environment_max', minimum=0)
    thresholds = _require_dict(
        config['analysis'],
        'analysis',
        {'point_rate_min', 'interval_lower_min', 'mean_margin_min', 'margin_interval_lower_min'},
    )
    if _require_number(thresholds['point_rate_min'], 'analysis.point_rate_min') < 0.55:
        raise ValueError('point_rate_threshold_must_not_be_weakened')
    if _require_number(thresholds['interval_lower_min'], 'analysis.interval_lower_min') < 0.5:
        raise ValueError('interval_lower_threshold_must_not_be_weakened')
    if (
        _require_number(thresholds['mean_margin_min'], 'analysis.mean_margin_min', minimum=None)
        < 0.0
    ):
        raise ValueError('margin_threshold_must_not_be_weakened')
    if (
        _require_number(
            thresholds['margin_interval_lower_min'],
            'analysis.margin_interval_lower_min',
            minimum=None,
        )
        < 0.0
    ):
        raise ValueError('margin_interval_threshold_must_not_be_weakened')
    paths = _require_dict(config['paths'], 'paths', {'output_root'})
    _safe_relative(paths['output_root'], 'paths.output_root')
    if not (root / str(paths['output_root'])).resolve().is_relative_to(root.resolve()):
        raise ValueError('output_root_must_be_inside_repository')


def _verify_source(
    spec: Raw,
    root: Path,
    *,
    source_root: Path | None = None,
    label: str,
    allowed_extra: frozenset[str] = frozenset(),
) -> tuple[Path, dict[str, str]]:
    """候補ディレクトリの全ファイルを、登録hashと実bytesで照合する。

    ``allowed_extra`` はmanifest等、実行に使わない登録外ファイルだけに限る。
    """
    resolved = source_root or (root / _safe_relative(spec['source_root'], f'{label}.source_root'))
    expected = cast(dict[str, str], spec['source_sha256'])
    actual = _directory_files(resolved)
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected) - set(allowed_extra))
    changed = sorted(name for name in set(actual) & set(expected) if actual[name] != expected[name])
    if missing or extra or changed:
        raise ValueError(
            f'{label}_source_manifest_mismatch:missing={missing}:extra={extra}:changed={changed}'
        )
    entrypoint = resolved / str(spec['entrypoint'])
    if not entrypoint.is_file():
        raise ValueError(f'{label}_entrypoint_missing:{entrypoint}')
    assets = cast(dict[str, str], spec['external_assets'])
    for relative, digest in assets.items():
        path = root / relative
        if not path.is_file() or _sha(path) != digest:
            raise ValueError(f'{label}_external_asset_mismatch:{relative}')
    return resolved, expected


def _instrumentation(config: Raw, root: Path) -> Raw:
    """候補Aのtrace計測方式を検証し、adapterを使う場合は実bytesを照合する。"""
    _validate_shape(config, root)
    spec = cast(Raw, config['instrumentation'])
    if spec['mode'] == 'native':
        return {'mode': 'native', 'adapter': None, 'adapter_sha256': None}
    relative = str(spec['adapter'])
    path = root / relative
    expected = str(spec['adapter_sha256'])
    if not path.is_file() or _sha(path) != expected:
        raise ValueError('instrumentation_adapter_hash_mismatch')
    return {'mode': 'adapter', 'adapter': relative, 'adapter_sha256': expected}


def _frozen_info(
    config: Raw, root: Path, output: Path, *, extract: bool
) -> tuple[Raw, Path | None]:
    """凍結比較対象のmanifestまたはZIPを許可済み研究資産rootから解決して検証する。"""
    b = cast(Raw, config['candidates']['B'])
    frozen = cast(Raw, b['frozen'])
    source = research_assets.resolve_asset(
        str(frozen['path']), expected_sha256=str(frozen['sha256'])
    )
    if _sha(source) != frozen['sha256']:
        raise ValueError('frozen_baseline_archive_hash_changed')
    if frozen['kind'] == 'zip':
        members = cast(dict[str, str], frozen['members'])
        with ZipFile(source) as archive:
            names = archive.namelist()
            if len(names) != len(members) or set(names) != set(members):
                raise ValueError('frozen_baseline_members_mismatch')
            for name in names:
                if Path(name).name != name:
                    raise ValueError('frozen_baseline_unsafe_member')
                if sha256(archive.read(name)).hexdigest() != members[name]:
                    raise ValueError(f'frozen_baseline_member_hash_mismatch:{name}')
        target = output / 'frozen' / 'B'
        if extract:
            target.mkdir(parents=True, exist_ok=True)
            with ZipFile(source) as archive:
                for name, digest in members.items():
                    data = archive.read(name)
                    path = target / name
                    if path.exists():
                        if path.read_bytes() != data:
                            raise ValueError(f'frozen_baseline_extracted_bytes_changed:{name}')
                    else:
                        with path.open('xb') as stream:
                            stream.write(data)
                    if _sha(path) != digest:
                        raise ValueError(f'frozen_baseline_extracted_hash_mismatch:{name}')
        return {
            'kind': 'zip',
            'sha256': frozen['sha256'],
            'entrypoint_sha256': members[str(b['entrypoint'])],
            'baseline_id': b['id'],
        }, target if extract else None
    manifest_path = source
    manifest = _read(manifest_path)
    if manifest.get('baseline_id') != b['id']:
        raise ValueError('frozen_baseline_id_mismatch')
    assets = manifest.get('assets')
    if not isinstance(assets, dict):
        raise ValueError('frozen_baseline_manifest_assets_missing')
    expected = cast(dict[str, str], b['source_sha256'])
    if assets != expected:
        raise ValueError('frozen_baseline_manifest_source_mismatch')
    resolved, _ = _verify_source(
        b,
        root,
        source_root=source.parent,
        label='candidates.B',
        allowed_extra=frozenset({'manifest.json', 'README.md'}),
    )
    return {
        'kind': 'baseline_manifest',
        'sha256': frozen['sha256'],
        'entrypoint_sha256': expected[str(b['entrypoint'])],
        'baseline_id': b['id'],
    }, resolved


def _tree_files(root: Path) -> list[Path]:
    """出力ディレクトリ内のファイルを相対パス順に返す。"""
    return [path for path in sorted(root.rglob('*')) if path.is_file()]


def _json_seed_values(value: object, output: set[int]) -> None:
    """設定JSON内の既知seedキーとseeds辞書の整数値を再帰的に集める。

    Ordering-3設定の ``seeds`` 辞書（selection/match/bootstrap等）も使用済みとして扱う。
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if key in SEED_KEYS and type(item) is int:
                output.add(item)
            elif key == 'seeds' and isinstance(item, dict):
                for seed in item.values():
                    if type(seed) is int:
                        output.add(seed)
            else:
                _json_seed_values(item, output)
    elif isinstance(value, list):
        for item in value:
            _json_seed_values(item, output)


def _used_seeds(root: Path, config_path: Path) -> set[int]:
    """既存の登録設定から使用済みseedを集める。母集合本体は対象外とする。"""
    seeds: set[int] = set()
    excluded = config_path.resolve()
    for directory in (root / 'benchmark_sets', root / 'configs'):
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob('*.json')):
            if path.resolve() == excluded or path.stat().st_size > 2_000_000:
                continue
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if isinstance(value, dict) and 'entries' in value:
                continue
            _json_seed_values(value, seeds)
    return seeds


def _verify_seeds(config: Raw, root: Path, config_path: Path) -> None:
    """独立評価の3 seedが既存設定で使われていないことを確認する。"""
    opening = cast(Raw, config['openings'])
    selected = {
        int(opening['selection_seed']),
        int(opening['match_seed']),
        int(opening['bootstrap_seed']),
    }
    reused = selected & _used_seeds(root, config_path)
    if reused:
        raise ValueError(f'candidate_c_seed_reuse:{sorted(reused)}')


def _single_population(entry: Raw, population: Raw) -> Raw:
    """登録母集合のmetadataを保ち、1序盤だけの部分母集合を返す。"""
    subset = {key: value for key, value in population.items() if key != 'population_hash'}
    subset['entries'] = [entry]
    subset['population_size'] = 1
    subset['population_hash'] = openings.digest(
        {key: value for key, value in subset.items() if key != 'population_hash'}
    )
    validated: Raw = cast(Raw, openings.validate_population(cast(Any, subset)))
    return validated


def _budget_configs(config: Raw, baseline_sha: str) -> tuple[Raw, Raw]:
    """候補Aの時間予算と、凍結Bのhash付きnone免除を構築する。"""
    a = cast(Raw, config['candidates']['A'])
    b = cast(Raw, config['candidates']['B'])
    search = dict(cast(Raw, a['search']))
    if config['instrumentation']['mode'] == 'native':
        values = cast(Raw, a['environment'])
        search.update(
            {field: values[key] for key, field in NATIVE_SEARCH_ENV.items() if key in values}
        )
    candidate = {
        'format_version': 2,
        'budget': dict(cast(Raw, a['budget'])),
        'search': search,
    }
    baseline = {
        'format_version': 2,
        'budget': {
            'kind': 'none',
            'exemption': {
                'reason': str(cast(Raw, b['budget'])['exemption_reason']),
                'target_sha256': baseline_sha,
            },
        },
        'search': {},
    }
    return candidate, baseline


def _config_hashes(config_a: Raw, config_b: Raw) -> dict[str, str]:
    """正規化した予算設定のcanonical hashを返す。"""
    return {
        label: sha256(
            search_budget.canonical_json(search_budget.normalize_config(cast(Any, value))).encode(
                'utf-8'
            )
        ).hexdigest()
        for label, value in (('A', config_a), ('B', config_b))
    }


def _launcher_text(config: Raw, root: Path) -> str:
    """候補Aの予算・環境・roleを確認して本体または計測adapterを起動するwrapper。"""
    a = cast(Raw, config['candidates']['A'])
    spec = cast(Raw, config['instrumentation'])
    source_root = (root / str(a['source_root'])).resolve()
    entrypoint = source_root / str(a['entrypoint'])
    budget = json.dumps(a['budget'], ensure_ascii=True, sort_keys=True)
    candidate_config, _ = _budget_configs(config, '')
    search = json.dumps(candidate_config['search'], ensure_ascii=True, sort_keys=True)
    mode = str(spec['mode'])
    values = json.dumps(
        {
            key: value
            for key, value in a['environment'].items()
            if mode != 'native' or key not in NATIVE_SEARCH_ENV
        },
        ensure_ascii=True,
        sort_keys=True,
    )
    if mode == 'adapter':
        adapter = (root / str(spec['adapter'])).resolve()
        adapter_path = repr(str(adapter))
        adapter_sha = repr(str(spec['adapter_sha256']))
    else:
        adapter_path = 'None'
        adapter_sha = 'None'
    return f"""import hashlib, json, os, runpy, sys
from pathlib import Path
config_path = os.environ.get('REVERSI_EVAL_CONFIG')
if not config_path:
    raise ValueError('candidate_c_budget_missing')
with open(config_path, encoding='utf-8') as source:
    config = json.load(source)
if config.get('budget') != json.loads({budget!r}) or config.get('search') != json.loads({search!r}):
    raise ValueError('candidate_c_budget_mismatch')
context = json.loads(os.environ.get('REVERSI_EVAL_TRACE_CONTEXT', '{{}}'))
if context.get('purpose') == 'game' and context.get('player') != 'A':
    raise ValueError('candidate_c_role_mismatch')
for key in tuple(os.environ):
    if key.startswith('REVERSI_CANDIDATE_'):
        del os.environ[key]
os.environ.update(json.loads({values!r}))
mode = {mode!r}
adapter_path = {adapter_path}
adapter_sha = {adapter_sha}
if mode == 'adapter':
    if adapter_path is None or adapter_sha is None:
        raise ValueError('candidate_c_adapter_missing')
    path = Path(adapter_path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != adapter_sha:
        raise ValueError('candidate_c_adapter_hash_mismatch')
    os.environ['REVERSI_CANDIDATE_ENTRYPOINT'] = {str(entrypoint)!r}
    os.environ['REVERSI_CANDIDATE_SOURCE_ROOT'] = {str(source_root)!r}
    runpy.run_path(adapter_path, run_name='__main__')
else:
    sys.path.insert(0, {str(source_root)!r})
    runpy.run_path({str(entrypoint)!r}, run_name='__main__')
"""


def _write_launcher(config: Raw, root: Path, output: Path) -> Path:
    """登録済みwrapperを排他的に作成し、既存bytesの変更を拒否する。"""
    path = output / 'launchers' / 'A.py'
    text = _launcher_text(config, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_text(encoding='utf-8') != text:
            raise ValueError('candidate_c_launcher_bytes_changed')
    else:
        with path.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
    return path


def _protocol_probe(entrypoint: Path, config: Path, *, role: str) -> Raw:
    """実プロセスを起動してname応答までとCPU校正値を測る。"""
    started = perf_counter()
    error: str | None = None
    budget_config = search_budget.normalize_config(_read(config))
    context = {
        'purpose': 'canary',
        'player': role,
        'run_id': uuid4().hex,
        'pair_id': 'canary',
        'leg': 0,
        'requested_config_sha256': sha256(
            search_budget.canonical_json(budget_config).encode('utf-8')
        ).hexdigest(),
        'target_sha256': _sha(entrypoint),
    }
    with TemporaryDirectory(prefix='candidate-c-canary-') as directory:
        player: protocol.Player | None = None
        try:
            player = protocol.Player(
                entrypoint,
                startup_timeout=LIMITS['startup'],
                command_timeout=LIMITS['routine'],
                genmove_timeout=LIMITS['genmove'],
                evaluation_config=config,
                evaluation_trace=Path(directory) / 'trace.jsonl',
                evaluation_context=context,
            )
            startup = float(player.startup_seconds or (perf_counter() - started))
        except Exception as failure:  # noqa: BLE001 - canaryは起動失敗を記録して停止する
            startup = perf_counter() - started
            error = repr(failure)
        finally:
            if player is not None:
                try:
                    player.finish()
                except Exception:  # noqa: BLE001 - 終了失敗は起動判定を上書きしない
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
    """canary試料が起動上限・絶対CPU上限・基準比に違反するか返す。"""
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


def _pair_key(index: int, case_id: str, group: str = 'c') -> str:
    """run_pairsのpair key規約に合う、決定的で安全なpair名を返す。"""
    return f'{index + 1:02}-{group}-{case_id[:8]}'


def _append_jsonl(path: Path, record: Raw) -> None:
    """1行1件のJSONLへ追記する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n')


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
    if blockers == {'unsafe_or_unknown_power'}:
        return 'verified_low_battery_safety_stop'
    return None


class Campaign:
    """1実験の事前登録・起動ゲート・pair取得・再検証・統計を管理する。

    候補系統ごとに異なる設定は属性で上書きし、共通の契約検証は維持する。
    """

    module = 'tools.submission_candidate_c'
    research_group = RESEARCH_GROUP
    pair_group = 'c'
    stage = 'candidate-c'
    draft_output_root = 'evaluation_results/submission-c/_draft'
    markdown_label = 'Candidate-C'

    def __init__(
        self,
        config_path: Path = DEFAULT_CONFIG,
        *,
        root: Path = ROOT,
        probe: Probe | None = None,
        identity_func: Callable[[int], Identity | None] = identity,
        sleep_func: Callable[[float], None] = sleep,
    ) -> None:
        self.root = root.resolve()
        self.config_path = (
            config_path if config_path.is_absolute() else self.root / config_path
        ).resolve()
        self.config = _read(self.config_path)
        self.config_sha = _sha(self.config_path)
        experiment = self.config.get('experiment')
        raw_paths = self.config.get('paths')
        output_root = raw_paths.get('output_root', '') if isinstance(raw_paths, dict) else ''
        self.output = (
            self.root / str(output_root) / str(experiment)
            if isinstance(experiment, str) and experiment
            else self.root / self.draft_output_root
        )
        self.probe = probe or _protocol_probe
        self.identity_func = identity_func
        self.sleep_func = sleep_func

    def _pair_key(self, index: int, case_id: str) -> str:
        """この実験系統のpair名を返す。"""
        return _pair_key(index, case_id, self.pair_group)

    def _a(self) -> Raw:
        """候補Aの設定を返す。"""
        return cast(Raw, cast(Raw, self.config['candidates'])['A'])

    def _b(self) -> Raw:
        """凍結比較対象Bの設定を返す。"""
        return cast(Raw, cast(Raw, self.config['candidates'])['B'])

    def _openings(self) -> Raw:
        """序盤設定を返す。"""
        return cast(Raw, self.config['openings'])

    def _conditions(self) -> Raw:
        """対局・統計条件を返す。"""
        return cast(Raw, self.config['conditions'])

    def _selected_entries(self) -> list[Raw]:
        """許可済み研究資産の母集合から50序盤を再構成し、監査と選択manifestを照合する。"""
        opening = self._openings()
        path = research_assets.resolve_asset(
            str(opening['population']), expected_sha256=str(opening['population_sha256'])
        )
        if _sha(path) != opening['population_sha256']:
            raise ValueError('opening_population_bytes_changed')
        population = cast(Raw, openings.load_population(path))
        if population.get('purpose') != 'held_out':
            raise ValueError('opening_population_must_be_held_out')
        if population.get('population_hash') != opening['population_hash']:
            raise ValueError('opening_population_hash_changed')
        if population.get('population_size') != opening['population_size']:
            raise ValueError('opening_population_size_changed')
        manifest = cast(Raw, opening['selection_manifest'])
        selected = cast(list[str], manifest['selected_case_ids'])
        recomputed, recomputed_manifest = openings.select_entries(
            cast(Any, population),
            int(opening['pair_count']),
            int(opening['selection_seed']),
        )
        if (
            recomputed_manifest != manifest
            or [entry['case_id'] for entry in recomputed] != selected
        ):
            raise ValueError('opening_selection_manifest_does_not_reproduce')
        audit_path = research_assets.resolve_asset(
            str(opening['audit']), expected_sha256=str(opening['audit_sha256'])
        )
        if _sha(audit_path) != opening['audit_sha256']:
            raise ValueError('opening_audit_bytes_changed')
        audit = _read(audit_path)
        if audit.get('eligible_population_sha256') != opening['population_sha256']:
            raise ValueError('opening_audit_population_hash_mismatch')
        if audit.get('selected_case_ids') != selected:
            raise ValueError('opening_audit_selection_mismatch')
        if audit.get('selected_overlap_case_count') != 0:
            raise ValueError('independent_openings_overlap_registered_case')
        if audit.get('selected_overlap_d4_count') != 0:
            raise ValueError('independent_openings_overlap_d4_orbit')
        return [cast(Raw, entry) for entry in recomputed]

    def _jobs(self) -> list[Raw]:
        """選択順のpair jobを返す。"""
        jobs: list[Raw] = []
        for index, entry in enumerate(self._selected_entries()):
            jobs.append(
                {
                    'key': self._pair_key(index, str(entry['case_id'])),
                    'index': index,
                    'case_id': entry['case_id'],
                    'orbit_id': entry['orbit_id'],
                    'entry': entry,
                }
            )
        return jobs

    def _launcher_sha(self) -> str:
        """登録されるwrapperの実bytes hashを返す。"""
        return sha256(_launcher_text(self.config, self.root).encode('utf-8')).hexdigest()

    def _baseline_launcher(self) -> tuple[Path, str, Path] | None:
        """凍結版を読み込む計測用 launcher と登録済みアダプターを返す。"""
        expected = self.config['instrumentation'].get('baseline_adapter_sha256')
        if expected is None:
            return None
        adapter = self.root / 'tools/submission_candidate_b_preflight.py'
        if _sha(adapter) != expected:
            raise ValueError('candidate_c_baseline_adapter_hash_changed')
        launcher = self.output / 'launchers' / 'B.py'
        code = f"""import json, os, runpy, sys
from pathlib import Path
runtime = Path(__file__).resolve().parents[1] / 'frozen' / 'B'
context = json.loads(os.environ['REVERSI_EVAL_TRACE_CONTEXT'])
if context.get('purpose') == 'canary':
    sys.path.insert(0, str(runtime))
    runpy.run_path(str(runtime / 'reversi.py'), run_name='__main__')
else:
    runpy.run_path({str(adapter)!r})['run_child'](runtime, 'B')
"""
        return launcher, code, adapter

    def _baseline_sha(self, frozen: Raw) -> str:
        """凍結版または計測用 launcher の起動ファイルのハッシュを返す。"""
        launcher = self._baseline_launcher()
        if launcher is not None:
            return sha256(launcher[1].encode('utf-8')).hexdigest()
        return _require_sha(frozen['entrypoint_sha256'], 'frozen.entrypoint_sha256')

    def _entrypoints(self) -> tuple[Path, Path, list[Path], list[Path], Raw, Raw]:
        """候補A/Bの実行ファイル、付属資産、予算設定を返す。"""
        a_root, a_files = _verify_source(self._a(), self.root, label='candidates.A')
        frozen, b_root = _frozen_info(self.config, self.root, self.output, extract=True)
        if b_root is None:
            raise ValueError('frozen_baseline_root_missing')
        b_root, b_files = _verify_source(
            self._b(), self.root, source_root=b_root, label='candidates.B'
        )
        a_entry = self.output / 'launchers' / 'A.py'
        if not a_entry.is_file() or _sha(a_entry) != self._launcher_sha():
            raise ValueError('candidate_c_launcher_missing_or_changed')
        b_entry = b_root / str(self._b()['entrypoint'])
        baseline_launcher = self._baseline_launcher()
        if baseline_launcher is not None:
            b_entry, _, _ = baseline_launcher
            if not b_entry.is_file() or _sha(b_entry) != self._baseline_sha(frozen):
                raise ValueError('candidate_c_baseline_launcher_missing_or_changed')
        config_a, config_b = _budget_configs(self.config, _sha(b_entry))
        a_assets = [a_root / name for name in a_files] + [
            self.root / name for name in cast(dict[str, str], self._a()['external_assets'])
        ]
        b_assets = [b_root / name for name in b_files] + [
            self.root / name for name in cast(dict[str, str], self._b()['external_assets'])
        ]
        if baseline_launcher is not None:
            b_assets.append(baseline_launcher[2])
        return a_entry, b_entry, a_assets, b_assets, config_a, config_b

    def launch(self, *, resume: bool) -> Raw:
        """登録を照合し、runまたはresumeを独立Windowsプロセスとして起動する。"""
        if resume:
            self._require_registration(resume=True)
        else:
            self.register(resume=False)
            self._require_registration(resume=False)
        verify_git(self.root, self.config['target_commit'])
        self._jobs()
        self.output.mkdir(parents=True, exist_ok=True)
        with development_pairs._lease(self.output / 'launch.lock'):
            self._check_live_launch()
            logs = self.output / 'logs'
            logs.mkdir(exist_ok=True)
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
            log = logs / f'run-{stamp}-{uuid4().hex[:6]}.log'
            arguments = [
                sys.executable,
                '-B',
                '-X',
                'utf8',
                '-m',
                self.module,
                '--config',
                str(self.config_path),
                'resume' if resume else 'run',
            ]
            process = child(arguments, cwd=self.root, log=log, detached=True)
            created: int | None = None
            for _ in range(50):
                current = self.identity_func(process.pid)
                if current is not None:
                    created = int(current['created'])
                    break
                sleep(0.1)
            if created is None:
                raise ValueError('candidate_c_launched_process_identity_unavailable')
            payload: Raw = {
                'pid': process.pid,
                'created': created,
                'started_at': _now(),
                'argv': arguments,
                'cwd': str(self.root),
                'log': (
                    log.relative_to(self.root).as_posix()
                    if log.is_relative_to(self.root)
                    else str(log)
                ),
                'detached': True,
                'resume': resume,
                'config_sha256': self.config_sha,
                'registration_sha256': _sha(self.output / 'registration.json'),
            }
            replace_json(self.output / 'launch.json', payload)
            return payload

    def plan(self) -> Raw:
        """登録前に、設定・品質・序盤・凍結対象・予算の準備状況を返す。"""
        _validate_shape(self.config, self.root)
        _verify_source(self._a(), self.root, label='candidates.A')
        frozen, _ = _frozen_info(self.config, self.root, self.output, extract=False)
        quality = _quality_evidence(self.config, self.root, self.research_group)
        _verify_seeds(self.config, self.root, self.config_path)
        self._selected_entries()
        config_a, config_b = _budget_configs(self.config, self._baseline_sha(frozen))
        return {
            'experiment': self.config['experiment'],
            'output': str(self.output),
            'candidate': self._a()['id'],
            'baseline': self._b()['id'],
            'planned_pairs': FORMAL_PAIRS,
            'planned_games': FORMAL_GAMES,
            'quality': quality,
            'frozen': frozen,
            'budget_config_hashes': _config_hashes(config_a, config_b),
            'launcher_sha256': self._launcher_sha(),
            'ready': True,
        }

    def _registration_payload(
        self, head: str, quality: Raw, frozen: Raw, entries: list[Raw]
    ) -> Raw:
        """再開・照合に必要な登録内容を一つの辞書に固定する。"""
        opening = self._openings()
        config_a, config_b = _budget_configs(self.config, self._baseline_sha(frozen))
        return {
            'format_version': 1,
            'experiment': self.config['experiment'],
            'config_path': self.config_path.relative_to(self.root).as_posix(),
            'config_sha256': self.config_sha,
            'target_commit': self.config['target_commit'],
            'head_commit': head,
            'source_manifest': _source_manifest(self.root),
            'quality_gate': quality,
            'frozen_target': frozen,
            'openings': {
                'population_sha256': opening['population_sha256'],
                'population_hash': opening['population_hash'],
                'selection_seed': opening['selection_seed'],
                'selected_case_ids': [entry['case_id'] for entry in entries],
                'audit_sha256': opening['audit_sha256'],
            },
            'seeds': {
                'selection_seed': opening['selection_seed'],
                'match_seed': opening['match_seed'],
                'bootstrap_seed': opening['bootstrap_seed'],
            },
            'conditions': dict(self._conditions()),
            'budget_configs': {'A': config_a, 'B': config_b},
            'budget_config_hashes': _config_hashes(config_a, config_b),
            'launcher_sha256': self._launcher_sha(),
            'registration_tool_sha256': _sha(Path(__file__)),
            'registered_at': _now(),
        }

    def register(self, *, resume: bool = False) -> Raw:
        """全起動条件を検証し、後から再照合できる登録を排他保存する。"""
        _validate_shape(self.config, self.root)
        head = verify_git(self.root, self.config['target_commit'])
        quality = _quality_evidence(self.config, self.root, self.research_group)
        frozen, _ = _frozen_info(self.config, self.root, self.output, extract=False)
        _verify_seeds(self.config, self.root, self.config_path)
        entries = self._selected_entries()
        self.output.mkdir(parents=True, exist_ok=True)
        _write_launcher(self.config, self.root, self.output)
        baseline_launcher = self._baseline_launcher()
        if baseline_launcher is not None:
            path, code, _ = baseline_launcher
            if path.is_file():
                if _sha(path) != self._baseline_sha(frozen):
                    raise ValueError('candidate_c_baseline_launcher_bytes_changed')
            else:
                with path.open('x', encoding='utf-8', newline='\n') as stream:
                    stream.write(code)
        payload = self._registration_payload(head, quality, frozen, entries)
        path = self.output / 'registration.json'
        if path.is_file():
            previous = _read(path)
            stable_previous = {
                key: value for key, value in previous.items() if key != 'registered_at'
            }
            stable_payload = {
                key: value for key, value in payload.items() if key != 'registered_at'
            }
            if stable_previous == stable_payload:
                return previous
            if not resume:
                raise ValueError('candidate_c_registration_differs_from_existing')
            raise ValueError('candidate_c_resume_requires_identical_registration')
        replace_json(path, payload)
        return payload

    def _require_registration(self, *, resume: bool) -> Raw:
        """登録の存在と、現在の入力・source bytes・品質証拠の一致を確認する。"""
        path = self.output / 'registration.json'
        if not path.is_file():
            raise ValueError('candidate_c_registration_required')
        registration = _read(path)
        if self._registration_current(registration):
            return registration
        if not resume:
            raise ValueError('candidate_c_registration_is_stale')
        raise ValueError('candidate_c_resume_requires_identical_registration')

    def _registration_current(self, registration: Raw) -> bool:
        """登録内容が現在の設定・source・品質・凍結対象と一致するか返す。"""
        try:
            _validate_shape(self.config, self.root)
            quality = _quality_evidence(self.config, self.root, self.research_group)
            frozen, _ = _frozen_info(self.config, self.root, self.output, extract=False)
            _verify_seeds(self.config, self.root, self.config_path)
            entries = self._selected_entries()
        except (OSError, ValueError, KeyError, TypeError):
            return False
        expected = self._registration_payload(
            str(registration.get('head_commit')), quality, frozen, entries
        )
        expected['registered_at'] = registration.get('registered_at')
        return registration == expected

    def _check_live_launch(self) -> None:
        """同じ出力に生存中の実行があれば拒否し、停止済み記録は履歴へ移す。"""
        path = self.output / 'launch.json'
        if not path.is_file():
            return
        previous = _read(path)
        pid, created = previous.get('pid'), previous.get('created')
        if type(pid) is int and type(created) is int:
            current = self.identity_func(pid)
            if current is not None and current.get('created') == created:
                if pid == os.getpid():
                    # launchコマンドが起動前に書いた自分自身の記録は二重起動ではない。
                    return
                raise ValueError('a_live_candidate_c_run_already_exists')
        history = self.output / 'launch-history'
        history.mkdir(parents=True, exist_ok=True)
        replace_json(history / f'launch-{uuid4().hex[:10]}.json', previous)

    def _run_state(
        self,
        status: str,
        *,
        current_pair: str | None,
        completed_pairs: int,
        pid: int | None,
    ) -> Raw:
        """再開判断用の実行状態を原子的に保存して返す。"""
        state = {
            'experiment': self.config['experiment'],
            'status': status,
            'current_pair': current_pair,
            'completed_pairs': completed_pairs,
            'planned_pairs': FORMAL_PAIRS,
            'pid': pid,
            'updated_at': _now(),
        }
        replace_json(self.output / 'run-state.json', state)
        return state

    def _canary_reference(self, baseline: Path, config_b: Path) -> Raw:
        """良好な比較対象canaryを3件集め、CPU基準中央値を固定する。"""
        path = self.output / 'canary-reference.json'
        if path.is_file():
            reference = _read(path)
            if (
                reference.get('format_version') == 1
                and isinstance(reference.get('median_s'), (int, float))
                and reference['median_s'] > 0
                and reference.get('target_sha256') == _sha(baseline)
            ):
                return reference
        canary = cast(Raw, self.config['canary'])
        accepted: list[Raw] = []
        attempts: list[Raw] = []
        for attempt in range(int(canary['retries']) + 1):
            sample = self.probe(baseline, config_b, role='B')
            faults = _canary_faults(sample, None, canary)
            attempts.append(
                {**sample, 'purpose': 'reference', 'attempt': attempt + 1, 'faults': faults}
            )
            if not faults:
                accepted.append(sample)
            if len(accepted) >= 3:
                break
            if attempt < int(canary['retries']):
                self.sleep_func(float(canary['retry_wait_s']))
        for record in attempts:
            _append_jsonl(self.output / 'canary.jsonl', record)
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
            'target_sha256': _sha(baseline),
        }
        replace_json(path, reference)
        return reference

    def _canary_gate(self, candidate: Path, config_a: Path, reference: Raw, label: str) -> Raw:
        """pair前の候補起動・CPU検査を実施し、劣化が続けば停止する。"""
        canary = cast(Raw, self.config['canary'])
        last: list[str] = []
        for attempt in range(int(canary['retries']) + 1):
            sample = self.probe(candidate, config_a, role='A')
            faults = _canary_faults(sample, reference, canary)
            _append_jsonl(
                self.output / 'canary.jsonl',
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
                self.sleep_func(float(canary['retry_wait_s']))
        raise environment.EnvironmentStop('performance_degraded: ' + ','.join(sorted(set(last))))

    def _attempt_collect(self, attempt: Path, job: Raw) -> Raw:
        """schema5 confirmatory-timeで先後交換2局を独立refereeから取得する。"""
        attempt.mkdir(parents=True, exist_ok=True)
        a_entry, b_entry, a_assets, b_assets, config_a, config_b = self._entrypoints()
        population_path = research_assets.resolve_asset(
            str(self._openings()['population']),
            expected_sha256=str(self._openings()['population_sha256']),
        )
        population = cast(Raw, openings.load_population(population_path))
        opening_path = attempt / 'opening.json'
        replace_json(opening_path, _single_population(cast(Raw, job['entry']), population))
        input_record = {
            'job': {key: value for key, value in job.items() if key not in ('entry',)},
            'opening_population_path': str(population_path),
            'registration_sha256': _sha(self.output / 'registration.json'),
            'opening_sha256': _sha(opening_path),
            'executables': {'A': _sha(a_entry), 'B': _sha(b_entry)},
            'assets': {
                'A': {path.name: _sha(path) for path in a_assets},
                'B': {path.name: _sha(path) for path in b_assets},
            },
            'budget_configs': {'A': config_a, 'B': config_b},
            'started_utc': _now(),
            'argv': sys.orig_argv,
            'memory_probe': 'system_only',
        }
        replace_json(attempt / 'input.json', input_record)
        process_env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith('REVERSI_') and key != 'PYTHONPATH'
        }
        process_env.update(PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
        before = environment._memory()
        started = perf_counter()
        with patch.dict(os.environ, process_env, clear=True):
            report = evaluate.evaluate(
                a_entry,
                b_entry,
                games=2,
                seed=int(self._openings()['match_seed']),
                startup_timeout=LIMITS['startup'],
                command_timeout=LIMITS['routine'],
                genmove_timeout=LIMITS['genmove'],
                assets_a=a_assets,
                assets_b=b_assets,
                openings_file=opening_path,
                selection_seed=int(self._openings()['selection_seed']),
                config_a=config_a,
                config_b=config_b,
                budget_policy='baseline-asymmetric',
                evaluation_profile='confirmatory-time',
                require_budget_verification=True,
                confidence=FORMAL_CONFIDENCE,
                evidence_dir=self.output / 'raw',
                bootstrap_seed=int(self._openings()['bootstrap_seed']),
            )
        replace_json(attempt / 'report.json', report)
        replace_json(
            attempt / 'memory.json',
            {
                'system_before': before,
                'system_after': environment._memory(),
                'ai_process_peak_rss_bytes': None,
                'note': 'AI子プロセスのピークRSSは未取得。Candidate-Bの計測アダプター接続はR1後に検討する。',
            },
        )
        replace_json(attempt / 'elapsed.json', {'wall_s': perf_counter() - started})
        return cast(Raw, report)

    def _verify_attempt(self, attempt: Path, job: Raw) -> Raw:
        """complete marker、入出力hash、schema5全軸、環境記録を再検証する。"""
        marker = attempt / 'complete.json'
        if not marker.is_file() or _read(marker) != development_pairs._inventory(attempt):
            raise ValueError(f'candidate_c_attempt_inventory_mismatch:{attempt}')
        record = _read(attempt / 'input.json')
        report = _read(attempt / 'report.json')
        conditions = cast(Raw, report['conditions'])
        a_entry, b_entry, _, _, config_a, config_b = self._entrypoints()
        expected_hashes = _config_hashes(config_a, config_b)
        if (
            record['registration_sha256'] != _sha(self.output / 'registration.json')
            or record['job']['case_id'] != job['case_id']
            or _sha(attempt / 'opening.json') != record['opening_sha256']
            or record['executables']['A'] != _sha(a_entry)
            or record['executables']['B'] != _sha(b_entry)
            or report['targets']['A']['sha256'] != record['executables']['A']
            or report['targets']['B']['sha256'] != record['executables']['B']
            or conditions['evaluation_profile'] != 'confirmatory-time'
            or conditions['games'] != 2
            or conditions['planned_games'] != 2
            or conditions['seed'] != int(self._openings()['match_seed'])
            or (
                conditions['startup_timeout'],
                conditions['command_timeout'],
                conditions['genmove_timeout'],
            )
            != (LIMITS['startup'], LIMITS['routine'], LIMITS['genmove'])
            or conditions['budget_config_hashes'] != expected_hashes
            or conditions['budget_policy'] != 'baseline-asymmetric'
            or report['population']['selected_case_ids'] != [job['case_id']]
            or [game['leg'] for game in report['games']] != [0, 1]
            or {game['case_id'] for game in report['games']} != {job['case_id']}
            or {game['colors']['B'] for game in report['games']} != {'A', 'B'}
            or len({tuple(sorted(game['seeds'].items())) for game in report['games']}) != 1
        ):
            raise ValueError(f'candidate_c_attempt_input_mismatch:{attempt}')
        inspection = cast(Raw, contracts.inspect_evaluation(cast(Any, report)))
        if inspection['decoded']['source_schema'] != 5 or inspection['status'] != 'verified':
            raise ValueError(f'candidate_c_schema5_verification_failed:{attempt}')
        eligible, reason = analysis.statistical_eligibility(cast(Any, report))
        environment_record = _read(attempt / 'environment.json')
        blockers = set(environment_record.get('blockers', [])) - {'cpu_unstable'}
        return {
            'attempt': attempt.name,
            'path': str(attempt),
            'report': report,
            'inspection': inspection,
            'environment': environment_record,
            'wall_s': float(_read(attempt / 'elapsed.json')['wall_s']),
            'eligible': eligible and not blockers,
            'formal_reason': reason,
            'environment_blockers': sorted(blockers),
        }

    def _completed_attempt(self, root: Path, job: Raw) -> Raw | None:
        """attempt root内の完了済み取得物を検証して返す。"""
        markers = sorted(root.glob(f'{job["key"]}/*/complete.json')) if root.exists() else []
        if not markers:
            return None
        if len(markers) != 1:
            raise ValueError(f'candidate_c_duplicate_attempts:{root}')
        return self._verify_attempt(markers[0].parent, job)

    def _incomplete_cause(self, root: Path, job: Raw) -> str | None:
        """未完attemptを、客観的環境記録がある場合だけ再実行候補にする。

        ``root`` はattempt本体（``attempt-N``）またはpairディレクトリを受け付ける。
        """
        folders: list[Path] = []
        if root.is_dir():
            children = [item for item in sorted(root.glob('attempt-*')) if item.is_dir()]
            folders = children or [root]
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
            error = str(_read(error_path).get('error', ''))
            env_record = _read(env_path)
            stop_reason = env_record.get('stop_reason')
            if 'ac_power_required' in error or stop_reason == 'ac_power_required':
                raise ValueError(f'incomplete_attempt_ac_violation_not_retryable:{folder}')
            if 'battery_at_or_below_threshold' in error:
                return 'verified_low_battery_safety_stop'
            if report_path.is_file():
                cause = _retry_cause(env_record, _read(report_path))
                if cause:
                    return cause
            if stop_reason == 'battery_at_or_below_threshold':
                return 'verified_low_battery_safety_stop'
            raise ValueError(f'incomplete_attempt_is_not_retryable:{folder}')
        return None

    def _pair_resolution(self, job: Raw) -> Raw:
        """pairの現行判断を返す。未作成ならmissing。"""
        path = self.output / 'pairs' / str(job['key']) / 'pair_resolution.json'
        if not path.is_file():
            return {'status': 'missing', 'attempts': []}
        return _read(path)

    def _set_resolution(
        self,
        job: Raw,
        attempts: list[Raw],
        status: str,
        selected: str | None,
        retry_cause: str | None,
    ) -> None:
        """pairの最終判断をattempt外へ保存する。"""
        replace_json(
            self.output / 'pairs' / str(job['key']) / 'pair_resolution.json',
            {
                'format_version': 1,
                'status': status,
                'selected_attempt': selected,
                'retry_cause': retry_cause,
                'attempts': attempts,
                'updated_at': _now(),
            },
        )

    def _run_one(self, job: Raw) -> None:
        """一序盤を順序実行し、登録した環境原因だけ上限内で再取得する。"""
        existing = self._pair_resolution(job)
        if existing.get('status') in ('eligible_final', 'diagnostic_final', 'retry_limit_reached'):
            return
        pair = self.output / 'pairs' / str(job['key'])
        pair.mkdir(parents=True, exist_ok=True)
        history = list(existing.get('attempts', []))
        if (self.output / 'pause-request.json').exists():
            raise environment.EnvironmentStop('operator_pause_at_pair_boundary')
        if environment.stop_reason(environment.read_power(), POWER):
            raise environment.EnvironmentStop('battery_or_power_safety_stop')
        max_retries = int(cast(Raw, self.config['retry'])['environment_max'])
        retry_cause: str | None = None
        for attempt_index in range(max_retries + 1):
            attempt_root = pair / f'attempt-{attempt_index}'
            cause = self._incomplete_cause(attempt_root, job)
            if cause:
                history.append(
                    {
                        'attempt_index': attempt_index,
                        'status': 'incomplete_environment_retry',
                        'retry_cause': cause,
                    }
                )
                retry_cause = cause
                if attempt_index >= max_retries:
                    self._set_resolution(job, history, 'retry_limit_reached', None, retry_cause)
                    return
                continue
            plan_inputs = {
                'registration_sha256': _sha(self.output / 'registration.json'),
                'job': {key: value for key, value in job.items() if key not in ('entry',)},
                'attempt_index': attempt_index,
                'config_sha256': self.config_sha,
            }
            resume_this = attempt_root.exists()
            if resume_this and not (attempt_root / 'schedule.json').is_file():
                raise ValueError(f'partial_attempt_root_requires_review:{attempt_root}')
            development_pairs.run_pairs(
                attempt_root,
                {str(job['key']): job},
                plan_inputs,
                self._attempt_collect,
                self._verify_attempt,
                workers=1,
                resume=resume_this,
                environment=POWER,
            )
            row = self._completed_attempt(attempt_root, job)
            if row is None:
                raise ValueError('candidate_c_completed_attempt_missing')
            report_path = Path(str(row['path'])) / 'report.json'
            environment_path = Path(str(row['path'])) / 'environment.json'
            if row.get('eligible'):
                history.append(
                    {
                        'attempt_index': attempt_index,
                        'status': 'eligible',
                        'report_sha256': _sha(report_path),
                        'environment_sha256': _sha(environment_path),
                    }
                )
                self._set_resolution(job, history, 'eligible_final', str(row['attempt']), None)
                return
            environment_record = cast(Raw, row['environment'])
            report = cast(Raw, row['report'])
            cause = _retry_cause(environment_record, report)
            history.append(
                {
                    'attempt_index': attempt_index,
                    'status': 'environment_ineligible' if cause else 'diagnostic_final',
                    'retry_cause': cause,
                    'report_sha256': _sha(report_path),
                    'environment_sha256': _sha(environment_path),
                }
            )
            if cause is None:
                self._set_resolution(job, history, 'diagnostic_final', None, 'not_retryable')
                return
            retry_cause = cause
            if attempt_index >= max_retries:
                self._set_resolution(job, history, 'retry_limit_reached', None, retry_cause)
                return
        self._set_resolution(job, history, 'retry_limit_reached', None, retry_cause)

    def _current_counts(self, jobs: Sequence[Raw]) -> tuple[int, int, str | None]:
        """完了pair数・判断済みpair数・次のpair keyを返す。"""
        eligible = 0
        decided = 0
        next_key: str | None = None
        for job in jobs:
            resolution = self._pair_resolution(job)
            status = resolution.get('status')
            if status == 'eligible_final':
                eligible += 1
            if status in ('eligible_final', 'diagnostic_final', 'retry_limit_reached'):
                decided += 1
            elif next_key is None:
                next_key = str(job['key'])
        return eligible, decided, next_key

    def run(self, *, resume: bool = False) -> Raw:
        """登録を照合し、canaryとpair境界停止を守りながら直列取得する。"""
        if resume:
            self._require_registration(resume=True)
        else:
            self.register(resume=False)
            self._require_registration(resume=False)
        verify_git(self.root, self.config['target_commit'])
        jobs = self._jobs()
        frozen, _ = _frozen_info(self.config, self.root, self.output, extract=True)
        self._check_live_launch()
        guard = environment.Environment(self.output, POWER, stage=self.stage)
        launch_identity: Identity | None = None
        try:
            with development_pairs._lease(self.output / 'run.lock'), guard.hold():
                if resume and (self.output / 'pause-request.json').exists():
                    (self.output / 'pause-request.json').unlink()
                current = self.identity_func(os.getpid())
                if current is None:
                    raise ValueError('current_process_identity_unavailable')
                launch_identity = current
                launch_record: Raw = {
                    'pid': os.getpid(),
                    'created': current['created'],
                    'started_at': _now(),
                    'config_sha256': self.config_sha,
                    'registration_sha256': _sha(self.output / 'registration.json'),
                }
                launch_path = self.output / 'launch.json'
                if launch_path.is_file():
                    previous_launch = _read(launch_path)
                    if (
                        previous_launch.get('pid') == os.getpid()
                        and previous_launch.get('created') == current['created']
                    ):
                        for key in ('log', 'detached', 'argv', 'cwd'):
                            if key in previous_launch:
                                launch_record[key] = previous_launch[key]
                replace_json(launch_path, launch_record)
                _, _, next_key = self._current_counts(jobs)
                self._run_state(
                    'running',
                    current_pair=next_key,
                    completed_pairs=self._current_counts(jobs)[0],
                    pid=os.getpid(),
                )
                a_entry, b_entry, _, _, config_a, config_b = self._entrypoints()
                canary_dir = self.output / 'canary'
                canary_dir.mkdir(parents=True, exist_ok=True)
                config_a_path = canary_dir / 'config-A.json'
                config_b_path = canary_dir / 'config-B.json'
                replace_json(config_a_path, config_a)
                replace_json(config_b_path, config_b)
                reference = self._canary_reference(b_entry, config_b_path)
                self._canary_gate(a_entry, config_a_path, reference, 'startup')
                for job in jobs:
                    if self._pair_resolution(job).get('status') not in (
                        'eligible_final',
                        'diagnostic_final',
                        'retry_limit_reached',
                    ):
                        if (self.output / 'pause-request.json').exists():
                            raise environment.EnvironmentStop('operator_pause_at_pair_boundary')
                        self._canary_gate(a_entry, config_a_path, reference, str(job['key']))
                    self._run_one(job)
                    eligible, _, next_key = self._current_counts(jobs)
                    self._run_state(
                        'running',
                        current_pair=next_key,
                        completed_pairs=eligible,
                        pid=os.getpid(),
                    )
                    if (self.output / 'pause-request.json').exists():
                        raise environment.EnvironmentStop('operator_pause_at_pair_boundary')
                eligible, _, _ = self._current_counts(jobs)
                self._run_state(
                    'completed',
                    current_pair=None,
                    completed_pairs=eligible,
                    pid=os.getpid(),
                )
                replace_json(
                    self.output / 'launch-end.json',
                    {
                        'status': 'completed',
                        'finished_at': _now(),
                        'completed_pairs': eligible,
                    },
                )
        except environment.EnvironmentStop as error:
            replace_json(
                self.output / f'stop-{uuid4().hex[:10]}.json',
                {'reason': str(error), 'at': _now()},
            )
            if resume and str(error) == 'operator_pause_at_pair_boundary':
                # resume実行が消費した一時停止要求は、停止理由をstop記録に残して解除する。
                pause_path = self.output / 'pause-request.json'
                if pause_path.exists():
                    pause_path.unlink()
            eligible, _, next_key = self._current_counts(jobs)
            self._run_state(
                'stopped_safely',
                current_pair=next_key,
                completed_pairs=eligible,
                pid=os.getpid(),
            )
            return {'status': 'stopped_safely', 'reason': str(error), **self.status()}
        except Busy as error:
            raise ValueError(str(error)) from error
        finally:
            if launch_identity is not None:
                self._release_launch(os.getpid(), int(launch_identity['created']))
        return self.status()

    def _release_launch(self, pid: int, created: int) -> None:
        """終了した実行のlaunch記録を履歴へ移し、再開できる状態にする。"""
        path = self.output / 'launch.json'
        if not path.is_file():
            return
        record = _read(path)
        if record.get('pid') != pid or record.get('created') != created:
            return
        history = self.output / 'launch-history'
        history.mkdir(parents=True, exist_ok=True)
        replace_json(history / f'launch-{uuid4().hex[:10]}.json', record)
        path.unlink()

    def status(self) -> Raw:
        """登録・生存PID・pair判断を原ファイルから数えて返す。"""
        registration = self.output / 'registration.json'
        if not registration.is_file():
            return {
                'experiment': self.config.get('experiment'),
                'registered': False,
                'output': str(self.output),
            }
        record = _read(registration)
        opening = cast(Raw, record.get('openings', {}))
        selected = cast(list[str], opening.get('selected_case_ids', []))
        resolutions: dict[str, object] = {}
        eligible = 0
        decided = 0
        next_pair: str | None = None
        for index, case_id in enumerate(selected):
            key = self._pair_key(index, case_id)
            path = self.output / 'pairs' / key / 'pair_resolution.json'
            if path.is_file():
                value = _read(path)
                resolutions[key] = value
                if value.get('status') == 'eligible_final':
                    eligible += 1
                if value.get('status') in (
                    'eligible_final',
                    'diagnostic_final',
                    'retry_limit_reached',
                ):
                    decided += 1
                elif next_pair is None:
                    next_pair = key
            elif next_pair is None:
                next_pair = key
        launch_path = self.output / 'launch.json'
        live = False
        launch: Raw | None = None
        if launch_path.is_file():
            launch = _read(launch_path)
            pid, created = launch.get('pid'), launch.get('created')
            if type(pid) is int and type(created) is int:
                current = self.identity_func(pid)
                live = current is not None and current.get('created') == created
        state_path = self.output / 'run-state.json'
        state = _read(state_path) if state_path.is_file() else None
        return {
            'experiment': record.get('experiment'),
            'registered': True,
            'campaign': str(self.output),
            'planned_pairs': len(selected),
            'planned_games': len(selected) * 2,
            'eligible_pairs': eligible,
            'decided_pairs': decided,
            'next_pair': next_pair,
            'pause_requested': (self.output / 'pause-request.json').exists(),
            'live': live,
            'launch': launch,
            'run_state': state,
            'pair_resolution': resolutions,
        }

    def pause(self) -> Raw:
        """現在のpairが終わった境界で止める要求を保存する。"""
        if not (self.output / 'registration.json').is_file():
            raise ValueError('candidate_c_registration_required')
        replace_json(
            self.output / 'pause-request.json',
            {'request': 'stop after current pair', 'time': _now()},
        )
        return self.status()

    def _verified_rows(self) -> tuple[list[Raw], list[Raw]]:
        """登録済み全pairを再検証し、行と未完了理由を返す。"""
        registration = self._require_registration(resume=False)
        selected = cast(list[str], cast(Raw, registration['openings'])['selected_case_ids'])
        rows: list[Raw] = []
        missing: list[Raw] = []
        for index, case_id in enumerate(selected):
            key = self._pair_key(index, case_id)
            job = {'key': key, 'index': index, 'case_id': case_id}
            resolution = self._pair_resolution(job)
            if resolution.get('status') != 'eligible_final':
                missing.append({'pair': key, 'status': resolution.get('status', 'missing')})
                continue
            attempt_index = next(
                (
                    item.get('attempt_index')
                    for item in resolution.get('attempts', [])
                    if item.get('status') == 'eligible'
                ),
                None,
            )
            if type(attempt_index) is not int:
                raise ValueError(f'candidate_c_selected_attempt_missing:{key}')
            attempt_root = self.output / 'pairs' / key / f'attempt-{attempt_index}'
            row = self._completed_attempt(attempt_root, job)
            if row is None:
                raise ValueError(f'candidate_c_eligible_attempt_missing:{key}')
            rows.append(row)
        return rows, missing

    def _resolution_summary(self, selected: Sequence[str], rows: Sequence[Raw]) -> Raw:
        """pair判断・環境原因のラベル数と実際のエラー記録数を分けて集計する。"""
        statuses: Counter[str] = Counter()
        retry_causes: Counter[str] = Counter()
        fault_labels: Counter[str] = Counter()
        real_errors = 0
        for index, case_id in enumerate(selected):
            key = self._pair_key(index, case_id)
            resolution = self._pair_resolution({'key': key})
            status = str(resolution.get('status', 'missing'))
            statuses[status] += 1
            if status != 'eligible_final':
                fault_labels[f'pair_status:{status}'] += 1
            cause = resolution.get('retry_cause')
            if isinstance(cause, str) and cause:
                retry_causes[cause] += 1
                fault_labels[f'retry_cause:{cause}'] += 1
            pair = self.output / 'pairs' / key
            if not pair.is_dir():
                continue
            real_errors += len(list(pair.glob('attempt-*/error.json')))
            for report_path in sorted(pair.glob('attempt-*/report.json')):
                report = _read(report_path)
                games = report.get('games')
                if not isinstance(games, list):
                    continue
                for game in games:
                    if isinstance(game, dict) and (
                        game.get('error') is not None
                        or game.get('game_status') != 'complete'
                        or game.get('protocol_status') != 'verified'
                    ):
                        real_errors += 1
        for row in rows:
            environment_record = cast(Raw, row['environment'])
            blockers = environment_record.get('blockers', [])
            if isinstance(blockers, list):
                for blocker in blockers:
                    fault_labels[f'environment:{blocker}'] += 1
        return {
            'pair_status_counts': dict(sorted(statuses.items())),
            'retry_causes': dict(sorted(retry_causes.items())),
            'fault_labels': dict(sorted(fault_labels.items())),
            'fault_label_total': sum(fault_labels.values()),
            'real_error_count': real_errors,
        }

    def _markdown(self, result: Raw) -> str:
        """analysis.jsonから再利用できる決定的な日本語Markdownを組み立てる。"""
        lines = [
            f'# {self.markdown_label} 独立評価集計: {result.get("experiment")}',
            '',
            f'- status: `{result.get("status")}`',
            f'- qualified: `{result.get("qualified")}`',
            '',
            '## 判定基準',
        ]
        criterion = result.get('criterion')
        if isinstance(criterion, dict):
            for name, value in cast(dict[str, object], criterion).items():
                lines.append(f'- `{name}`: `{value}`')
        else:
            lines.append(f'- reason: `{result.get("reason")}`')
        statistics_value = result.get('statistics')
        if isinstance(statistics_value, dict):
            lines.extend(
                [
                    '',
                    '## 主指標',
                    f'- point_rate: `{statistics_value.get("point_rate")}`',
                    f'- interval: `{statistics_value.get("interval")}`',
                    f'- mean_margin: `{statistics_value.get("mean_margin")}`',
                    f'- margin_interval: `{statistics_value.get("margin_interval")}`',
                    f'- pair_count: `{statistics_value.get("pair_count")}`',
                ]
            )
        diagnostics = result.get('diagnostics')
        if isinstance(diagnostics, dict):
            lines.extend(['', '## 診断と環境', f'- {diagnostics}'])
        lines.append('')
        return '\n'.join(lines)

    def _emit_analysis(self, result: Raw, *, write: bool) -> Raw:
        """analysis.jsonとanalysis.mdを保存する。write=Falseは再集計比較用。"""
        if not write:
            return result
        self.output.mkdir(parents=True, exist_ok=True)
        replace_json(self.output / 'analysis.json', result)
        with (self.output / 'analysis.md').open('w', encoding='utf-8', newline='\n') as stream:
            stream.write(self._markdown(result))
        return result

    def analyze(self, *, write: bool = True) -> Raw:
        """原報告だけから全軸資格・50 pair bootstrap・採用基準を再構築する。"""
        registration = self._require_registration(resume=False)
        selected = cast(list[str], cast(Raw, registration['openings'])['selected_case_ids'])
        rows, missing = self._verified_rows()
        diagnostics = self._resolution_summary(selected, rows)
        if missing:
            return self._emit_analysis(
                {
                    'format_version': 1,
                    'experiment': self.config['experiment'],
                    'profile': 'confirmatory-time',
                    'source_schema': 5,
                    'status': 'incomplete',
                    'qualified': False,
                    'decision': 'undetermined',
                    'verified_pairs': len(rows),
                    'planned_pairs': FORMAL_PAIRS,
                    'missing': missing,
                    'reasons': ['all_registered_pairs_and_games_required'],
                    'diagnostics': diagnostics,
                },
                write=write,
            )
        games: list[Raw] = []
        axes: list[Raw] = []
        safety_faults: list[Raw] = []
        for row in rows:
            inspection = cast(Raw, row['inspection'])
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
                return self._emit_analysis(
                    {
                        'format_version': 1,
                        'experiment': self.config['experiment'],
                        'profile': 'confirmatory-time',
                        'source_schema': 5,
                        'status': 'ineligible',
                        'qualified': False,
                        'decision': 'undetermined',
                        'reason': 'schema5_or_full_axis_verification_failed',
                        'axes': axes,
                        'diagnostics': diagnostics,
                    },
                    write=write,
                )
            eligible, reason = analysis.statistical_eligibility(cast(Any, row['report']))
            if not eligible:
                return self._emit_analysis(
                    {
                        'format_version': 1,
                        'experiment': self.config['experiment'],
                        'profile': 'confirmatory-time',
                        'source_schema': 5,
                        'status': 'ineligible',
                        'qualified': False,
                        'decision': 'undetermined',
                        'reason': reason,
                        'axes': axes,
                        'diagnostics': diagnostics,
                    },
                    write=write,
                )
            games.extend(cast(list[Raw], inspection['derived']['games']))
            blockers = set(cast(Raw, row['environment']).get('blockers', [])) - {'cpu_unstable'}
            if blockers:
                safety_faults.append({'attempt': row['attempt'], 'blockers': sorted(blockers)})
        opening = self._openings()
        stats = cast(
            Raw,
            harness_statistics.estimate_pair_scores_bootstrap(
                cast(Any, games),
                int(opening['population_size']),
                confidence=FORMAL_CONFIDENCE,
                seed=int(opening['bootstrap_seed']),
                replicates=FORMAL_REPLICATES,
                expected_pair_count=FORMAL_PAIRS,
                expected_case_ids=[
                    case_id
                    for case_id in cast(
                        list[str],
                        cast(Raw, opening['selection_manifest'])['selected_case_ids'],
                    )
                ],
            ),
        )
        if stats.get('status') != 'computed':
            return self._emit_analysis(
                {
                    'format_version': 1,
                    'experiment': self.config['experiment'],
                    'profile': 'confirmatory-time',
                    'source_schema': 5,
                    'status': 'ineligible',
                    'qualified': False,
                    'decision': 'undetermined',
                    'reason': stats.get('reason'),
                    'statistics': stats,
                    'diagnostics': diagnostics,
                },
                write=write,
            )
        if type(stats.get('point_rate')) not in (int, float) or type(
            stats.get('mean_margin')
        ) not in (int, float):
            return self._emit_analysis(
                {
                    'format_version': 1,
                    'experiment': self.config['experiment'],
                    'profile': 'confirmatory-time',
                    'source_schema': 5,
                    'status': 'ineligible',
                    'qualified': False,
                    'decision': 'undetermined',
                    'reason': 'aggregate_point_estimates_unavailable',
                    'statistics': stats,
                    'diagnostics': diagnostics,
                },
                write=write,
            )
        thresholds = cast(Raw, self.config['analysis'])
        score = float(stats['point_rate'])
        margin = float(stats['mean_margin'])
        score_interval = cast(Raw, stats['interval'])
        margin_interval = cast(Raw, stats['margin_interval'])
        criterion = {
            'score_rate_at_least_configured_minimum': score >= float(thresholds['point_rate_min']),
            'score_interval_lower_above_configured_minimum': score_interval['lower']
            > float(thresholds['interval_lower_min']),
            'mean_margin_above_configured_minimum': margin > float(thresholds['mean_margin_min']),
            'margin_interval_lower_above_configured_minimum': margin_interval['lower']
            > float(thresholds['margin_interval_lower_min']),
            'all_schema5_reports_fully_verified': True,
            'protocol_and_budget_verified': all(
                all(value == 'verified' for value in axis.values()) for axis in axes
            ),
            'all_pairs_and_games_present': len(rows) == FORMAL_PAIRS and len(games) == FORMAL_GAMES,
            'environment_safe': not safety_faults,
        }
        qualified = all(criterion.values())
        result: Raw = {
            'format_version': 1,
            'experiment': self.config['experiment'],
            'profile': 'confirmatory-time',
            'source_schema': 5,
            'status': 'qualified_for_review' if qualified else 'not_qualified',
            'qualified': qualified,
            'decision': 'undetermined',
            'criterion': criterion,
            'statistics': stats,
            'verified_pair_count': len(rows),
            'verified_game_count': len(games),
            'axis_statuses': axes,
            'environment_faults': safety_faults,
            'diagnostics': diagnostics,
            'source_reports': [],
            'memory_records': [
                {
                    'attempt': row['attempt'],
                    'memory': _read(Path(str(row['path'])) / 'memory.json')
                    if (Path(str(row['path'])) / 'memory.json').is_file()
                    else None,
                }
                for row in rows
            ],
        }
        sources: list[Raw] = []
        for row in rows:
            sources.append(
                {
                    'attempt': row['attempt'],
                    'report_sha256': _sha(Path(str(row['path'])) / 'report.json'),
                    'environment_sha256': _sha(Path(str(row['path'])) / 'environment.json'),
                }
            )
        result['source_reports'] = sources
        return self._emit_analysis(result, write=write)

    def verify_analysis(self) -> Raw:
        """保存済み集計を原証拠から再集計し、analysis.jsonとanalysis.mdの一致を確認する。"""
        analysis_path = self.output / 'analysis.json'
        markdown_path = self.output / 'analysis.md'
        if not analysis_path.is_file() or not markdown_path.is_file():
            raise ValueError('candidate_c_analysis_missing')
        stored = _read(analysis_path)
        recomputed = self.analyze(write=False)
        if stored != recomputed:
            raise ValueError('candidate_c_analysis_reproduction_mismatch')
        if markdown_path.read_text(encoding='utf-8') != self._markdown(recomputed):
            raise ValueError('candidate_c_analysis_markdown_reproduction_mismatch')
        return {
            'verified': True,
            'analysis_sha256': _sha(analysis_path),
            'analysis_markdown_sha256': _sha(markdown_path),
        }

    def inventory(self) -> Raw:
        """出力全体のファイル名・bytes・SHA-256を監査用に保存する。"""
        if not self.output.is_dir():
            raise ValueError('candidate_c_output_missing')
        path = self.output / 'evidence-inventory.json'
        entries: list[Raw] = [
            {
                'path': item.relative_to(self.output).as_posix(),
                'bytes': item.stat().st_size,
                'sha256': _sha(item),
            }
            for item in _tree_files(self.output)
            if item != path
        ]
        result = {
            'format_version': 1,
            'experiment': self.config.get('experiment'),
            'created_at': _now(),
            'file_count': len(entries),
            'total_bytes': sum(entry['bytes'] for entry in entries),
            'files': entries,
        }
        replace_json(path, result)
        return result

    def verify_inventory(self) -> Raw:
        """保存済みinventoryと現在の出力ファイルのbytes・SHA-256を照合する。"""
        path = self.output / 'evidence-inventory.json'
        if not path.is_file():
            raise ValueError('candidate_c_inventory_missing')
        record = _read(path)
        raw_files = record.get('files')
        if not isinstance(raw_files, list):
            raise ValueError('candidate_c_inventory_shape_invalid')
        expected: dict[str, Raw] = {}
        for item in raw_files:
            if not isinstance(item, dict):
                raise ValueError('candidate_c_inventory_shape_invalid')
            relative = str(item.get('path'))
            expected[relative] = item
        actual = {
            item.relative_to(self.output).as_posix(): item
            for item in _tree_files(self.output)
            if item != path
        }
        problems: list[str] = []
        for name in sorted(set(expected) - set(actual)):
            problems.append(f'missing:{name}')
        for name in sorted(set(actual) - set(expected)):
            problems.append(f'extra:{name}')
        for name in sorted(set(actual) & set(expected)):
            item = expected[name]
            size = actual[name].stat().st_size
            if item.get('bytes') != size or item.get('sha256') != _sha(actual[name]):
                problems.append(f'changed:{name}')
        if problems:
            raise ValueError('candidate_c_evidence_corruption:' + ','.join(problems[:5]))
        if record.get('file_count') != len(expected) or record.get('total_bytes') != sum(
            actual[name].stat().st_size for name in actual
        ):
            raise ValueError('candidate_c_inventory_totals_mismatch')
        return {
            'verified': True,
            'file_count': len(expected),
            'inventory_sha256': _sha(path),
        }

    def _archive_paths(self) -> tuple[Path, Path]:
        """原証拠アーカイブとsidecar記録の保存先を返す。"""
        parent = self.output.parent
        return (
            parent / f'{self.output.name}-evidence.tar.gz',
            parent / f'{self.output.name}-evidence-archive.json',
        )

    def archive(self) -> Raw:
        """inventory済み出力を決定的なtar.gzへまとめ、SHA-256記録と検証を保存する。"""
        self.verify_inventory()
        inventory_path = self.output / 'evidence-inventory.json'
        record = _read(inventory_path)
        raw_files = record.get('files')
        if not isinstance(raw_files, list):
            raise ValueError('candidate_c_inventory_shape_invalid')
        names = sorted(str(cast(Raw, item)['path']) for item in raw_files)
        archive_path, sidecar_path = self._archive_paths()
        if archive_path.exists() or sidecar_path.exists():
            raise ValueError('candidate_c_evidence_archive_already_exists')
        buffer = io.BytesIO()
        with gzip.GzipFile(filename='', mode='wb', fileobj=buffer, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode='w') as tar:
                for name in [*names, 'evidence-inventory.json']:
                    data = (self.output / name).read_bytes()
                    info = tarfile.TarInfo(name=name)
                    info.size = len(data)
                    info.mtime = 0
                    info.mode = 0o644
                    info.uid = 0
                    info.gid = 0
                    info.uname = ''
                    info.gname = ''
                    tar.addfile(info, io.BytesIO(data))
        payload_bytes = buffer.getvalue()
        with archive_path.open('xb') as stream:
            stream.write(payload_bytes)
        payload: Raw = {
            'format_version': 1,
            'experiment': self.config.get('experiment'),
            'archive': (
                archive_path.relative_to(self.root).as_posix()
                if archive_path.is_relative_to(self.root)
                else str(archive_path)
            ),
            'sha256': sha256(payload_bytes).hexdigest(),
            'bytes': len(payload_bytes),
            'file_count': len(names) + 1,
            'inventory_sha256': _sha(inventory_path),
            'created_at': _now(),
        }
        replace_json(sidecar_path, payload)
        verification = self.verify_archive()
        return {**payload, 'verified': verification['verified']}

    def verify_archive(self) -> Raw:
        """アーカイブのSHA-256と全メンバーのbytes・SHA-256をinventoryと照合する。"""
        archive_path, sidecar_path = self._archive_paths()
        if not archive_path.is_file() or not sidecar_path.is_file():
            raise ValueError('candidate_c_evidence_archive_missing')
        record = _read(sidecar_path)
        if _sha(archive_path) != record.get('sha256'):
            raise ValueError('candidate_c_evidence_archive_hash_changed')
        inventory_path = self.output / 'evidence-inventory.json'
        if not inventory_path.is_file():
            raise ValueError('candidate_c_inventory_missing')
        if _sha(inventory_path) != record.get('inventory_sha256'):
            raise ValueError('candidate_c_inventory_changed_after_archive')
        inventory = _read(inventory_path)
        raw_files = inventory.get('files')
        if not isinstance(raw_files, list):
            raise ValueError('candidate_c_inventory_shape_invalid')
        expected = {str(cast(Raw, item)['path']): cast(Raw, item) for item in raw_files}
        expected_names = set(expected) | {'evidence-inventory.json'}
        with tarfile.open(archive_path, 'r:gz') as tar:
            members = tar.getmembers()
            names = [member.name for member in members]
            if len(names) != len(set(names)) or set(names) != expected_names:
                raise ValueError('candidate_c_evidence_archive_members_mismatch')
            for member in members:
                if not member.isfile():
                    raise ValueError('candidate_c_evidence_archive_member_not_file')
                extracted = tar.extractfile(member)
                if extracted is None:
                    raise ValueError('candidate_c_evidence_archive_member_unreadable')
                data = extracted.read()
                if member.name == 'evidence-inventory.json':
                    if data != inventory_path.read_bytes():
                        raise ValueError('candidate_c_archive_inventory_bytes_mismatch')
                else:
                    item = expected[member.name]
                    if len(data) != item.get('bytes') or sha256(data).hexdigest() != item.get(
                        'sha256'
                    ):
                        raise ValueError(f'candidate_c_archive_member_hash_mismatch:{member.name}')
        return {
            'verified': True,
            'archive_sha256': record.get('sha256'),
            'file_count': len(members),
        }


def main(
    *,
    campaign_type: type[Campaign] = Campaign,
    default_config: Path = DEFAULT_CONFIG,
    description: str | None = None,
) -> int:
    """PowerShell用 plan/register/run/resume/status/pause/analyze/archive CLI。"""
    parser = argparse.ArgumentParser(description=description or __doc__)
    parser.add_argument('--config', type=Path, default=default_config)
    parser.add_argument(
        '--resume', action='store_true', help='launchコマンドで既存登録から再開する'
    )
    parser.add_argument(
        'command',
        choices=(
            'plan',
            'register',
            'launch',
            'run',
            'resume',
            'status',
            'pause',
            'analyze',
            'verify-analysis',
            'inventory',
            'verify-inventory',
            'archive',
            'verify-archive',
        ),
    )
    args = parser.parse_args()
    try:
        campaign = campaign_type(args.config)
        if args.command == 'plan':
            result = campaign.plan()
        elif args.command == 'register':
            result = campaign.register()
        elif args.command == 'launch':
            result = campaign.launch(resume=args.resume)
        elif args.command == 'run':
            result = campaign.run()
        elif args.command == 'resume':
            result = campaign.run(resume=True)
        elif args.command == 'status':
            result = campaign.status()
        elif args.command == 'pause':
            result = campaign.pause()
        elif args.command == 'analyze':
            result = campaign.analyze()
        elif args.command == 'verify-analysis':
            result = campaign.verify_analysis()
        elif args.command == 'inventory':
            result = campaign.inventory()
        elif args.command == 'verify-inventory':
            result = campaign.verify_inventory()
        elif args.command == 'archive':
            result = campaign.archive()
        else:
            result = campaign.verify_archive()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError) as error:
        print(f'{type(error).__name__}: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
