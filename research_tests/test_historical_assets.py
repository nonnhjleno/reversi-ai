"""公開・非公開の真正研究資産を用いる、Research Full専用の統合検証。"""

from __future__ import annotations

from tools import research_assets, submission_candidate_b as campaign_module


def test_candidate_b_research_suite_assets_resolve_independently() -> None:
    """Candidate-B suiteが明示した資産だけを個別に解決する。"""
    manifest = research_assets.read_manifest()
    test_ids = research_assets.research_suite_tests('research-candidate-b', manifest)
    resolved = research_assets.preflight_suite('research-candidate-b')

    assert set(resolved) == set(manifest.groups['research-candidate-b'])
    assert set(test_ids) == {
        'research_tests/test_historical_assets.py::'
        'test_candidate_b_research_suite_assets_resolve_independently',
        'research_tests/test_historical_assets.py::'
        'test_registered_candidate_b_campaign_uses_registered_assets',
    }


def test_registered_candidate_b_campaign_uses_registered_assets() -> None:
    """登録されたheld-out母集団と開発Smokeを真正な資産から再現する。"""
    research_assets.preflight_test(
        'research_tests/test_historical_assets.py::'
        'test_registered_candidate_b_campaign_uses_registered_assets'
    )
    campaign = campaign_module.Campaign()
    smoke = campaign_module.Campaign(smoke=True)
    selected = campaign.entries

    assert len(selected) == 50
    assert [item['case_id'] for item in selected] == [
        case_id
        for case_id in campaign.config['openings']['selection_manifest']['selected_case_ids']
    ]
    assert {item['orbit_id'] for item in selected}.isdisjoint(
        {item['orbit_id'] for item in smoke.entries}
    )
