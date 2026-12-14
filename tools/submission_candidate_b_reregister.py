"""正式計測を確認済みのCandidate-Bを未使用序盤で新規登録する。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import json
import sys
from typing import TYPE_CHECKING, cast

from harness import analysis, openings
from tools.manual_b_backend import Raw, read, sha
from tools.phase7_longrun_os import replace_json
from tools.submission_candidate_b import (
    REPLACEMENT_EXPERIMENT,
    TRACE_ADAPTER,
    Campaign,
    _config_pair,
    _role_records,
    _source_hashes,
)
from tools.submission_candidate_b_setup import (
    A2_CONFIG,
    ASSETS,
    CONFIG,
    OUTPUT,
    PAIR_COUNT,
    ROOT,
    _history,
    _subset,
)

if TYPE_CHECKING:
    from harness.contracts import _SourceReport
    from harness.openings import _OpeningEntry

SELECTION_SEED = 202612140812
MATCH_SEED = 202612140851
BOOTSTRAP_SEED = 202612140833
PREFLIGHT = ASSETS / 'sb/candidate-b-preflight/trace01'
NEW_OUTPUT = ASSETS / 'submission-b' / REPLACEMENT_EXPERIMENT
NEW_CONFIG = CONFIG.with_name(f'{REPLACEMENT_EXPERIMENT}.json')


def _unused(entries: list[_OpeningEntry], cases: set[str], orbits: set[str]) -> list[_OpeningEntry]:
    """完全一致または回転・鏡映で一致する既使用序盤を除く。"""
    return [
        entry
        for entry in entries
        if entry['case_id'] not in cases and entry['orbit_id'] not in orbits
    ]


def _preflight_proof() -> tuple[Raw, Path]:
    """計測コードと凍結候補の同一性、保存された正式証拠の資格を再確認する。"""
    inputs = read(PREFLIGHT / 'inputs.json')
    receipt_path = PREFLIGHT / 'verification.json'
    receipt = read(receipt_path)
    path = PREFLIGHT / 'report.json'
    report = cast('_SourceReport', read(path))
    adapter_hash = sha(TRACE_ADAPTER)
    if (
        inputs['purpose'] != 'development_preflight'
        or inputs['preflight_adapter_sha256'] != adapter_hash
        or inputs['inputs']['registration_sha256'] != sha(CONFIG)
        or receipt['report_sha256'] != sha(path)
        or receipt['pair_eligible'] is not True
        or report['conditions']['evaluation_profile'] != 'confirmatory-time'
        or report['conditions']['budget_policy'] != 'baseline-asymmetric'
        or report['conditions']['games'] != 2
        or any(
            adapter_hash not in [asset['sha256'] for asset in report['targets'][role]['assets']]
            for role in ('A', 'B')
        )
        or not analysis.statistical_eligibility(report)[0]
    ):
        raise ValueError('candidate_b_formal_preflight_evidence_mismatch')
    population = Path(str(report['evidence']['root'])) / 'opening-population.json'
    if openings.load_population(population)['purpose'] != 'development':
        raise ValueError('candidate_b_preflight_opening_is_not_development')
    return {
        'report_sha256': sha(path),
        'verification_sha256': sha(receipt_path),
        'inputs_sha256': sha(PREFLIGHT / 'inputs.json'),
        'storage': PREFLIGHT.relative_to(ASSETS).as_posix(),
        'adapter_sha256': adapter_hash,
    }, population


def register() -> Raw:
    """元の監査済み母集団の未使用部分を固定し、対局を行わず登録する。"""
    if (
        sys.platform != 'win32'
        or sys.version_info[:3] != (3, 13, 5)
        or sys.prefix != sys.base_prefix
    ):
        raise ValueError('direct Windows CPython 3.13.5 is required')
    if NEW_CONFIG.exists() or NEW_OUTPUT.exists():
        raise FileExistsError('replacement_candidate_b_already_prepared')
    old = read(CONFIG)
    previous_population = ASSETS / str(old['openings']['population_path'])
    audit_path = ASSETS / str(old['audit_path'])
    audit = read(audit_path)
    if (
        sha(previous_population) != old['openings']['population_sha256']
        or sha(audit_path) != old['audit_sha256']
        or audit['eligible_file_sha256'] != sha(previous_population)
    ):
        raise ValueError('candidate_b_previous_audited_population_changed')
    population = openings.load_population(previous_population)
    preflight, development_opening = _preflight_proof()
    old_campaign = OUTPUT / 'campaign'
    acquired = sorted((old_campaign / 'pairs').rglob('opening.json'))
    used_entries = [
        entry for path in acquired for entry in openings.load_population(path)['entries']
    ]
    if {entry['case_id'] for entry in used_entries} != set(
        old['openings']['selection_manifest']['selected_case_ids']
    ) or len(acquired) != 53:
        raise ValueError('candidate_b_previous_campaign_inventory_mismatch')
    smoke_paths = sorted(OUTPUT.glob('smoke*/pairs/**/opening.json'))
    smoke_paths.extend((ASSETS / str(old['smoke']['population_path']), development_opening))
    cases, orbits, _, historical_sources = _history()
    if historical_sources != audit['historical_source_hashes']:
        raise ValueError('candidate_b_historical_opening_sources_changed')
    sources = {}
    for path in (*acquired, *smoke_paths):
        sources[path.relative_to(ASSETS).as_posix()] = sha(path)
        for entry in openings.load_population(path)['entries']:
            cases.add(entry['case_id'])
            orbits.add(entry['orbit_id'])
    remaining = _subset(population, _unused(population['entries'], cases, orbits))
    if remaining['population_size'] != population['population_size'] - PAIR_COUNT:
        raise ValueError('candidate_b_replacement_unused_population_unexpected_size')
    selected, manifest = openings.select_entries(remaining, PAIR_COUNT, SELECTION_SEED)

    NEW_OUTPUT.mkdir()
    population_path = NEW_OUTPUT / 'eligible-unplayed-population.json'
    new_audit_path = NEW_OUTPUT / 'opening-audit.json'
    replace_json(population_path, remaining)
    replace_json(
        new_audit_path,
        {
            'experiment': REPLACEMENT_EXPERIMENT,
            'created_at_utc': datetime.now(UTC).isoformat(),
            'parent_experiment': old['experiment'],
            'parent_registration_sha256': sha(CONFIG),
            'parent_audit_sha256': sha(audit_path),
            'parent_population_sha256': sha(previous_population),
            'historical_source_count': len(historical_sources),
            'phase7': audit['phase7'],
            'teacher': audit['teacher'],
            'excluded_opening_sources_sha256': sources,
            'prior_production_attempts_with_openings': len(acquired),
            'prior_production_cases_excluded': PAIR_COUNT,
            'eligible_population_size': remaining['population_size'],
            'eligible_population_sha256': sha(population_path),
            'selected': [{'case_id': e['case_id'], 'orbit_id': e['orbit_id']} for e in selected],
            'selected_overlap_case_count': sum(e['case_id'] in cases for e in selected),
            'selected_overlap_d4_count': sum(e['orbit_id'] in orbits for e in selected),
            'selection_manifest': manifest,
        },
    )
    launchers = NEW_OUTPUT / 'launchers'
    launchers.mkdir()
    runtime = ASSETS / str(read(A2_CONFIG)['depth']['runtime_path'])
    frozen = NEW_OUTPUT / 'campaign/frozen'
    targets = {}
    for role, label, directory in (('A', 'MT', runtime), ('B', 'F', frozen)):
        launcher_path = launchers / f'{label}.py'
        launcher_path.write_bytes(
            (
                'from pathlib import Path\n'
                'import runpy\n'
                f"runpy.run_path({str(TRACE_ADAPTER)!r})['run_child'](Path({str(directory)!r}), {role!r})\n"
            ).encode('utf-8')
        )
        targets[label] = sha(launcher_path)
    old.pop('source_commit', None)
    old.pop('setup_script_sha256', None)
    old.update(
        experiment=REPLACEMENT_EXPERIMENT,
        status='preregistered',
        replaces_for_future_acquisition='20261214-01',
        source_hashes=_source_hashes(),
        registration_tool_sha256=sha(Path(__file__)),
        instrumentation={
            'adapter_sha256': sha(TRACE_ADAPTER),
            'entrypoint_sha256': targets,
            'budgets': list(_config_pair(targets['F'])),
            'validation': preflight,
        },
        openings={
            **old['openings'],
            'population_path': population_path.relative_to(ASSETS).as_posix(),
            'population_hash': remaining['population_hash'],
            'population_sha256': sha(population_path),
            'selection_seed': SELECTION_SEED,
            'selection_manifest': manifest,
            'eligible_population_size': remaining['population_size'],
        },
        audit_path=new_audit_path.relative_to(ASSETS).as_posix(),
        audit_sha256=sha(new_audit_path),
        audit_provenance='Previously audited pool minus acquired or registered development and prior campaign openings',
        match_seed=MATCH_SEED,
        role_seeds=_role_records(selected, MATCH_SEED),
        bootstrap_seed=BOOTSTRAP_SEED,
    )
    # 確定ファイルを公開する前に、実際の本番入口で全条件を照合する。
    provisional = NEW_OUTPUT / 'registration-to-verify.json'
    replace_json(provisional, old)
    plan = Campaign(provisional).plan()
    with NEW_CONFIG.open('xb') as stream:
        stream.write(provisional.read_bytes())
    return {
        'experiment': REPLACEMENT_EXPERIMENT,
        'config': str(NEW_CONFIG.relative_to(ROOT)),
        'config_sha256': sha(NEW_CONFIG),
        'audit_sha256': old['audit_sha256'],
        'eligible_population_size': remaining['population_size'],
        'planned_pairs': plan['planned_pairs'],
        'planned_games': plan['planned_games'],
        'production_games_started': False,
    }


if __name__ == '__main__':
    print(json.dumps(register(), ensure_ascii=False, indent=2))
