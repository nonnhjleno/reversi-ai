"""Candidate-Cの事前登録・起動ゲート・安全性・集計・証拠保全を合成データで検証する。"""

from __future__ import annotations

from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
import zipfile
from typing import Any

import pytest

from harness import openings
from tools import experiment_environment as environment
from tools import submission_candidate_c as candidate_c

Raw = dict[str, Any]
ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'benchmark_sets' / 'submission_candidate_c' / 'template.json'


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _base_config(root: Path) -> Raw:
    """形状検証用の最小構成を返す。資産実体は必要に応じてテストが用意する。"""
    source = root / 'candidateA'
    source.mkdir(parents=True, exist_ok=True)
    (source / 'reversi.py').write_text('# synthetic candidate\n', encoding='utf-8')
    manifest = candidate_c._directory_files(source)
    digest = 'a' * 64
    selected_ids = [f'{index:064x}' for index in range(50)]
    selection_manifest: Raw = {
        'format_version': 1,
        'selection_algorithm': 'python_random_sample_without_replacement_v1',
        'selection_seed': 9_100_001,
        'population_hash': digest,
        'population_size': 60,
        'selected_case_ids': selected_ids,
        'sample_size': 50,
    }
    selection_manifest['selection_hash'] = openings.digest(selection_manifest)
    return {
        'format_version': 1,
        'kind': 'submission-candidate-independent-evaluation',
        'status': 'preregistered',
        'experiment': '20261217-01',
        'target_commit': 'b' * 40,
        'candidates': {
            'A': {
                'id': 'adap-d3-ekh-m1',
                'source_root': 'candidateA',
                'entrypoint': 'reversi.py',
                'source_sha256': manifest,
                'external_assets': {},
                'budget': {'kind': 'time', 'limit_ns': 6_500_000_000},
                'search': {'deterministic': False},
                'environment': {'REVERSI_MOVE_ORDERING': 'adap-d3-ekh-m1'},
            },
            'B': {
                'id': 'frozen-submission-phase10b',
                'source_root': None,
                'entrypoint': 'reversi.py',
                'source_sha256': {'reversi.py': digest},
                'external_assets': {},
                'budget': {
                    'kind': 'none',
                    'exemption_reason': '凍結済み提出候補をbaselineとして比較する',
                },
                'search': {},
                'environment': {},
                'frozen': {
                    'kind': 'zip',
                    'path': 'sb/frozen.zip',
                    'sha256': digest,
                    'members': {'reversi.py': digest},
                },
            },
        },
        'instrumentation': {'mode': 'native', 'adapter': None, 'adapter_sha256': None},
        'openings': {
            'population': 'submission-c/20261217-01/held-out-population.json',
            'population_sha256': digest,
            'population_hash': digest,
            'population_size': 60,
            'pair_count': 50,
            'placements': 12,
            'purpose': 'held_out',
            'audit': 'submission-c/20261217-01/opening-audit.json',
            'audit_sha256': digest,
            'selection_seed': 9_100_001,
            'match_seed': 9_100_002,
            'bootstrap_seed': 9_100_003,
            'selection_manifest': selection_manifest,
        },
        'conditions': {
            'profile': 'confirmatory-time',
            'budget_policy': 'baseline-asymmetric',
            'workers': 1,
            'confidence': 0.95,
            'bootstrap_replicates': 20_000,
            'startup_timeout_s': 5.0,
            'command_timeout_s': 1.0,
            'genmove_timeout_s': 10.0,
            'target_s': 7.0,
        },
        'quality': {'report': 'evaluation_results/quality-' + 'c' * 32},
        'canary': {
            'startup_cap_s': 3.0,
            'cpu_cap_s': 0.05,
            'reference_factor': 2.0,
            'retries': 3,
            'retry_wait_s': 30.0,
        },
        'retry': {'environment_max': 1},
        'analysis': {
            'point_rate_min': 0.55,
            'interval_lower_min': 0.5,
            'mean_margin_min': 0.0,
            'margin_interval_lower_min': 0.0,
        },
        'paths': {'output_root': 'evaluation_results/submission-c'},
    }


def _write_synthetic_environment(root: Path, config: Raw) -> Path:
    """合成ZIP・母集合・監査・品質証拠を用意し、research asset rootを返す。"""
    assets = root / 'assets'
    (assets / 'sb').mkdir(parents=True, exist_ok=True)
    zip_path = assets / 'sb' / 'frozen.zip'
    with zipfile.ZipFile(zip_path, 'w') as archive:
        archive.writestr('reversi.py', '# synthetic frozen baseline\n')
    with zipfile.ZipFile(zip_path) as archive:
        member_sha = sha256(archive.read('reversi.py')).hexdigest()
    frozen = config['candidates']['B']['frozen']
    frozen['path'] = 'sb/frozen.zip'
    frozen['sha256'] = _sha(zip_path)
    frozen['members'] = {'reversi.py': member_sha}
    config['candidates']['B']['source_sha256'] = {'reversi.py': member_sha}

    population = openings.generate_population(52, 12, 9_100_000, purpose='held_out')
    population_dir = assets / 'submission-c' / '20261217-01'
    population_dir.mkdir(parents=True, exist_ok=True)
    population_path = population_dir / 'held-out-population.json'
    population_path.write_text(json.dumps(population), encoding='utf-8', newline='\n')
    selected, manifest = openings.select_entries(population, 50, 9_100_001)
    opening = config['openings']
    opening['population_hash'] = population['population_hash']
    opening['population_size'] = population['population_size']
    opening['population_sha256'] = _sha(population_path)
    opening['selection_manifest'] = manifest
    audit = {
        'eligible_population_sha256': _sha(population_path),
        'selected_case_ids': [entry['case_id'] for entry in selected],
        'selected_overlap_case_count': 0,
        'selected_overlap_d4_count': 0,
    }
    audit_path = population_dir / 'opening-audit.json'
    audit_path.write_text(json.dumps(audit), encoding='utf-8', newline='\n')
    opening['audit_sha256'] = _sha(audit_path)
    return assets


@pytest.fixture
def campaign_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[candidate_c.Campaign, Path]:
    """合成登録可能なCampaignと設定を返す。実在のゲームや独立評価データは使わない。"""
    root = tmp_path / 'repo'
    root.mkdir()
    config = _base_config(root)
    assets = _write_synthetic_environment(root, config)
    monkeypatch.setenv('REVERSI_RESEARCH_ASSETS', str(assets))
    config_path = root / 'config.json'
    config_path.write_text(json.dumps(config), encoding='utf-8', newline='\n')
    monkeypatch.setattr(candidate_c, 'verify_git', lambda _root, _target: 'b' * 40)
    monkeypatch.setattr(
        candidate_c.quality,
        'verify_quality_report',
        lambda *_args, **_kwargs: {
            'scope': 'research-full',
            'research_group': candidate_c.RESEARCH_GROUP,
        },
    )
    campaign = candidate_c.Campaign(config_path, root=root)
    return campaign, assets


def test_template_draft_is_rejected_before_registration(tmp_path: Path) -> None:
    """draftテンプレートのstatusではplan/register/runへ進めない。"""
    campaign = candidate_c.Campaign(TEMPLATE, root=ROOT)
    with pytest.raises(ValueError, match='candidate_c_preregistration_status_required'):
        campaign.plan()
    with pytest.raises(ValueError, match='candidate_c_preregistration_status_required'):
        campaign.register()


def test_template_keeps_formal_conditions_and_candidate_configuration() -> None:
    """テンプレートが正式条件を保持し、候補構成を設定で指定できる。"""
    raw = json.loads(TEMPLATE.read_text(encoding='utf-8'))
    assert raw['status'] == 'draft_not_authorized_for_games'
    assert raw['conditions'] == {
        'profile': 'confirmatory-time',
        'budget_policy': 'baseline-asymmetric',
        'workers': 1,
        'confidence': 0.95,
        'bootstrap_replicates': 20000,
        'startup_timeout_s': 5.0,
        'command_timeout_s': 1.0,
        'genmove_timeout_s': 10.0,
        'target_s': 7.0,
    }
    assert raw['analysis'] == {
        'point_rate_min': 0.55,
        'interval_lower_min': 0.5,
        'mean_margin_min': 0.0,
        'margin_interval_lower_min': 0.0,
    }
    assert raw['openings']['pair_count'] == 50
    assert raw['openings']['placements'] == 12
    assert raw['candidates']['A']['budget']['limit_ns'] == 6_500_000_000
    assert raw['candidates']['A']['environment']['REVERSI_MOVE_ORDERING'] == 'adap-d3-ekh-m1'


@pytest.mark.parametrize(
    ('mutation', 'message'),
    [
        (lambda config: config['analysis'].__setitem__('point_rate_min', 0.5), 'point_rate'),
        (
            lambda config: config['analysis'].__setitem__('interval_lower_min', 0.49),
            'interval_lower',
        ),
        (
            lambda config: config['analysis'].__setitem__('mean_margin_min', -1.0),
            'margin_threshold',
        ),
        (
            lambda config: config['analysis'].__setitem__('margin_interval_lower_min', -0.1),
            'margin_interval',
        ),
        (lambda config: config['conditions'].__setitem__('workers', 2), 'one_worker'),
        (lambda config: config['conditions'].__setitem__('confidence', 0.9), 'confidence'),
        (
            lambda config: config['conditions'].__setitem__('bootstrap_replicates', 1000),
            'bootstrap_replicates',
        ),
        (
            lambda config: config['conditions'].__setitem__('startup_timeout_s', 6.0),
            'timeout_contract',
        ),
        (
            lambda config: config['conditions'].__setitem__('genmove_timeout_s', 11.0),
            'timeout_contract',
        ),
        (
            lambda config: config['candidates']['A']['budget'].__setitem__(
                'limit_ns', 7_000_000_000
            ),
            'safety_margin',
        ),
        (
            lambda config: config['candidates']['A']['budget'].__setitem__(
                'limit_ns', 6_500_000_001
            ),
            'exceeds_formal_contract',
        ),
        (
            lambda config: config['candidates']['A']['search'].__setitem__('deterministic', True),
            'nondeterministic',
        ),
        (lambda config: config['openings'].__setitem__('pair_count', 49), '50_pairs'),
        (lambda config: config['openings'].__setitem__('placements', 8), '50_pairs'),
        (
            lambda config: config['openings'].__setitem__('purpose', 'development'),
            'held_out',
        ),
    ],
)
def test_formal_conditions_are_machine_enforced(
    tmp_path: Path, mutation: Any, message: str
) -> None:
    """正式評価の閾値・workers・時間・pair数を弱める設定を拒否する。"""
    config = _base_config(tmp_path)
    mutation(config)
    with pytest.raises(ValueError, match=message):
        candidate_c._validate_shape(config, tmp_path)


def test_candidate_choice_is_config_driven(tmp_path: Path) -> None:
    """同じコードが候補Aのidと環境設定の差し替えを受け付ける。"""
    config = _base_config(tmp_path)
    candidate_c._validate_shape(config, tmp_path)
    config['candidates']['A']['id'] = 'adap-int-ekh-m1'
    config['candidates']['A']['environment']['REVERSI_MOVE_ORDERING'] = 'adap-int-ekh-m1'
    candidate_c._validate_shape(config, tmp_path)


def test_registration_reproduces_selection_and_uses_research_quality(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """登録は母集合から50件を再構成し、research-candidate-cの品質証拠を要求する。"""
    campaign, _assets = campaign_setup
    observed: dict[str, object] = {}

    def verify(report: Path, root: Path, *, required_scope: str, research_group: str) -> Raw:
        observed.update(
            report=report.name,
            root=root,
            required_scope=required_scope,
            research_group=research_group,
        )
        return {'scope': required_scope, 'research_group': research_group}

    monkeypatch.setattr(candidate_c.quality, 'verify_quality_report', verify)
    payload = campaign.register()
    assert observed['required_scope'] == 'research-full'
    assert observed['research_group'] == 'research-candidate-c'
    assert observed['root'] == campaign.root
    assert len(payload['openings']['selected_case_ids']) == 50
    assert (
        payload['openings']['selected_case_ids']
        == campaign.config['openings']['selection_manifest']['selected_case_ids']
    )
    assert campaign.register() == payload


def test_quality_evidence_failure_blocks_plan_and_register(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research Full証拠の検証失敗を成功扱いにせず起動を拒否する。"""
    campaign, _assets = campaign_setup

    def fail(*_args: object, **_kwargs: object) -> Raw:
        raise ValueError('quality source fingerprint does not match the current source')

    monkeypatch.setattr(candidate_c.quality, 'verify_quality_report', fail)
    with pytest.raises(ValueError, match='fingerprint'):
        campaign.plan()
    with pytest.raises(ValueError, match='fingerprint'):
        campaign.register()
    assert not (campaign.output / 'registration.json').exists()


def test_selection_must_reproduce_from_population_and_seed(
    campaign_setup: tuple[candidate_c.Campaign, Path],
) -> None:
    """登録manifestのselected_case_idsを母集団とseedから再現できなければ拒否する。"""
    campaign, assets = campaign_setup
    population_path = assets / campaign.config['openings']['population']
    population = json.loads(population_path.read_text(encoding='utf-8'))
    manifest = campaign.config['openings']['selection_manifest']
    manifest['selected_case_ids'] = list(reversed(manifest['selected_case_ids']))
    manifest['selection_hash'] = openings.digest(
        {key: value for key, value in manifest.items() if key != 'selection_hash'}
    )
    with pytest.raises(ValueError, match='opening_selection_manifest_does_not_reproduce'):
        campaign._selected_entries()
    assert population['entries']


def test_duplicated_selected_case_is_rejected(
    campaign_setup: tuple[candidate_c.Campaign, Path],
) -> None:
    """選択caseの重複を設定形状で拒否する。"""
    campaign, _assets = campaign_setup
    selected = campaign.config['openings']['selection_manifest']['selected_case_ids']
    selected[1] = selected[0]
    with pytest.raises(ValueError, match='selection_case_ids_invalid'):
        candidate_c._validate_shape(campaign.config, campaign.root)


def test_opening_audit_overlap_rejects_independent_population(
    campaign_setup: tuple[candidate_c.Campaign, Path],
) -> None:
    """登録済みcaseまたはD4軌道と重複する監査結果を拒否する。"""
    campaign, assets = campaign_setup
    audit_path = assets / campaign.config['openings']['audit']
    audit = json.loads(audit_path.read_text(encoding='utf-8'))
    audit['selected_overlap_d4_count'] = 1
    audit_path.write_text(json.dumps(audit), encoding='utf-8')
    campaign.config['openings']['audit_sha256'] = _sha(audit_path)
    with pytest.raises(ValueError, match='independent_openings_overlap_d4_orbit'):
        campaign._selected_entries()


def test_seed_reuse_with_ordering_3_is_rejected(tmp_path: Path) -> None:
    """Ordering-3のseeds辞書にある使用済みseedの再利用を拒否する。"""
    config = _base_config(tmp_path)
    config['openings']['selection_seed'] = 202612160511
    config['openings']['match_seed'] = 202612160531
    config['openings']['bootstrap_seed'] = 202612160533
    with pytest.raises(ValueError, match='candidate_c_seed_reuse'):
        candidate_c._verify_seeds(
            config, ROOT, ROOT / 'configs' / 'ordering_3' / '20261216-04.json'
        )


def test_candidate_source_change_and_frozen_zip_change_are_rejected(
    campaign_setup: tuple[candidate_c.Campaign, Path],
) -> None:
    """source bytes変更と凍結ZIPのhash不一致をそれぞれ拒否する。"""
    campaign, assets = campaign_setup
    source = campaign.root / campaign.config['candidates']['A']['source_root'] / 'reversi.py'
    original = source.read_bytes()
    source.write_bytes(original + b'# changed\n')
    with pytest.raises(ValueError, match='candidates.A_source_manifest_mismatch'):
        candidate_c._verify_source(
            campaign.config['candidates']['A'], campaign.root, label='candidates.A'
        )
    source.write_bytes(original)

    zip_path = assets / campaign.config['candidates']['B']['frozen']['path']
    zip_path.write_bytes(zip_path.read_bytes() + b'changed')
    with pytest.raises(ValueError, match='asset_hash_mismatch'):
        campaign._entrypoints()


def test_ac_policy_is_required_and_ac_violation_is_not_retried(
    tmp_path: Path, campaign_setup: tuple[candidate_c.Campaign, Path]
) -> None:
    """AC必須条件を固定し、虚偽・不明電源とAC違反attemptの自動再試行を拒否する。"""
    assert candidate_c.POWER.require_ac is True
    battery = environment._decode_power(0, 1, 80, 0)
    assert environment.stop_reason(battery, candidate_c.POWER) == 'ac_power_required'
    unknown = {
        **environment._decode_power(2, 255, 255, 255),
    }
    assert environment.stop_reason(unknown, candidate_c.POWER) == 'power_source_unknown'

    campaign, _assets = campaign_setup
    job = {'key': '01-c-12345678'}
    attempt = campaign.output / 'pairs' / job['key'] / 'attempt-0'
    attempt.mkdir(parents=True)
    (attempt / 'error.json').write_text(
        json.dumps({'error': "EnvironmentStop('ac_power_required')"}), encoding='utf-8'
    )
    (attempt / 'environment.json').write_text(
        json.dumps({'require_ac': True, 'stop_reason': 'ac_power_required', 'blockers': []}),
        encoding='utf-8',
    )
    with pytest.raises(ValueError, match='incomplete_attempt_ac_violation_not_retryable'):
        campaign._incomplete_cause(campaign.output / 'pairs' / job['key'], job)
    assert (
        candidate_c._retry_cause(
            {'blockers': ['ac_power_violation', 'cpu_unstable']},
            {
                'games': [{'game_status': 'complete', 'protocol_status': 'verified', 'error': None}]
                * 2
            },
        )
        is None
    )


def test_canary_absolute_and_relative_cpu_degradation_stops(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """起動時間・CPU絶対値・基準比の違反でcanaryが停止する。"""
    campaign, _assets = campaign_setup
    campaign.sleep_func = lambda _seconds: None
    fake = {
        'startup_s': 1.0,
        'cpu_median_s': 0.01,
        'cpu_samples_s': [0.01],
        'error': None,
        'at': '',
    }
    reference = {'median_s': 0.02, 'max_startup_s': 1.0}
    assert candidate_c._canary_faults(
        {**fake, 'startup_s': 3.1}, reference, campaign.config['canary']
    ) == ['startup_slow']
    assert candidate_c._canary_faults(
        {**fake, 'cpu_median_s': 0.051}, reference, campaign.config['canary']
    ) == ['cpu_slow']
    assert candidate_c._canary_faults(
        {**fake, 'cpu_median_s': 0.041}, reference, campaign.config['canary']
    ) == ['cpu_slow_relative']

    calls = {'count': 0}

    def slow_probe(*_args: object, **_kwargs: object) -> Raw:
        calls['count'] += 1
        return {**fake, 'cpu_median_s': 0.2}

    campaign.probe = slow_probe
    candidate_path = campaign.root / 'candidateA' / 'reversi.py'
    config_path = campaign.output / 'config.json'
    with pytest.raises(environment.EnvironmentStop, match='performance_degraded'):
        campaign._canary_gate(candidate_path, config_path, reference, 'pair-01')
    assert calls['count'] == 4


def test_canary_reference_requires_three_good_samples(
    campaign_setup: tuple[candidate_c.Campaign, Path],
) -> None:
    """基準canaryは良好な3件が揃わなければ性能劣化で停止する。"""
    campaign, _assets = campaign_setup
    campaign.sleep_func = lambda _seconds: None
    campaign.probe = lambda *_args, **_kwargs: {
        'startup_s': 4.0,
        'cpu_median_s': 0.01,
        'cpu_samples_s': [0.01],
        'error': None,
        'at': '',
    }
    baseline = campaign.root / 'frozen.py'
    config_path = campaign.output / 'config.json'
    with pytest.raises(environment.EnvironmentStop, match='performance_degraded: reference'):
        campaign._canary_reference(baseline, config_path)


def test_double_launch_is_rejected_and_dead_launch_is_archived(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """生存PIDがある二重起動を拒否し、終了済み記録は履歴へ移す。"""
    campaign, _assets = campaign_setup
    campaign.output.mkdir(parents=True, exist_ok=True)
    launch = campaign.output / 'launch.json'
    launch.write_text(json.dumps({'pid': 12345, 'created': 999}), encoding='utf-8')
    campaign.identity_func = lambda _pid: {'created': 999}
    with pytest.raises(ValueError, match='a_live_candidate_c_run_already_exists'):
        campaign._check_live_launch()
    campaign.identity_func = lambda _pid: None
    campaign._check_live_launch()
    assert list((campaign.output / 'launch-history').glob('launch-*.json'))


def test_completed_pair_is_not_re_executed(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """完了済みpairのresolutionがある場合、取得処理を呼ばずに再利用する。"""
    campaign, _assets = campaign_setup
    job = {'key': '01-c-12345678', 'index': 0, 'case_id': 'c' * 64, 'entry': {}}
    resolution = campaign.output / 'pairs' / job['key'] / 'pair_resolution.json'
    resolution.parent.mkdir(parents=True, exist_ok=True)
    resolution.write_text(
        json.dumps({'status': 'eligible_final', 'attempts': []}), encoding='utf-8'
    )

    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail('completed pair was executed again')

    monkeypatch.setattr(candidate_c.development_pairs, 'run_pairs', fail)
    campaign._run_one(job)


def test_pause_and_resume_keep_completed_pairs(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pair境界のpause要求で安全停止し、resumeで完了pairを重複実行しない。"""
    campaign, _assets = campaign_setup

    class FakeGuard:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.output = campaign.output

        def hold(self) -> Any:
            return nullcontext()

    monkeypatch.setattr(candidate_c.environment, 'Environment', FakeGuard)
    ac = environment._decode_power(1, 1, 100, 0)
    monkeypatch.setattr(candidate_c.environment, 'read_power', lambda: ac)
    campaign.identity_func = lambda _pid: {'created': 777}
    campaign.probe = lambda *_args, **_kwargs: {
        'startup_s': 0.5,
        'cpu_median_s': 0.01,
        'cpu_samples_s': [0.01],
        'error': None,
        'at': '',
    }
    campaign.sleep_func = lambda _seconds: None
    executed: list[str] = []
    pause_on = {'pair': '01'}

    def fake_run_one(job: Raw) -> None:
        resolution_path = campaign.output / 'pairs' / str(job['key']) / 'pair_resolution.json'
        if resolution_path.is_file():
            return
        executed.append(str(job['key']))
        resolution_path.parent.mkdir(parents=True, exist_ok=True)
        resolution_path.write_text(
            json.dumps({'status': 'eligible_final', 'attempts': []}), encoding='utf-8'
        )
        if str(job['key']).startswith(pause_on['pair']):
            campaign.pause()

    monkeypatch.setattr(campaign, '_run_one', fake_run_one)
    first = campaign.run()
    assert first['status'] == 'stopped_safely'
    assert first['reason'] == 'operator_pause_at_pair_boundary'
    assert first['eligible_pairs'] == 1
    assert len(executed) == 1
    assert (campaign.output / 'pause-request.json').exists()

    pause_on['pair'] = '02'
    second = campaign.run(resume=True)
    assert second['status'] == 'stopped_safely'
    assert second['eligible_pairs'] == 2
    assert len(executed) == 2
    assert len(set(executed)) == 2
    assert not (campaign.output / 'pause-request.json').exists()


def _fake_rows(count: int, base: Path, *, budget_status: str = 'verified') -> list[Raw]:
    rows: list[Raw] = []
    for index in range(count):
        attempt = base / f'attempt-{index}'
        attempt.mkdir(parents=True, exist_ok=True)
        (attempt / 'report.json').write_text('{}', encoding='utf-8')
        (attempt / 'environment.json').write_text('{}', encoding='utf-8')
        rows.append(
            {
                'attempt': f'attempt-{index}',
                'path': str(attempt),
                'report': {},
                'inspection': {
                    'status': 'verified',
                    'decoded': {'source_schema': 5},
                    'derived': {'games': [{}, {}]},
                    'population': {'status': 'verified'},
                    'selection': {'status': 'verified'},
                    'coverage': {'status': 'verified'},
                    'gameplay': {'status': 'verified'},
                    'budget': {'status': budget_status},
                    'timing': {'status': 'verified'},
                    'metrics': {'status': 'verified'},
                    'source_consistency': {'status': 'verified'},
                },
                'environment': {'blockers': []},
            }
        )
    return rows


def _prepare_analysis_campaign(
    campaign: candidate_c.Campaign, rows: list[Raw], stats: Raw, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = [f'{index:064x}' for index in range(50)]
    monkeypatch.setattr(
        campaign,
        '_require_registration',
        lambda **_kwargs: {'openings': {'selected_case_ids': selected}},
    )
    monkeypatch.setattr(campaign, '_verified_rows', lambda: (rows, []))
    monkeypatch.setattr(
        campaign,
        '_resolution_summary',
        lambda _selected, _rows: {
            'pair_status_counts': {'eligible_final': 50},
            'fault_labels': {},
            'fault_label_total': 0,
            'real_error_count': 0,
        },
    )
    monkeypatch.setattr(
        candidate_c.analysis, 'statistical_eligibility', lambda _report: (True, None)
    )
    monkeypatch.setattr(
        candidate_c.harness_statistics,
        'estimate_pair_scores_bootstrap',
        lambda *_args, **_kwargs: stats,
    )


def _stats(point_rate: float, lower: float, margin: float, margin_lower: float) -> Raw:
    return {
        'status': 'computed',
        'point_rate': point_rate,
        'interval': {'lower': lower, 'upper': 0.9},
        'mean_margin': margin,
        'margin_interval': {'lower': margin_lower, 'upper': 10.0},
        'pair_count': 50,
    }


def test_analysis_requires_all_axes_and_formal_thresholds(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全軸verifiedと勝点率・区間・石差の厳密な基準を機械判定する。"""
    campaign, _assets = campaign_setup
    base = campaign.output / 'fake-attempts'
    rows = _fake_rows(50, base)
    stats = _stats(0.60, 0.52, 2.0, 0.5)
    _prepare_analysis_campaign(campaign, rows, stats, monkeypatch)
    result = campaign.analyze()
    assert result['qualified'] is True
    assert result['status'] == 'qualified_for_review'
    assert (campaign.output / 'analysis.md').is_file()
    verification = campaign.verify_analysis()
    assert verification['verified'] is True

    boundary = _stats(0.55, 0.5, 0.0, 0.0)
    _prepare_analysis_campaign(campaign, rows, boundary, monkeypatch)
    not_qualified = campaign.analyze()
    assert not_qualified['qualified'] is False
    assert not_qualified['status'] == 'not_qualified'

    budget_failed = _fake_rows(50, base, budget_status='failed')
    _prepare_analysis_campaign(campaign, budget_failed, stats, monkeypatch)
    ineligible = campaign.analyze()
    assert ineligible['qualified'] is False
    assert ineligible['criterion']['protocol_and_budget_verified'] is False

    analysis_path = campaign.output / 'analysis.json'
    stored = json.loads(analysis_path.read_text(encoding='utf-8'))
    stored['statistics']['point_rate'] = 0.99
    analysis_path.write_text(json.dumps(stored), encoding='utf-8')
    with pytest.raises(ValueError, match='candidate_c_analysis_reproduction_mismatch'):
        campaign.verify_analysis()


def test_incomplete_and_diagnostic_evidence_is_not_qualified(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未完了・診断pairを含む結果をformal適格にせず、faultラベルと実エラーを区別する。"""
    campaign, _assets = campaign_setup
    selected = [f'{index:064x}' for index in range(50)]
    monkeypatch.setattr(
        campaign,
        '_require_registration',
        lambda **_kwargs: {'openings': {'selected_case_ids': selected}},
    )
    monkeypatch.setattr(
        campaign,
        '_verified_rows',
        lambda: ([], [{'pair': '01', 'status': 'diagnostic_final'}]),
    )
    pair = campaign.output / 'pairs' / candidate_c._pair_key(0, selected[0])
    attempt = pair / 'attempt-0'
    attempt.mkdir(parents=True)
    (attempt / 'report.json').write_text(
        json.dumps(
            {
                'games': [
                    {
                        'game_status': 'complete',
                        'protocol_status': 'verified',
                        'error': None,
                    }
                ]
            }
        ),
        encoding='utf-8',
    )
    (attempt / 'error.json').write_text(json.dumps({'error': 'protocol failure'}), encoding='utf-8')
    resolution = pair / 'pair_resolution.json'
    resolution.write_text(
        json.dumps({'status': 'diagnostic_final', 'retry_cause': 'not_retryable', 'attempts': []}),
        encoding='utf-8',
    )
    summary = campaign._resolution_summary([selected[0]], [])
    assert summary['real_error_count'] == 1
    assert summary['fault_labels']['pair_status:diagnostic_final'] == 1
    assert summary['fault_label_total'] >= 2
    result = campaign.analyze()
    assert result['status'] == 'incomplete'
    assert result['qualified'] is False
    assert result['missing'][0]['status'] == 'diagnostic_final'


def test_inventory_archive_and_corruption_detection(
    campaign_setup: tuple[candidate_c.Campaign, Path],
) -> None:
    """SHA-256 inventory、archive作成、破損検出を確認する。"""
    campaign, _assets = campaign_setup
    campaign.output.mkdir(parents=True, exist_ok=True)
    (campaign.output / 'sample.json').write_text('{"ok": true}\n', encoding='utf-8')
    inventory = campaign.inventory()
    assert inventory['file_count'] == 1
    assert campaign.verify_inventory()['verified'] is True
    record = campaign.archive()
    assert record['verified'] is True
    assert campaign.verify_archive()['verified'] is True

    (campaign.output / 'sample.json').write_text('{"ok": false}\n', encoding='utf-8')
    with pytest.raises(ValueError, match='candidate_c_evidence_corruption'):
        campaign.verify_inventory()

    archive_path, sidecar_path = campaign._archive_paths()
    archive_path.write_bytes(archive_path.read_bytes() + b'x')
    with pytest.raises(ValueError, match='candidate_c_evidence_archive_hash_changed'):
        campaign.verify_archive()
    sidecar = json.loads(sidecar_path.read_text(encoding='utf-8'))
    assert sidecar['sha256'] == record['sha256']


def test_main_rejects_draft_config_with_nonzero_exit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLIはdraft設定による起動を非0で拒否する。"""
    original = candidate_c.sys.argv
    candidate_c.sys.argv = ['submission_candidate_c.py', '--config', str(TEMPLATE), 'register']
    try:
        code = candidate_c.main()
    finally:
        candidate_c.sys.argv = original
    captured = capsys.readouterr()
    assert code == 1
    assert 'candidate_c_preregistration_status_required' in captured.err
    assert captured.out == ''


def test_draft_config_cannot_launch_or_run() -> None:
    """draftテンプレートは独立起動と実行の入口でも拒否する。"""
    campaign = candidate_c.Campaign(TEMPLATE, root=ROOT)
    with pytest.raises(ValueError, match='candidate_c_preregistration_status_required'):
        campaign.launch(resume=False)
    with pytest.raises(ValueError, match='candidate_c_preregistration_status_required'):
        campaign.run()


def test_launch_starts_detached_process_and_records_launch(
    campaign_setup: tuple[candidate_c.Campaign, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """launchは登録を照合し、独立プロセス起動とログ・PID記録を保存する。"""
    campaign, _assets = campaign_setup
    campaign.identity_func = lambda _pid: {'created': 555}
    spawned: dict[str, Any] = {}

    class FakeProcess:
        pid = 4242

    def fake_child(arguments: list[str], cwd: Path, log: Path, *, detached: bool) -> Raw:
        spawned.update(arguments=arguments, cwd=cwd, log=log, detached=detached)
        log.write_bytes(b'')
        return FakeProcess()

    monkeypatch.setattr(candidate_c, 'child', fake_child)
    payload = campaign.launch(resume=False)
    assert spawned['detached'] is True
    assert spawned['cwd'] == campaign.root
    assert spawned['arguments'][-3:] == ['--config', str(campaign.config_path), 'run']
    assert payload['pid'] == 4242
    assert payload['detached'] is True
    assert str(payload['log']).startswith('evaluation_results/submission-c/20261217-01/logs/')
    assert (campaign.output / 'launch.json').is_file()


def test_power_policy_default_remains_backward_compatible() -> None:
    """既存研究向けの既定PowerPolicyは変更せず、Candidate-CだけACを必須にする。"""
    assert environment.PowerPolicy().require_ac is False
    assert candidate_c.POWER.require_ac is True
    assert candidate_c.POWER.battery_stop_percent == 20


def test_native_candidate_starts_with_registered_time_priority(tmp_path: Path) -> None:
    """計測用の設定と環境変数が競合せず、実プロセスが起動することを確認する。"""
    root = Path(__file__).resolve().parents[1]
    config = _base_config(tmp_path)
    config['candidates']['A'].update(source_root='reversi_player', entrypoint='reversi.py')
    config['candidates']['A']['environment'].update(
        REVERSI_BOARD_BACKEND='bitboard',
        REVERSI_MANUAL_EVALUATION='manual-mobility',
        REVERSI_RESEARCH_DEPTH='time',
    )
    entrypoint = candidate_c._write_launcher(config, root, tmp_path)
    budget, _ = candidate_c._budget_configs(config, '0' * 64)
    path = tmp_path / 'config.json'
    candidate_c.replace_json(path, budget)
    assert budget['search'] == {
        'deterministic': False,
        'board_backend': 'bitboard',
        'manual_evaluation': 'manual-mobility',
        'research_depth': 'time',
        'move_ordering': 'adap-d3-ekh-m1',
    }
    assert candidate_c._protocol_probe(entrypoint, path, role='A')['error'] is None
