"""研究資産の解決、manifest検査、およびSHA-256照合を行う。"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import file_digest
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
EXTERNAL_ROOT = ROOT.parent.parent
MIRROR_ROOT = ROOT / 'evaluation_results'
ROOT_ENV = 'REVERSI_RESEARCH_ASSETS'
MANIFEST_PATH = ROOT / 'configs/research_assets.json'

ASSET_SERIES_MARKERS: Mapping[str, tuple[str, ...]] = {
    'candidate-a': (
        'submission-a/20261213-01/opening-audit.json',
        'submission-a/20261213-01/opening-population.json',
        'submission-a/20261213-01/opening-eligible-population.json',
        'submission-a/20261213-01/opening-pools.json',
        'submission-a/20261213-01/p/analysis.json',
    ),
    'candidate-b': (
        'submission-b/20261214-01/eligible-held-out-population.json',
        'submission-b/20261214-01/opening-audit.json',
    ),
    'frozen-candidate': (
        'sb/submissions/phase10b/ranger-phase10b-fixed-bb-d6-20261201-bf84ab2.zip',
    ),
    'depth-runtime': ('depth/20261204-01/runtime/reversi_player/reversi.py',),
    'manual-history': ('manual-a/20261205-01/manual_pairs.py',),
    'phase6-5-supervised': ('phase6-5-supervised-20261118/normalized.jsonl',),
    'phase11-teacher': ('ag/evaluation_results/phase11/nn-a-20261202/teacher.zip',),
}
CORE_MARKERS = tuple(marker for series in ASSET_SERIES_MARKERS.values() for marker in series)
_SHA256_RE = re.compile(r'[0-9a-f]{64}')


class AssetResolutionError(ValueError):
    """研究資産の所在またはhashが登録条件と一致しない。"""


class AssetManifestError(ValueError):
    """研究資産manifestの形式または参照関係が不正である。"""


@dataclass(frozen=True)
class AssetRequirement:
    """個々の研究資産を相対path、hash、用途、由来で識別する。"""

    asset_id: str
    path: str
    sha256: str
    purpose: str
    provenance: str

    def __post_init__(self) -> None:
        normalized = PurePosixPath(self.path.replace('\\', '/'))
        windows_path = PureWindowsPath(self.path)
        if (
            not self.asset_id
            or not self.path
            or normalized.is_absolute()
            or bool(windows_path.drive)
            or '..' in normalized.parts
            or not _SHA256_RE.fullmatch(self.sha256)
            or not self.purpose.strip()
            or not self.provenance.strip()
        ):
            raise AssetManifestError(f'invalid_asset_requirement:{self.asset_id}')


@dataclass(frozen=True)
class AssetManifest:
    """資産登録と、各テスト・研究群から必要資産への参照を保持する。"""

    assets: Mapping[str, AssetRequirement]
    groups: Mapping[str, tuple[str, ...]]
    test_requirements: Mapping[str, tuple[str, ...]]
    research_suites: Mapping[str, tuple[str, ...]]


def roots() -> tuple[Path, ...]:
    """環境変数、外部共通フォルダ、リポジトリ内ミラーの優先順を返す。"""
    values: list[Path] = []
    override = os.environ.get(ROOT_ENV)
    if override:
        values.append(Path(override).expanduser().resolve())
    values.extend((EXTERNAL_ROOT.resolve(), MIRROR_ROOT.resolve()))
    return tuple(dict.fromkeys(values))


def root_hint(markers: tuple[str, ...] = CORE_MARKERS) -> Path:
    """指定markerが最も多いrootを返し、未配置でもコードのimportを可能にする。"""
    candidates = roots()
    return max(candidates, key=lambda root: sum((root / marker).is_file() for marker in markers))


def sha256_file(path: Path) -> str:
    """実ファイルbytesのSHA-256を返す。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def resolve_asset(relative: str | Path, *, expected_sha256: str | None = None) -> Path:
    """研究資産を個別に探し、登録hashがあれば一致を必須にする。"""
    path = Path(relative)
    if expected_sha256 is not None and not _SHA256_RE.fullmatch(expected_sha256):
        raise AssetResolutionError(f'invalid_expected_sha256:{expected_sha256}')
    candidates = (path,) if path.is_absolute() else tuple(root / path for root in roots())
    searched = ', '.join(str(candidate) for candidate in candidates)
    for candidate in candidates:
        if not candidate.is_file():
            continue
        if expected_sha256 is None:
            return candidate
        actual = sha256_file(candidate)
        if actual != expected_sha256:
            raise AssetResolutionError(
                f'asset_hash_mismatch: {candidate} expected={expected_sha256} actual={actual}'
            )
        return candidate
    raise AssetResolutionError(f'asset_not_found: {path}; searched: {searched}')


def asset_root(markers: tuple[str, ...]) -> Path:
    """指定された資産群のmarkerが全て揃うrootを返す。"""
    attempts: list[str] = []
    for root in roots():
        missing = [marker for marker in markers if not (root / marker).is_file()]
        if not missing:
            return root
        attempts.append(f'{root} missing={missing}')
    raise AssetResolutionError('asset_root_not_found: ' + '; '.join(attempts))


def read_manifest(path: Path = MANIFEST_PATH) -> AssetManifest:
    """manifestを読み、資産記述とgroup/test参照の整合性を検査する。"""
    try:
        raw: object = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise AssetManifestError(f'asset_manifest_unreadable:{path}:{error}') from error
    if not isinstance(raw, dict) or raw.get('format_version') != 1:
        raise AssetManifestError(f'unsupported_asset_manifest:{path}')
    raw_assets = raw.get('assets')
    raw_groups = raw.get('groups')
    raw_tests = raw.get('test_requirements')
    raw_suites = raw.get('research_suites', {})
    if (
        not isinstance(raw_assets, dict)
        or not isinstance(raw_groups, dict)
        or not isinstance(raw_tests, dict)
        or not isinstance(raw_suites, dict)
    ):
        raise AssetManifestError(f'incomplete_asset_manifest:{path}')

    assets: dict[str, AssetRequirement] = {}
    for asset_id, value in raw_assets.items():
        if not isinstance(asset_id, str) or not isinstance(value, dict):
            raise AssetManifestError(f'invalid_asset_entry:{asset_id}')
        asset_path = value.get('path')
        digest = value.get('sha256')
        purpose = value.get('purpose')
        provenance = value.get('provenance')
        if (
            not isinstance(asset_path, str)
            or not isinstance(digest, str)
            or not isinstance(purpose, str)
            or not isinstance(provenance, str)
        ):
            raise AssetManifestError(f'incomplete_asset_entry:{asset_id}')
        assets[asset_id] = AssetRequirement(
            asset_id=asset_id,
            path=asset_path,
            sha256=digest,
            purpose=purpose,
            provenance=provenance,
        )

    def references(value: object, label: str) -> tuple[str, ...]:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise AssetManifestError(f'invalid_asset_references:{label}')
        identifiers = tuple(value)
        missing = [identifier for identifier in identifiers if identifier not in assets]
        if missing:
            raise AssetManifestError(f'unknown_asset_references:{label}:{missing}')
        return identifiers

    groups = {name: references(value, f'group:{name}') for name, value in raw_groups.items()}
    test_requirements = {
        name: references(value, f'test:{name}') for name, value in raw_tests.items()
    }
    research_suites: dict[str, tuple[str, ...]] = {}
    for name, value in raw_suites.items():
        if (
            not isinstance(name, str)
            or not isinstance(value, list)
            or not all(isinstance(test_id, str) for test_id in value)
        ):
            raise AssetManifestError(f'invalid_research_suite:{name}')
        research_suites[name] = tuple(value)
    for group, test_ids in research_suites.items():
        if group not in groups or not test_ids or len(test_ids) != len(set(test_ids)):
            raise AssetManifestError(f'invalid_research_suite:{group}')
        if any(test_id not in test_requirements for test_id in test_ids):
            raise AssetManifestError(f'research_suite_test_requirements_missing:{group}')
        suite_assets = {asset_id for test_id in test_ids for asset_id in test_requirements[test_id]}
        if suite_assets != set(groups[group]):
            raise AssetManifestError(f'research_suite_assets_mismatch:{group}')
    return AssetManifest(
        assets=assets,
        groups=groups,
        test_requirements=test_requirements,
        research_suites=research_suites,
    )


def requirements_for_test(test_id: str, manifest: AssetManifest) -> tuple[AssetRequirement, ...]:
    """指定test IDに登録された資産要件を返す。"""
    if test_id not in manifest.test_requirements:
        raise AssetManifestError(f'test_asset_requirements_missing:{test_id}')
    return tuple(manifest.assets[asset_id] for asset_id in manifest.test_requirements[test_id])


def preflight_assets(requirements: Iterable[AssetRequirement]) -> dict[str, Path]:
    """指定資産をそれぞれ独立に解決し、全ての欠損/hash不一致を報告する。"""
    resolved: dict[str, Path] = {}
    failures: list[str] = []
    seen: set[str] = set()
    for requirement in requirements:
        if requirement.asset_id in seen:
            raise AssetManifestError(f'duplicate_asset_requirement:{requirement.asset_id}')
        seen.add(requirement.asset_id)
        try:
            resolved[requirement.asset_id] = resolve_asset(
                requirement.path, expected_sha256=requirement.sha256
            )
        except AssetResolutionError as error:
            failures.append(f'{requirement.asset_id}: {error}')
    if failures:
        raise AssetResolutionError('asset_preflight_failed:\n  ' + '\n  '.join(failures))
    return resolved


def preflight_group(group: str, manifest_path: Path = MANIFEST_PATH) -> dict[str, Path]:
    """manifestで定義されたgroup全件を事前検査する。"""
    manifest = read_manifest(manifest_path)
    if group not in manifest.groups:
        raise AssetManifestError(f'asset_group_not_found:{group}')
    requirements = tuple(manifest.assets[item] for item in manifest.groups[group])
    return preflight_assets(requirements)


def preflight_test(test_id: str, manifest_path: Path = MANIFEST_PATH) -> dict[str, Path]:
    """manifestでテストに紐付けられた資産を事前検査する。"""
    manifest = read_manifest(manifest_path)
    return preflight_assets(requirements_for_test(test_id, manifest))


def research_suite_tests(group: str, manifest: AssetManifest) -> tuple[str, ...]:
    """研究groupに登録された、資産要件を明示したtest IDを返す。"""
    try:
        return manifest.research_suites[group]
    except KeyError as error:
        raise AssetManifestError(f'research_suite_not_found:{group}') from error


def preflight_suite(group: str, manifest_path: Path = MANIFEST_PATH) -> dict[str, Path]:
    """研究suiteの各test要件を個別に照合し、必要資産を解決する。"""
    manifest = read_manifest(manifest_path)
    test_ids = research_suite_tests(group, manifest)
    asset_ids = dict.fromkeys(
        asset_id for test_id in test_ids for asset_id in manifest.test_requirements[test_id]
    )
    requirements = tuple(manifest.assets[asset_id] for asset_id in asset_ids)
    return preflight_assets(requirements)


def main(argv: list[str] | None = None) -> int:
    """manifestに登録された資産群を検査し、結果を標準出力へ出す。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('preflight',))
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--group')
    selection.add_argument('--test-id')
    selection.add_argument('--suite')
    parser.add_argument('--manifest', type=Path, default=MANIFEST_PATH)
    args = parser.parse_args(argv)
    try:
        if args.group is not None:
            resolved = preflight_group(args.group, args.manifest)
        elif args.test_id is not None:
            resolved = preflight_test(args.test_id, args.manifest)
        else:
            resolved = preflight_suite(args.suite, args.manifest)
    except (AssetManifestError, AssetResolutionError) as error:
        print(f'research-assets: {error}', file=sys.stderr)
        return 1
    for asset_id, path in resolved.items():
        print(f'{asset_id}: {path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
