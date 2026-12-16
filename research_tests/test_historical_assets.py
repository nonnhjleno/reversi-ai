"""公開・非公開の真正研究資産を用いる、Research Full専用の統合検証。"""

from __future__ import annotations

from tools import research_assets, submission_candidate_b as campaign_module


def test_all_registered_historical_markers_resolve_independently() -> None:
    """複数seriesのmarkerを一つのrootに固定せず個別に解決する。"""
    for marker in research_assets.CORE_MARKERS:
        assert research_assets.resolve_asset(marker).is_file()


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
