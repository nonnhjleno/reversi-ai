"""公開・非公開の真正研究資産を用いる、Research Full専用の統合検証。"""

from __future__ import annotations

import json
from pathlib import Path

from harness import referee
from tools import (
    environment_calibration_measure as calibration,
    research_assets,
    submission_candidate_b as campaign_module,
)


def test_all_registered_historical_markers_resolve_independently() -> None:
    """複数seriesのmarkerを一つのrootに固定せず個別に解決する。"""
    for marker in research_assets.CORE_MARKERS:
        assert research_assets.resolve_asset(marker).is_file()


def test_fixed_worker_matches_candidates_on_distinct_smoke_position() -> None:
    """真正な凍結候補と現行候補が未使用局面で固定深度の値を一致させる。"""
    research_assets.preflight_test(
        'research_tests/test_historical_assets.py::'
        'test_fixed_worker_matches_candidates_on_distinct_smoke_position'
    )
    frozen, _ = calibration._frozen()
    entry = json.loads(calibration.SMOKE_POSITIONS.read_text(encoding='utf-8'))['entries'][0]
    frozen_result = calibration._launch_fixed('F', frozen, entry)
    mt_result = calibration._launch_fixed('MT', frozen, entry)
    for field in ('move', 'value', 'completed_depth', 'nodes', 'leaves'):
        assert frozen_result[field] == mt_result[field]
    assert frozen_result['completed_depth'] == calibration.P2_DEPTH


def test_actual_genmove_smoke_runs_both_candidates_in_separate_processes(
    tmp_path: Path,
) -> None:
    """実設定のMTと凍結Fが別Player processで合法なgenmoveを返す。"""
    research_assets.preflight_test(
        'research_tests/test_historical_assets.py::'
        'test_actual_genmove_smoke_runs_both_candidates_in_separate_processes'
    )
    frozen, config = calibration._frozen()
    frozen_dir = calibration._extract_frozen(tmp_path, frozen, config)
    entry = json.loads(calibration.SMOKE_POSITIONS.read_text(encoding='utf-8'))['entries'][0]
    traces = tmp_path / 'traces'
    traces.mkdir()
    results = {
        candidate: calibration._player_probe(candidate, entry, frozen_dir, traces, 'test-smoke')
        for candidate in ('F', 'MT')
    }
    assert results['F']['pid'] != results['MT']['pid']
    assert results['F']['depth_metrics'] is None
    assert isinstance(results['MT']['depth_metrics'], dict)
    assert results['MT']['depth_metrics']['completed_depth'] >= 1
    legal = set(referee.legal_moves(entry['board'], entry['to_move']))
    for result in results.values():
        x, y = (int(value) for value in result['response'][0].split())
        assert (x, y) in legal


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
