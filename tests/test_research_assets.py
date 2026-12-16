"""研究資産manifest、asset単位の解決、欠損時の失敗を確認する。"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

import pytest

from tools import research_assets


def test_resolve_asset_prefers_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """環境変数で指定したルートを外部配置より優先する。"""
    path = tmp_path / 'asset.txt'
    path.write_bytes(b'asset')
    monkeypatch.setenv(research_assets.ROOT_ENV, str(tmp_path))
    assert research_assets.resolve_asset('asset.txt') == path


def test_resolve_asset_rejects_registered_hash_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """実体があっても登録hashと異なる場合は別候補へ切り替えない。"""
    path = tmp_path / 'asset.txt'
    path.write_bytes(b'asset')
    monkeypatch.setenv(research_assets.ROOT_ENV, str(tmp_path))
    with pytest.raises(research_assets.AssetResolutionError, match='asset_hash_mismatch'):
        research_assets.resolve_asset('asset.txt', expected_sha256='0' * 64)


def test_resolve_asset_reports_missing_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """どのルートにも無い資産は探索先を含む例外にする。"""
    monkeypatch.setenv(research_assets.ROOT_ENV, str(tmp_path))
    with pytest.raises(research_assets.AssetResolutionError, match='asset_not_found'):
        research_assets.resolve_asset('missing-research-asset-7f3c9a.txt')


@pytest.mark.parametrize('path', ['../outside.zip', 'C:\\outside.zip', '\\\\server\\share.zip'])
def test_asset_requirement_rejects_non_relative_paths(path: str) -> None:
    """manifestにroot外の資産pathを登録させない。"""
    with pytest.raises(research_assets.AssetManifestError, match='invalid_asset_requirement'):
        research_assets.AssetRequirement('external', path, '0' * 64, 'test', 'fixture')


def test_preflight_resolves_assets_from_separate_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別々のrootに置かれた資産をpathとhashごとに独立解決する。"""
    override = tmp_path / 'override'
    external = tmp_path / 'external'
    mirror = tmp_path / 'mirror'
    first = override / 'series-a' / 'asset.txt'
    second = external / 'series-b' / 'asset.txt'
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    first.write_bytes(b'candidate-a')
    second.write_bytes(b'candidate-b')
    monkeypatch.setenv(research_assets.ROOT_ENV, str(override))
    monkeypatch.setattr(research_assets, 'EXTERNAL_ROOT', external)
    monkeypatch.setattr(research_assets, 'MIRROR_ROOT', mirror)
    requirements = (
        research_assets.AssetRequirement(
            'candidate-a',
            'series-a/asset.txt',
            sha256(b'candidate-a').hexdigest(),
            'fixture for first series',
            'synthetic unit-test fixture',
        ),
        research_assets.AssetRequirement(
            'candidate-b',
            'series-b/asset.txt',
            sha256(b'candidate-b').hexdigest(),
            'fixture for second series',
            'synthetic unit-test fixture',
        ),
    )

    resolved = research_assets.preflight_assets(requirements)

    assert resolved == {'candidate-a': first, 'candidate-b': second}


def test_asset_root_checks_only_the_requested_series_markers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別seriesのmarkerを一つのrootへ集約せず、指定marker群だけを検査する。"""
    external = tmp_path / 'external'
    mirror = tmp_path / 'mirror'
    first = external / 'candidate-a' / 'audit.json'
    second = mirror / 'candidate-b' / 'population.json'
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    first.write_text('{}', encoding='utf-8')
    second.write_text('{}', encoding='utf-8')
    monkeypatch.delenv(research_assets.ROOT_ENV, raising=False)
    monkeypatch.setattr(research_assets, 'EXTERNAL_ROOT', external)
    monkeypatch.setattr(research_assets, 'MIRROR_ROOT', mirror)

    assert research_assets.asset_root(('candidate-a/audit.json',)) == external
    assert research_assets.asset_root(('candidate-b/population.json',)) == mirror


def test_manifest_preflight_works_with_clean_asset_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """checkout外の供給rootからmanifestのassetを検証する。"""
    asset_root = tmp_path / 'supplied-assets'
    asset = asset_root / 'frozen' / 'candidate.zip'
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b'public frozen fixture')
    digest = sha256(asset.read_bytes()).hexdigest()
    manifest_path = tmp_path / 'research_assets.json'
    manifest_path.write_text(
        json.dumps(
            {
                'format_version': 1,
                'assets': {
                    'frozen-fixture': {
                        'path': 'frozen/candidate.zip',
                        'sha256': digest,
                        'purpose': 'worker integration fixture',
                        'provenance': 'synthetic unit-test data',
                    }
                },
                'groups': {'ci': ['frozen-fixture']},
                'test_requirements': {'tests/test_worker.py::test_import': ['frozen-fixture']},
            }
        ),
        encoding='utf-8',
    )
    monkeypatch.setenv(research_assets.ROOT_ENV, str(asset_root))

    assert research_assets.preflight_group('ci', manifest_path) == {'frozen-fixture': asset}


def test_preflight_rejects_hash_mismatch_without_falling_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先順位rootのhash不一致を別rootの同名資産で隠さない。"""
    override = tmp_path / 'override'
    external = tmp_path / 'external'
    relative = 'candidate.zip'
    override.mkdir()
    external.mkdir()
    (override / relative).write_bytes(b'changed')
    (external / relative).write_bytes(b'registered')
    monkeypatch.setenv(research_assets.ROOT_ENV, str(override))
    monkeypatch.setattr(research_assets, 'EXTERNAL_ROOT', external)
    monkeypatch.setattr(research_assets, 'MIRROR_ROOT', tmp_path / 'mirror')
    requirement = research_assets.AssetRequirement(
        'frozen',
        relative,
        sha256(b'registered').hexdigest(),
        'worker archive',
        'synthetic fixture',
    )

    with pytest.raises(research_assets.AssetResolutionError, match='asset_hash_mismatch'):
        research_assets.preflight_assets((requirement,))


def test_missing_asset_fails_preflight_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """資産欠損はCLIの終了値1と診断になり、成功扱いされない。"""
    manifest_path = tmp_path / 'research_assets.json'
    manifest_path.write_text(
        json.dumps(
            {
                'format_version': 1,
                'assets': {
                    'required': {
                        'path': 'missing/candidate.zip',
                        'sha256': '0' * 64,
                        'purpose': 'required research input',
                        'provenance': 'synthetic test registration',
                    }
                },
                'groups': {'ci': ['required']},
                'test_requirements': {},
            }
        ),
        encoding='utf-8',
    )
    monkeypatch.setenv(research_assets.ROOT_ENV, str(tmp_path / 'empty'))

    result = research_assets.main(['preflight', '--group', 'ci', '--manifest', str(manifest_path)])

    assert result == 1
    assert 'asset_not_found' in capsys.readouterr().err
