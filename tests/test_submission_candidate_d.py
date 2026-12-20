"""Candidate-Dの入口と正式評価ランナー・準備設定の固有契約を確認する。"""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from reversi_player import candidate_d as runtime_candidate_d
from tools import submission_candidate_c as candidate_c
from tools import submission_candidate_d as candidate_d
from tools import submission_candidate_d_setup as setup_d

ROOT = Path(__file__).resolve().parents[1]


def test_candidate_d_runtime_uses_speed3_s5_and_restores_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Candidate-Dの実行入口が通常制御を保ちs5だけを探索呼び出しへ渡す。"""
    original = runtime_candidate_d.timed_search.search_iterative
    called: list[bool] = []

    def observe() -> None:
        selected = runtime_candidate_d.timed_search.search_iterative
        assert isinstance(selected, partial)
        assert selected.func is original
        assert selected.keywords == {'speed_options': runtime_candidate_d.SPEED_OPTIONS}
        called.append(True)

    monkeypatch.setattr(runtime_candidate_d.reversi, 'main', observe)
    runtime_candidate_d.main()
    assert called == [True]
    assert runtime_candidate_d.timed_search.search_iterative is original


def test_candidate_d_runner_overrides_campaign_identity() -> None:
    """Candidate-Dランナーが研究群・pair規約・出力段階だけを差し替える。"""
    assert candidate_d.Campaign.module == 'tools.submission_candidate_d'
    assert candidate_d.Campaign.research_group == 'research-candidate-d'
    assert candidate_d.Campaign.pair_group == 'd'
    assert candidate_d.Campaign.stage == 'candidate-d'
    assert candidate_d.Campaign.draft_output_root == 'evaluation_results/submission-d/_draft'
    assert candidate_c._pair_key(0, 'abcdef0123456789', candidate_d.Campaign.pair_group) == (
        '01-d-abcdef01'
    )


def test_candidate_d_template_is_rejected_before_registration() -> None:
    """Candidate-Dのdraftテンプレートは正式ゲーム用として受理されない。"""
    campaign = candidate_d.Campaign(setup_d.TEMPLATE, root=ROOT)
    with pytest.raises(ValueError, match='candidate_c_preregistration_status_required'):
        campaign.plan()


def test_candidate_d_seeds_are_distinct_and_unused() -> None:
    """Candidate-Dの4 seedが互いに異なり既存登録設定で未使用である。"""
    seeds = {
        setup_d.GENERATION_SEED,
        setup_d.SELECTION_SEED,
        setup_d.MATCH_SEED,
        setup_d.BOOTSTRAP_SEED,
    }
    assert len(seeds) == 4
    used = candidate_c._used_seeds(ROOT, setup_d.CONFIG)
    assert seeds & used == set()
