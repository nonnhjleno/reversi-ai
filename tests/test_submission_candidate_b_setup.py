"""Candidate-B序盤監査の小さな不変条件を固定する。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import nullcontext

import pytest
from typing import cast

from harness import openings
from tools import submission_candidate_b_setup as setup
from tools import submission_candidate_b as campaign_module
from tools import submission_candidate_b_reregister as replacement


def test_candidate_b_run_rejects_missing_research_full_before_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research Full証拠が無いrun/resumeは登録・起動前に拒否する。"""
    campaign = campaign_module.Campaign.__new__(campaign_module.Campaign)
    campaign.quality_report = None
    monkeypatch.setattr(
        campaign,
        '_register',
        lambda **_kwargs: pytest.fail('品質証拠なしで登録へ進んだ'),
    )

    with pytest.raises(ValueError, match='candidate_b_research_full_quality_evidence_required'):
        campaign.run()


def test_candidate_b_uses_research_full_scope_and_group_for_quality_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Candidate-Bは通常Fullでなく専用research scopeを照合する。"""
    campaign = campaign_module.Campaign.__new__(campaign_module.Campaign)
    campaign.quality_report = tmp_path / 'quality-run'
    observed = {}

    def verify(path, root, *, required_scope, research_group):
        observed.update(
            path=path,
            root=root,
            required_scope=required_scope,
            research_group=research_group,
        )
        return {'scope': required_scope, 'research_group': research_group}

    monkeypatch.setattr(campaign_module.quality, 'verify_quality_report', verify)

    result = campaign._quality_evidence(required=True)

    assert result == {
        'scope': 'research-full',
        'research_group': 'research-candidate-b',
    }
    assert observed == {
        'path': campaign.quality_report,
        'root': campaign_module.ROOT,
        'required_scope': 'research-full',
        'research_group': 'research-candidate-b',
    }


def test_phase7_replay_recovers_the_registered_twelve_placement_orbit() -> None:
    """safe decoderから得た座標を独立refereeで再生し、同じD4 IDを得る。"""
    (population_entry,) = openings.generate_population(1, 12, 81001)['entries']
    moves = [
        (-1, -1) if move['position'] is None else cast(tuple[int, int], move['position'])
        for move in population_entry['moves']
    ]

    assert setup._orbit_after_placements(moves, 12) == population_entry['orbit_id']


def test_phase7_replay_rejects_an_illegal_move() -> None:
    """重複マスを棋譜として受け入れず、監査を失敗させる。"""
    with pytest.raises(ValueError, match='phase7_game_has_illegal_move'):
        setup._orbit_after_placements([(0, 0)], 1)


def test_history_collection_includes_nested_prior_ids() -> None:
    """古い監査形式の配列と通常entryのIDを同じ除外集合へ集める。"""
    case_id = '1' * 64
    orbit_id = '2' * 64
    population_hash = '3' * 64
    cases: set[str] = set()
    orbits: set[str] = set()
    populations: set[str] = set()

    setup._collect_history(
        {
            'case_id': case_id,
            'orbit_id': orbit_id,
            'population_hash': population_hash,
            'prior_case_ids': ['4' * 64],
            'prior_orbits': ['5' * 64],
        },
        cases,
        orbits,
        populations,
    )

    assert cases == {case_id, '4' * 64}
    assert orbits == {orbit_id, '5' * 64}
    assert populations == {population_hash}


def test_historical_source_uses_registered_suffix_after_root_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """移動前の絶対pathに含まれるevaluation_results suffixから履歴を解決する。"""
    root = tmp_path / 'new-assets'
    relative = Path('submission-a/20261213-01/history.json')
    expected = root / relative
    expected.parent.mkdir(parents=True)
    expected.write_text('{}', encoding='utf-8')
    monkeypatch.setenv(setup.research_assets.ROOT_ENV, str(root))
    stale = tmp_path / 'old-checkout' / 'evaluation_results' / relative

    assert setup._resolve_history_source(str(stale)) == expected


def test_subset_recomputes_population_hash_without_changing_purpose() -> None:
    """候補選別後もheld-out属性と内容hashが一致する。"""
    population = openings.generate_population(3, 12, 81002, purpose='held_out')
    result = setup._subset(population, population['entries'][:2])

    assert result['purpose'] == 'held_out'
    assert result['population_size'] == 2
    assert result['population_hash'] == openings.digest(openings._population_content(result))


def test_candidate_b_selection_uses_a_synthetic_registered_population(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """登録hashとselection manifestからheld-out 50件を合成資産で再構成する。"""
    population = openings.generate_population(60, 12, 81004, purpose='held_out')
    selected, manifest = openings.select_entries(population, 50, 81005)
    population_path = tmp_path / 'eligible-population.json'
    population_path.write_text(json.dumps(population), encoding='utf-8')
    config = {
        'openings': {
            'population_path': population_path.name,
            'population_sha256': campaign_module.sha(population_path),
            'population_hash': population['population_hash'],
            'selection_seed': 81005,
            'selection_manifest': manifest,
        }
    }
    monkeypatch.setenv(setup.research_assets.ROOT_ENV, str(tmp_path))

    actual = campaign_module._selected(config)

    assert actual == selected


def test_replacement_excludes_cases_and_d4_orbits_before_sampling() -> None:
    """既使用caseと同じ対称軌道を候補集合から除く。"""
    population = openings.generate_population(4, 12, 81003, purpose='held_out')
    first, second, third, fourth = population['entries']
    remaining = replacement._unused(population['entries'], {first['case_id']}, {second['orbit_id']})
    assert remaining == [third, fourth]


def test_replacement_binds_f_exemption_to_the_verified_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """凍結Fの予算免除は、登録でハッシュを固定した計測入口だけに適用される。"""
    campaign = campaign_module.Campaign.__new__(campaign_module.Campaign)
    campaign.output = tmp_path / 'campaign'
    adapter = tmp_path / 'adapter.py'
    adapter.write_bytes(b'# adapter\n')
    monkeypatch.setattr(campaign_module, 'TRACE_ADAPTER', adapter)
    launchers = tmp_path / 'launchers'
    launchers.mkdir()
    targets = {label: launchers / f'{label}.py' for label in ('MT', 'F')}
    for label, target in targets.items():
        target.write_bytes(label.encode('ascii'))
    hashes = {label: campaign_module.sha(target) for label, target in targets.items()}
    campaign.config = {
        'instrumentation': {
            'adapter_sha256': campaign_module.sha(adapter),
            'entrypoint_sha256': hashes,
            'budgets': list(campaign_module._config_pair(hashes['F'])),
        },
    }
    assert campaign._launchers() == targets
    targets['F'].write_bytes(b'changed')
    with pytest.raises(ValueError, match='candidate_b_trace_launcher_hash_changed:F'):
        campaign._launchers()


def _complete_pair_report() -> dict[str, object]:
    """retry判定に必要な勝敗非依存の完了・protocol情報だけを作る。"""
    return {
        'games': [
            {'game_status': 'complete', 'protocol_status': 'verified', 'error': None},
            {'game_status': 'complete', 'protocol_status': 'verified', 'error': None},
        ]
    }


def test_cpu_ratio_blocker_is_diagnostic_and_never_causes_retry() -> None:
    """P0 CPU比だけでは環境失格にも再試行にもならない。"""
    assert (
        campaign_module._retry_cause({'blockers': ['cpu_unstable']}, _complete_pair_report())
        is None
    )


def test_trace_gate_stops_collection_when_frozen_baseline_lifecycle_is_missing() -> None:
    """Fの対局予算が免除されても、子のtraceなしでは次ペアへ進まない。"""
    report = _complete_pair_report()
    report['determinism'] = {role: {'status': 'verified'} for role in ('A', 'B')}
    for game in report['games']:
        game['players'] = {
            role: {'budget_trace': {'artifact': {'exists': True}}} for role in ('A', 'B')
        }

    campaign_module._require_trace_after_complete_pair(report)
    report['games'][0]['players']['B']['budget_trace']['artifact']['exists'] = False

    with pytest.raises(RuntimeError, match='candidate_b_game_trace_missing:B'):
        campaign_module._require_trace_after_complete_pair(report)


def test_trace_gate_keeps_probe_failures_separate_from_failed_games() -> None:
    """成立ペアのprobe欠損だけを検出し、AI故障の対局は既存の判定に渡す。"""
    report = _complete_pair_report()
    report['determinism'] = {'A': {'status': 'failed'}}

    with pytest.raises(RuntimeError, match='candidate_b_probe_failed:A'):
        campaign_module._require_trace_after_complete_pair(report)

    report['games'][0]['error'] = {'kind': 'timeout'}
    campaign_module._require_trace_after_complete_pair(report)


def test_verified_standby_transition_can_retry_only_without_ai_fault() -> None:
    """standby遷移を客観記録し、同じpairのAI faultは除外しない。"""
    env = {
        'blockers': ['standby_event', 'cpu_unstable'],
        'before': {'events': [{'record': 40}]},
        'after': {'events': [{'record': 41}]},
    }
    assert (
        campaign_module._retry_cause(env, _complete_pair_report()) == 'verified_standby_transition'
    )
    report = _complete_pair_report()
    report['games'][0]['error'] = {'kind': 'timeout', 'command': 'genmove B'}
    assert campaign_module._retry_cause(env, report) is None


def test_verified_power_transition_is_retryable_but_unknown_power_is_not() -> None:
    """AC/batteryなど状態変化だけを再試行し、測定欠損は再試行理由にしない。"""
    env = {
        'blockers': ['mixed_or_unknown_power'],
        'before': {'power': {'source': 'ac', 'power_saver': False}},
        'observations': [{'power': {'source': 'battery', 'power_saver': False}}],
        'after': {'power': {'source': 'battery', 'power_saver': False}},
    }
    assert (
        campaign_module._retry_cause(env, _complete_pair_report())
        == 'verified_power_or_saver_transition'
    )
    env['after'] = {'power': {'source': 'unknown', 'power_saver': None}}
    assert campaign_module._retry_cause(env, _complete_pair_report()) is None


def test_mt_wrapper_accepts_only_the_registered_time_budget(tmp_path: Path) -> None:
    """Candidate-B wrapperだけが登録済みMT時間予算を受け入れ探索設定を保つ。"""
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    output = tmp_path / 'runtime-env.json'
    (runtime / 'reversi.py').write_text(
        "import json, os; open(os.environ['WRAPPER_OUTPUT'], 'w').write(json.dumps({k:v for k,v in os.environ.items() if k.startswith('REVERSI_')}))",
        encoding='utf-8',
    )
    entry = tmp_path / 'MT.py'
    campaign_module._write_mt_entry(
        entry,
        role='A',
        runtime=runtime,
        search_environment={
            'REVERSI_BOARD_BACKEND': 'bitboard',
            'REVERSI_MANUAL_EVALUATION': 'manual-mobility',
            'REVERSI_RESEARCH_DEPTH': 'time',
        },
    )
    config = tmp_path / 'budget.json'
    config.write_text(
        json.dumps(
            {
                'budget': {'kind': 'time', 'limit_ns': 6_500_000_000},
                'search': {'deterministic': False},
            }
        ),
        encoding='utf-8',
    )
    environment = {
        **{key: value for key, value in os.environ.items() if not key.startswith('REVERSI_')},
        'REVERSI_EVAL_CONFIG': str(config),
        'REVERSI_EVAL_TRACE_CONTEXT': json.dumps({'purpose': 'game', 'player': 'A', 'leg': 'A'}),
        'WRAPPER_OUTPUT': str(output),
    }
    result = subprocess.run(
        [sys.executable, str(entry)], env=environment, capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr
    recorded = json.loads(output.read_text(encoding='utf-8'))
    assert recorded['REVERSI_BOARD_BACKEND'] == 'bitboard'
    assert recorded['REVERSI_MANUAL_EVALUATION'] == 'manual-mobility'
    assert recorded['REVERSI_RESEARCH_DEPTH'] == 'time'
    metrics_path = Path(recorded['REVERSI_DEPTH_METRICS'])
    assert metrics_path.parent == tmp_path
    assert metrics_path.name.startswith('search-game-A-A-')
    assert 'REVERSI_EVAL_CONFIG' not in recorded
    config.write_text(json.dumps({'budget': {'kind': 'unknown'}, 'search': {}}), encoding='utf-8')
    output.unlink()
    rejected = subprocess.run(
        [sys.executable, str(entry)], env=environment, capture_output=True, text=True, check=False
    )

    assert rejected.returncode != 0
    assert 'candidate_b_mt_budget_mismatch' in rejected.stderr


def test_mt_search_environment_requires_the_registered_manual_time_profile() -> None:
    """DepthのMTがManual/time以外なら起動profileの作成を拒否する。"""
    assert campaign_module._mt_search_environment({'MT': ['manual', 'time']}) == {
        'REVERSI_BOARD_BACKEND': 'bitboard',
        'REVERSI_MANUAL_EVALUATION': 'manual-mobility',
        'REVERSI_RESEARCH_DEPTH': 'time',
    }
    with pytest.raises(ValueError, match='candidate_b_registered_mt_profile_mismatch'):
        campaign_module._mt_search_environment({'MT': ['manual', '5']})


def _resolution_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    specs: list[tuple[str, bool, dict[str, object], dict[str, object], str | None]],
    status: str,
) -> tuple[object, dict[str, object]]:
    """保存ファイルと照合用reportを作り、resolution検証だけを実行できるfixture。"""
    campaign = campaign_module.Campaign.__new__(campaign_module.Campaign)
    campaign.pairs = tmp_path / 'pairs'
    key = '01-mt-f'
    job: dict[str, object] = {'key': key, 'case_id': 'c' * 64}
    rows: dict[str, dict[str, object]] = {}
    history = []
    for index, (attempt_name, eligible, report, environment_record, retry_cause) in enumerate(
        specs
    ):
        attempt = campaign.pairs / key / f'attempt-{index}' / key / attempt_name
        attempt.mkdir(parents=True)
        (attempt / 'complete.json').write_text('{}', encoding='utf-8')
        report_path = attempt / 'report.json'
        environment_path = attempt / 'environment.json'
        report_path.write_text(json.dumps(report), encoding='utf-8')
        environment_path.write_text(json.dumps(environment_record), encoding='utf-8')
        history.append(
            {
                'attempt_index': index,
                'status': (
                    'eligible'
                    if eligible
                    else 'environment_ineligible'
                    if retry_cause
                    else 'diagnostic_final'
                ),
                'retry_cause': retry_cause,
                'report_sha256': campaign_module.sha(report_path),
                'environment_sha256': campaign_module.sha(environment_path),
            }
        )
        rows[attempt_name] = {
            'attempt': attempt_name,
            'path': str(attempt),
            'eligible': eligible,
            'report': report,
            'environment': environment_record,
        }
    resolution = {
        'pair': key,
        'case_id': job['case_id'],
        'status': status,
        'selected_attempt': specs[-1][0] if status == 'eligible_final' else None,
        'attempts': history,
    }
    monkeypatch.setattr(campaign, '_pair_resolution', lambda _job: resolution)
    monkeypatch.setattr(campaign, '_verify_attempt', lambda attempt, _job: rows[attempt.name])
    return campaign, job


def test_resolution_accepts_retry_only_after_verified_environment_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """最初のpairが客観環境異常なら1回目のeligible再試行を採用できる。"""
    report = _complete_pair_report()
    environment_record = {
        'blockers': ['standby_event'],
        'before': {'events': [{'record': 1}]},
        'after': {'events': [{'record': 2}]},
    }
    campaign, job = _resolution_fixture(
        tmp_path,
        monkeypatch,
        [
            ('first', False, report, environment_record, 'verified_standby_transition'),
            ('second', True, report, {'blockers': []}, None),
        ],
        'eligible_final',
    )

    row = campaign._verify_resolution(job)

    assert row is not None
    assert row['attempt'] == 'second'


def test_resolution_rejects_attempt_one_without_attempt_zero_environment_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """attempt 1だけの証拠から再試行資格を事後的に作れない。"""
    campaign = campaign_module.Campaign.__new__(campaign_module.Campaign)
    campaign.pairs = tmp_path / 'pairs'
    key = '01-mt-f'
    job: dict[str, object] = {'key': key, 'case_id': 'c' * 64}
    attempt = campaign.pairs / key / 'attempt-1' / key / 'second'
    attempt.mkdir(parents=True)
    (attempt / 'complete.json').write_text('{}', encoding='utf-8')
    (attempt / 'report.json').write_text('{}', encoding='utf-8')
    (attempt / 'environment.json').write_text('{}', encoding='utf-8')
    resolution = {
        'pair': key,
        'case_id': job['case_id'],
        'status': 'eligible_final',
        'selected_attempt': 'second',
        'attempts': [
            {
                'attempt_index': 1,
                'status': 'eligible',
                'report_sha256': campaign_module.sha(attempt / 'report.json'),
                'environment_sha256': campaign_module.sha(attempt / 'environment.json'),
            }
        ],
    }
    monkeypatch.setattr(campaign, '_pair_resolution', lambda _job: resolution)

    with pytest.raises(ValueError, match='candidate_b_retry_without_objective_environment_cause'):
        campaign._verify_resolution(job)


def test_resolution_rejects_retry_limit_without_second_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """再試行上限到達は2回目attemptの原証拠がある場合だけ認める。"""
    report = _complete_pair_report()
    environment_record = {
        'blockers': ['standby_event'],
        'before': {'events': [{'record': 1}]},
        'after': {'events': [{'record': 2}]},
    }
    campaign, job = _resolution_fixture(
        tmp_path,
        monkeypatch,
        [('first', False, report, environment_record, 'verified_standby_transition')],
        'retry_limit_reached',
    )

    with pytest.raises(ValueError, match='candidate_b_retry_limit_without_second_attempt'):
        campaign._verify_resolution(job)


def test_incomplete_attempt_retries_only_for_verified_low_battery_stop(tmp_path: Path) -> None:
    """残量しきい値による安全停止は記録から復旧し、AI障害は環境扱いしない。"""
    campaign = campaign_module.Campaign.__new__(campaign_module.Campaign)
    job: dict[str, object] = {'key': '01-mt-f'}
    low_root = tmp_path / 'low'
    low_folder = low_root / '01-mt-f' / 'incomplete'
    low_folder.mkdir(parents=True)
    (low_folder / 'error.json').write_text(
        json.dumps({'error': 'battery_at_or_below_threshold'}), encoding='utf-8'
    )
    (low_folder / 'environment.json').write_text(json.dumps({'blockers': []}), encoding='utf-8')

    assert campaign._incomplete_objective_cause(low_root, job) == 'verified_low_battery_safety_stop'

    ai_root = tmp_path / 'ai'
    ai_folder = ai_root / '01-mt-f' / 'incomplete'
    ai_folder.mkdir(parents=True)
    (ai_folder / 'error.json').write_text(
        json.dumps({'error': 'genmove_timeout'}), encoding='utf-8'
    )
    (ai_folder / 'environment.json').write_text(json.dumps({'blockers': []}), encoding='utf-8')
    with pytest.raises(ValueError, match='incomplete_attempt_is_not_retryable'):
        campaign._incomplete_objective_cause(ai_root, job)


def test_pause_request_is_cleared_on_resume_at_pair_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pause要求を保存し、resumeで解除してpair境界からrunを再開できる。"""
    campaign = campaign_module.Campaign.__new__(campaign_module.Campaign)
    campaign.output = tmp_path
    campaign.registration = tmp_path / 'registration.json'
    campaign.registration.write_text('{}', encoding='utf-8')
    campaign.pause_file = tmp_path / 'pause-request.json'
    campaign.pairs = tmp_path / 'pairs'
    campaign.smoke = True
    campaign.experiment = '20261214-01'
    campaign.jobs = {'01-mt-f': {'key': '01-mt-f'}}
    campaign.pause()
    acquired: list[str] = []
    monkeypatch.setattr(campaign, '_register', lambda *, resume: None)
    monkeypatch.setattr(campaign, '_quality_evidence', lambda *, required: {})
    monkeypatch.setattr(campaign, '_run_one', lambda job: acquired.append(str(job['key'])))
    monkeypatch.setattr(campaign, 'status', lambda: {'status': 'resumed'})

    class Guard:
        def hold(self) -> object:
            return nullcontext()

    monkeypatch.setattr(campaign_module.environment, 'Environment', lambda *args, **kwargs: Guard())
    monkeypatch.setattr(campaign_module.development_pairs, '_lease', lambda _path: nullcontext())

    result = campaign.run(resume=True)

    assert acquired == ['01-mt-f']
    assert not campaign.pause_file.exists()
    assert result['status'] == 'resumed'


def test_registration_seal_requires_published_clean_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """保存監査を再検証し、公開済みclean mainだけを実験前登録へ封印する。"""
    config = tmp_path / 'candidate-b.json'
    config.write_text(json.dumps({'status': 'draft_not_authorized_for_games'}), encoding='utf-8')
    monkeypatch.setattr(setup, 'CONFIG', config)
    monkeypatch.setattr(setup, 'ROOT', tmp_path)
    monkeypatch.setattr(setup, '_resume_saved_audit', lambda: {'audit_sha256': 'a' * 64})
    monkeypatch.setattr(
        setup,
        'subprocess_check_output',
        lambda *args: {
            ('git', 'branch', '--show-current'): 'main',
            ('git', 'rev-parse', 'HEAD'): 'b' * 40,
            ('git', 'rev-parse', 'origin/main'): 'b' * 40,
            ('git', 'status', '--porcelain'): '',
        }[args],
    )

    sealed = setup.seal_registration()

    assert sealed['status'] == 'preregistered'
    assert sealed['source_commit'] == 'b' * 40
    assert sealed['planned_games'] == 100
    assert sealed['production_games_started'] is False
    assert setup.read(config)['status'] == 'preregistered'

    monkeypatch.setattr(
        setup,
        'subprocess_check_output',
        lambda *args: (
            ' M tools/submission_candidate_b.py'
            if args == ('git', 'status', '--porcelain')
            else {
                ('git', 'branch', '--show-current'): 'main',
                ('git', 'rev-parse', 'HEAD'): 'b' * 40,
                ('git', 'rev-parse', 'origin/main'): 'b' * 40,
            }[args]
        ),
    )
    config.write_text(json.dumps({'status': 'draft_not_authorized_for_games'}), encoding='utf-8')
    with pytest.raises(ValueError, match='candidate_b_seal_requires_clean_published_main'):
        setup.seal_registration()
