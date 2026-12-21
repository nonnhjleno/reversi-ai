"""Candidate-Dの入口と正式評価ランナー・準備設定の固有契約を確認する。"""

from __future__ import annotations

from functools import partial
from hashlib import sha256
import json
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


def test_candidate_d_setup_rejects_invalid_experiment_and_seed_reuse() -> None:
    """Candidate-Dの準備入口がexperiment IDとseedの重複を対局前に拒否する。"""
    with pytest.raises(ValueError, match='experiment_id_invalid'):
        setup_d.prepare(experiment='invalid')
    with pytest.raises(ValueError, match='setup_seeds_must_be_distinct'):
        setup_d.prepare(selection_seed=setup_d.GENERATION_SEED)


def test_candidate_d_baseline_launcher_uses_registered_adapter() -> None:
    """B起動wrapperがCandidate-C用アダプターと登録hashを使用する。"""
    adapter = ROOT / 'tools/submission_candidate_d_baseline.py'
    digest = sha256(adapter.read_bytes()).hexdigest()
    template = json.loads(setup_d.TEMPLATE.read_text(encoding='utf-8'))
    config = json.loads(setup_d.CONFIG.read_text(encoding='utf-8'))
    for value in (template, config):
        assert value['instrumentation']['mode'] == 'native'
        assert value['instrumentation']['baseline_adapter_sha256'] == digest
    campaign = candidate_d.Campaign(setup_d.CONFIG, root=ROOT)
    launcher = campaign._baseline_launcher()
    assert launcher is not None
    path, code, resolved_adapter = launcher
    assert path == campaign.output / 'launchers' / 'B.py'
    assert resolved_adapter == adapter
    assert repr(str(adapter)) in code
    assert "context.get('purpose') == 'canary'" in code
    assert 'submission_candidate_b_preflight.py' not in code


def test_candidate_d_adapter_keeps_frozen_default_profile() -> None:
    """D用アダプターが凍結Candidate-Cの通常起動設定を維持する。"""
    source = (ROOT / 'tools/submission_candidate_d_baseline.py').read_text(encoding='utf-8')
    for required in (
        "timed.load_policy(research_depth='time')",
        'limit_ns=timed.MAX_TIME_BUDGET_NS',
        'tt_capacity=0',
        "move_ordering='adap-d3-ekh-m1'",
        "board_backend='bitboard'",
        "manual='manual-mobility'",
        "if key.startswith('REVERSI_'):",
    ):
        assert required in source
