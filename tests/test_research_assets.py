"""研究資産の解決順と登録hash照合を確認する。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools import research_assets


def test_asset_root_contains_registered_assets() -> None:
    """既定ルートにCandidate-A/Bの必須資産が揃っている。"""
    root = research_assets.asset_root()
    assert (root / 'submission-a/20261213-01/opening-audit.json').is_file()
    assert research_assets.resolve_asset(
        'sb/submissions/phase10b/ranger-phase10b-fixed-bb-d6-20261201-bf84ab2.zip'
    ).is_file()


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
