"""Candidate-Eの入口と正式評価ランナー・準備設定の固有契約を確認する。"""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from reversi_player import candidate_e as runtime_candidate_e
from tools import submission_candidate_c as candidate_c
from tools import submission_candidate_d as candidate_d
from tools import submission_candidate_e as candidate_e
from tools import submission_candidate_e_setup as setup_e

ROOT = Path(__file__).resolve().parents[1]


class _FakeModel:
    """探索引数注入を確認するためのL4評価器の代役。"""

    def __call__(self, board: object, turn: str) -> float:
        """葉評価を返す。"""
        return 0.0

    def unrolled(self, board: object, turn: str, move_mask: int) -> float:
        """計算済みマスクを使う葉評価を返す。"""
        return 0.0


def test_candidate_e_runtime_injects_l4_and_speed3_s5_and_restores_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Candidate-Eの実行入口がL4評価器・時間policy・s5 3オプションを渡す。"""
    captured: dict[str, object] = {}
    fake_model = _FakeModel()

    def observe_search(
        rows: object,
        color: str,
        moves: object,
        legal_moves_for: object,
        apply_move: object,
        **kwargs: object,
    ) -> object:
        captured.update(kwargs)
        captured['called'] = [rows, color, moves, legal_moves_for, apply_move]
        return object()

    monkeypatch.setattr(runtime_candidate_e.timed_search, 'search_iterative', observe_search)
    monkeypatch.setattr(runtime_candidate_e, '_load_l4_model', lambda: fake_model)

    def fake_main() -> None:
        selected = runtime_candidate_e.timed_search.search_iterative
        assert selected is not observe_search
        selected(  # type: ignore[operator]
            ['row'],
            'B',
            ((2, 3),),
            lambda _rows, _turn: (),
            lambda rows, _turn, _move: rows,
        )

    monkeypatch.setattr(runtime_candidate_e.reversi, 'main', fake_main)
    runtime_candidate_e.main()

    assert captured['called'] == [
        ['row'],
        'B',
        ((2, 3),),
        captured['called'][3],
        captured['called'][4],
    ]
    assert captured['tt_capacity'] == 0
    assert captured['move_ordering'] == 'adap-d3-ekh-m1'
    assert captured['board_backend'] == 'bitboard'
    assert captured['bitboard_evaluator'] is fake_model
    assert captured['masked_bitboard_evaluator'] == fake_model.unrolled
    assert captured['speed_options'] == (
        'share_leaf_mask',
        'skip_leaf_coordinates',
        'known_coordinate',
    )
    assert captured['limit_ns'] == 6_500_000_000
    policy = captured['policy']
    assert policy is runtime_candidate_e.RESPONSE_POLICY
    assert policy.target_ns == 7_000_000_000
    assert policy.new_depth_margin_ns == 1_000_000_000
    assert policy.stop_margin_ns == 500_000_000
    assert policy.max_depth == 6
    assert policy.research_depth == 'time'
    assert runtime_candidate_e.timed_search.search_iterative is observe_search


def test_candidate_e_l4_loader_rejects_wrong_hash(tmp_path: Path) -> None:
    """L4重みのSHA-256が固定値と異なる場合に読込を拒否する。"""
    path = tmp_path / 'weights.json'
    path.write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='candidate_e_l4_hash_mismatch'):
        runtime_candidate_e._load_l4_model(path)


def test_candidate_e_runner_overrides_campaign_identity() -> None:
    """Candidate-Eランナーが研究群・pair規約・出力段階だけを差し替える。"""
    assert candidate_e.Campaign.module == 'tools.submission_candidate_e'
    assert candidate_e.Campaign.research_group == 'research-candidate-e'
    assert candidate_e.Campaign.pair_group == 'e'
    assert candidate_e.Campaign.stage == 'candidate-e'
    assert candidate_e.Campaign.draft_output_root == 'evaluation_results/submission-e/_draft'
    assert issubclass(candidate_e.Campaign, candidate_d.Campaign)
    assert candidate_c._pair_key(0, 'abcdef0123456789', candidate_e.Campaign.pair_group) == (
        '01-e-abcdef01'
    )


def test_candidate_e_template_is_rejected_before_registration() -> None:
    """Candidate-Eのdraftテンプレートは正式ゲーム用として受理されない。"""
    campaign = candidate_e.Campaign(setup_e.TEMPLATE, root=ROOT)
    with pytest.raises(ValueError, match='candidate_c_preregistration_status_required'):
        campaign.plan()


def test_candidate_e_seeds_are_distinct_and_unused() -> None:
    """Candidate-Eの4 seedが互いに異なり既存登録設定で未使用である。"""
    seeds = {
        setup_e.GENERATION_SEED,
        setup_e.SELECTION_SEED,
        setup_e.MATCH_SEED,
        setup_e.BOOTSTRAP_SEED,
    }
    assert len(seeds) == 4
    used = candidate_c._used_seeds(ROOT, setup_e.CONFIG)
    assert seeds & used == set()


def test_candidate_e_setup_rejects_invalid_experiment_and_seed_reuse() -> None:
    """Candidate-Eの準備入口がexperiment IDとseedの重複を対局前に拒否する。"""
    with pytest.raises(ValueError, match='experiment_id_invalid'):
        setup_e.prepare(experiment='invalid')
    with pytest.raises(ValueError, match='setup_seeds_must_be_distinct'):
        setup_e.prepare(selection_seed=setup_e.GENERATION_SEED)


def test_candidate_e_baseline_launcher_reuses_registered_adapter() -> None:
    """B起動wrapperがCandidate-Dから再利用したアダプターと登録hashを使用する。"""
    adapter = ROOT / 'tools/submission_candidate_d_baseline.py'
    digest = sha256(adapter.read_bytes()).hexdigest()
    template = json.loads(setup_e.TEMPLATE.read_text(encoding='utf-8'))
    assert template['instrumentation']['mode'] == 'native'
    assert template['instrumentation']['baseline_adapter_sha256'] == digest
    if not setup_e.CONFIG.is_file():
        pytest.skip('Candidate-Eの事前登録設定は準備スクリプトで生成する')
    config = json.loads(setup_e.CONFIG.read_text(encoding='utf-8'))
    assert config['instrumentation']['mode'] == 'native'
    assert config['instrumentation']['baseline_adapter_sha256'] == digest
    campaign = candidate_e.Campaign(setup_e.CONFIG, root=ROOT)
    launcher = campaign._baseline_launcher()
    assert launcher is not None
    path, code, resolved_adapter = launcher
    assert path == campaign.output / 'launchers' / 'B.py'
    assert resolved_adapter == adapter
    assert repr(str(adapter)) in code
    assert "context.get('purpose') == 'canary'" in code


def _clean_env() -> dict[str, str]:
    """評価用の環境変数を除いた子プロセス用環境を返す。"""
    env = {key: value for key, value in os.environ.items() if not key.startswith('REVERSI_')}
    env.pop('PYTHONPATH', None)
    return env


def test_candidate_e_eval_modules_import_as_flat_siblings(tmp_path: Path) -> None:
    """平坦展開ではEval-1B評価器が同梱moduleを兄弟importとして解決できる。"""
    source = ROOT / 'reversi_player'
    for name in (
        'ai_engine.py',
        'bitboard.py',
        'eval_1_model.py',
        'eval_1b_sparse.py',
        'manual_evaluation.py',
    ):
        (tmp_path / name).write_bytes((source / name).read_bytes())
    result = subprocess.run(
        [
            sys.executable,
            '-B',
            '-c',
            'import eval_1b_sparse, eval_1_model; print(eval_1b_sparse.SparseModel)',
        ],
        cwd=tmp_path,
        env=_clean_env(),
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() != ''


def test_flat_reversi_delegates_to_sibling_candidate_e(tmp_path: Path) -> None:
    """リポジトリ外の平坦展開ではreversi.pyがcandidate_e.mainへ委譲する。"""
    source = ROOT / 'reversi_player'
    for name in ('ai_engine.py', 'reversi.py', 'search_trace.py', 'timed_search.py'):
        (tmp_path / name).write_bytes((source / name).read_bytes())
    (tmp_path / 'candidate_e.py').write_text(
        'def main():\n    print("candidate-e-flat")\n',
        encoding='utf-8',
    )
    result = subprocess.run(
        [sys.executable, '-B', 'reversi.py'],
        cwd=tmp_path,
        env=_clean_env(),
        input='',
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'candidate-e-flat'


def test_repo_layout_reversi_keeps_candidate_c_default(tmp_path: Path) -> None:
    """リポジトリ配置ではreversi.pyの通常起動既定がCandidate-Cのままである。"""
    package = tmp_path / 'reversi_player'
    package.mkdir()
    (tmp_path / 'pyproject.toml').write_text('[project]\nname = "tmp"\n', encoding='utf-8')
    source = ROOT / 'reversi_player'
    for name in (
        'ai_engine.py',
        'manual_evaluation.py',
        'response_config.json',
        'reversi.py',
        'search_trace.py',
        'timed_search.py',
    ):
        (package / name).write_bytes((source / name).read_bytes())
    (package / 'candidate_e.py').write_text(
        'def main():\n    raise AssertionError("candidate_e must not run")\n',
        encoding='utf-8',
    )
    result = subprocess.run(
        [sys.executable, '-B', str(package / 'reversi.py')],
        cwd=tmp_path,
        env=_clean_env(),
        input='name\nquit\n',
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == 'ranger'
