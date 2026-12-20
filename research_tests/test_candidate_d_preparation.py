"""Candidate-Dの公開資産preflightと凍結比較対象の照合を行うResearch Full専用検証。"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from tools import research_assets, submission_candidate_c as candidate_c
from tools import submission_candidate_d as candidate_d

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'benchmark_sets' / 'submission_candidate_d' / 'template.json'


def test_candidate_d_research_suite_assets_resolve_independently() -> None:
    """Candidate-D suiteが明示した公開資産だけを個別に解決する。"""
    manifest = research_assets.read_manifest()
    test_ids = research_assets.research_suite_tests('research-candidate-d', manifest)
    resolved = research_assets.preflight_suite('research-candidate-d')

    assert set(resolved) == set(manifest.groups['research-candidate-d'])
    assert set(test_ids) == {
        'research_tests/test_candidate_d_preparation.py::'
        'test_candidate_d_research_suite_assets_resolve_independently',
        'research_tests/test_candidate_d_preparation.py::'
        'test_frozen_candidate_c_target_matches_registered_public_asset',
    }


def test_frozen_candidate_c_target_matches_registered_public_asset() -> None:
    """テンプレートの凍結比較対象が公開凍結Candidate-C ZIPと登録hashに一致する。"""
    research_assets.preflight_test(
        'research_tests/test_candidate_d_preparation.py::'
        'test_frozen_candidate_c_target_matches_registered_public_asset'
    )
    manifest = research_assets.read_manifest()
    asset = manifest.assets['candidate-c-frozen-submission']
    template = json.loads(TEMPLATE.read_text(encoding='utf-8'))
    frozen = template['candidates']['B']['frozen']

    assert template['status'] == 'draft_not_authorized_for_games'
    assert frozen['kind'] == 'zip'
    assert frozen['path'] == asset.path
    assert frozen['sha256'] == asset.sha256
    assert frozen['members'] == template['candidates']['B']['source_sha256']
    assert template['candidates']['A']['entrypoint'] == 'candidate_d.py'
    assert template['candidates']['A']['environment'] == {
        'REVERSI_BOARD_BACKEND': 'bitboard',
        'REVERSI_MANUAL_EVALUATION': 'manual-mobility',
        'REVERSI_RESEARCH_DEPTH': 'time',
        'REVERSI_MOVE_ORDERING': 'adap-d3-ekh-m1',
    }
    assert template['paths']['output_root'] == 'evaluation_results/submission-d'
    assert candidate_c.POWER.require_ac is True
    assert candidate_d.Campaign.research_group == 'research-candidate-d'
    assert candidate_d.Campaign.pair_group == 'd'
    path = research_assets.resolve_asset(asset.path, expected_sha256=asset.sha256)
    with ZipFile(path) as archive:
        assert set(archive.namelist()) == set(frozen['members'])
        for name, digest in frozen['members'].items():
            assert sha256(archive.read(name)).hexdigest() == digest
