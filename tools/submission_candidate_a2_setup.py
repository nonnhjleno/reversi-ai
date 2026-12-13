"""Candidate-A2の新規序盤を履歴と照合し、固定設定・監査記録を作る。"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING

from harness import openings
from tools.manual_b_backend import Raw, read, sha
from tools.phase7_longrun_os import replace_json

if TYPE_CHECKING:
    from harness.openings import _OpeningEntry, _Population

ROOT = Path(__file__).resolve().parents[1]
A1_CONFIG = ROOT / 'benchmark_sets/submission_candidate_a/20261212-01.json'
A1_AUDIT = ROOT / 'evaluation_results/submission-a/20261212-01/opening-audit.json'
A1_POOLS = ROOT / 'evaluation_results/submission-a/20261212-01/opening-pools.json'
CONFIG = ROOT / 'benchmark_sets/submission_candidate_a2/20261213-01.json'
OUTPUT = ROOT / 'evaluation_results/submission-a/20261213-01'
GENERATION_SEED = 202612130701
SELECTION_SEED = 202612130711
POPULATION_SIZE = 512
PRODUCTION_OPENINGS = 12


def _read(path: Path) -> Raw:
    """UTF-8のJSONを読み込む。"""
    return read(path)


def _read_history(path: Path) -> object:
    """履歴証拠のJSON objectまたはarrayを読み込む、E"""
    return json.loads(path.read_text(encoding='utf-8'))


def _single_opening(population: _Population, entry: _OpeningEntry) -> _Population:
    """選択した合法序盤1件を既存ランナーのPopulation形式にする。"""
    result = deepcopy(population)
    result['entries'] = [entry]
    result['population_size'] = 1
    result.pop('population_hash', None)
    result['population_hash'] = openings.digest(openings._population_content(result))
    return openings.validate_population(result)


def _collect_history(
    value: object,
    case_ids: set[str],
    orbit_ids: set[str],
    population_hashes: set[str],
    held_out_hashes: set[str],
) -> None:
    """旧形式の記録も含め、入れ子の序盤IDと母集合hashを集める。"""
    if isinstance(value, dict):
        case_id = value.get('case_id')
        orbit_id = value.get('orbit_id')
        if isinstance(case_id, str) and re.fullmatch(r'[0-9a-f]{64}', case_id):
            case_ids.add(case_id)
        if isinstance(orbit_id, str) and re.fullmatch(r'[0-9a-f]{64}', orbit_id):
            orbit_ids.add(orbit_id)
        population_hash = value.get('population_hash')
        if (
            isinstance(population_hash, str)
            and re.fullmatch(r'[0-9a-f]{64}', population_hash)
            and value.get('purpose') in ('development', 'held_out')
        ):
            population_hashes.add(population_hash)
            if value['purpose'] == 'held_out':
                held_out_hashes.add(population_hash)
        for key, child in value.items():
            if key in ('prior_orbits', 'training_orbits', 'known_training_orbits') and isinstance(
                child, list
            ):
                orbit_ids.update(
                    item
                    for item in child
                    if isinstance(item, str) and re.fullmatch(r'[0-9a-f]{64}', item)
                )
            elif key == 'prior_case_ids' and isinstance(child, list):
                case_ids.update(
                    item
                    for item in child
                    if isinstance(item, str) and re.fullmatch(r'[0-9a-f]{64}', item)
                )
            _collect_history(child, case_ids, orbit_ids, population_hashes, held_out_hashes)
    elif isinstance(value, list):
        for child in value:
            _collect_history(child, case_ids, orbit_ids, population_hashes, held_out_hashes)


def prepare() -> dict[str, object]:
    """A1の履歴序盤を検証して除外し、新規の登録設定と監査証拠を保存する。"""
    if CONFIG.exists() or OUTPUT.exists():
        raise FileExistsError('Candidate-A2 preparation output already exists')
    a1_config = _read(A1_CONFIG)
    a1_audit = _read(A1_AUDIT)
    a1_pools = _read(A1_POOLS)
    history_sources = a1_audit['history_sources']
    checked_sources: list[str] = []
    history_case_ids: set[str] = set()
    history_orbit_ids: set[str] = set()
    history_population_hashes: set[str] = set()
    held_out_hashes: set[str] = set()
    for name, digest in sorted(history_sources.items()):
        path = Path(name)
        if not path.is_file() or sha(path) != digest:
            raise ValueError(f'A1 historical opening source changed or missing: {path}')
        checked_sources.append(str(path))
        _collect_history(
            _read_history(path),
            history_case_ids,
            history_orbit_ids,
            history_population_hashes,
            held_out_hashes,
        )
    if len(history_case_ids) != a1_audit['prior_cases']:
        raise ValueError('A1 historical case count could not be reproduced')

    generated = openings.generate_population(
        POPULATION_SIZE,
        a1_config['openings']['placements'],
        GENERATION_SEED,
        purpose='development',
    )
    a1_entries = [
        entry
        for group in ('production', 'smoke')
        for item in a1_pools[group]
        for entry in item['entries']
    ]
    a1_case_ids = {entry['case_id'] for entry in a1_entries}
    a1_orbit_ids = {entry['orbit_id'] for entry in a1_entries}
    historical_case_overlap = {
        entry['case_id'] for entry in generated['entries']
    } & history_case_ids
    historical_orbit_overlap = {
        entry['orbit_id'] for entry in generated['entries']
    } & history_orbit_ids
    if len(history_orbit_ids | a1_orbit_ids) != a1_audit['prior_orbits']:
        raise ValueError('A1 historical orbit count could not be reproduced')
    eligible_entries = [
        entry
        for entry in generated['entries']
        if entry['case_id'] not in history_case_ids | a1_case_ids
        and entry['orbit_id'] not in history_orbit_ids | a1_orbit_ids
    ]
    if len(eligible_entries) < PRODUCTION_OPENINGS + 1:
        raise ValueError('not enough new candidate openings after A1 exclusion')
    selected_pool = deepcopy(generated)
    selected_pool['entries'] = eligible_entries
    selected_pool['population_size'] = len(eligible_entries)
    selected_pool.pop('population_hash', None)
    selected_pool['population_hash'] = openings.digest(openings._population_content(selected_pool))
    openings.validate_population(selected_pool)
    selected, selection = openings.select_entries(
        selected_pool, PRODUCTION_OPENINGS + 1, SELECTION_SEED
    )
    if {entry['case_id'] for entry in selected} & a1_case_ids:
        raise ValueError('A2 selection overlaps A1 case IDs')
    if {entry['orbit_id'] for entry in selected} & a1_orbit_ids:
        raise ValueError('A2 selection overlaps A1 D4 orbits')

    pools = {
        'production': [_single_opening(selected_pool, entry) for entry in selected[:12]],
        'smoke': [_single_opening(selected_pool, selected[12])],
    }
    config = deepcopy(a1_config)
    config['pools'] = pools
    config['experiment'] = '20261213-01'
    config['matchups'] = ['S1']
    config['max_environment_retries_per_pair'] = 1
    config['seeds']['generation'] = GENERATION_SEED
    config['seeds']['opening_selection'] = SELECTION_SEED
    config['seeds']['match'] = 202612130731
    config['seeds']['harness_selection'] = 202612130732
    config['seeds']['bootstrap'] = 202612130733
    config['openings'].update(
        production_per_comparison=12,
        smoke_per_comparison=1,
        prior_orbits=a1_audit['prior_orbits'],
        prior_cases=a1_audit['prior_cases'],
        prior_files=len(history_sources),
        a1_case_ids=sorted(a1_case_ids),
        a1_orbit_ids=sorted(a1_orbit_ids),
        population_size=POPULATION_SIZE,
        eligible_after_a1_exclusion=len(eligible_entries),
    )
    config['schedule'] = {
        'S1': ['MT', 'F'],
        'order': 'one_registered_comparison',
        'production_games': 24,
        'smoke_games': 2,
    }
    config['advance']['qualifying_games'] = 24
    config['advance']['tie_order'] = ['score_vs_f', 'margin_vs_f']
    config['local_assets'].pop('submission-a/20261212-01/opening-audit.json')
    config['local_assets'].pop('submission-a/20261212-01/opening-pools.json')
    config['local_assets'].pop(
        'ag/evaluation_results/phase11/nn-a-20261202/models/ridge/ridge.manifest.json'
    )

    OUTPUT.mkdir(parents=True)
    replace_json(OUTPUT / 'opening-population.json', generated)
    replace_json(OUTPUT / 'opening-eligible-population.json', selected_pool)
    replace_json(OUTPUT / 'opening-pools.json', pools)
    audit = {
        'experiment': config['experiment'],
        'generation_seed': GENERATION_SEED,
        'selection_seed': SELECTION_SEED,
        'generated_population_sha256': sha(OUTPUT / 'opening-population.json'),
        'generated_population_hash': generated['population_hash'],
        'eligible_population_sha256': sha(OUTPUT / 'opening-eligible-population.json'),
        'selected_population_hash': selected_pool['population_hash'],
        'selected_population_size': len(eligible_entries),
        'selection': selection,
        'selected': [
            {'case_id': entry['case_id'], 'orbit_id': entry['orbit_id']} for entry in selected
        ],
        'a1_audit_sha256': sha(A1_AUDIT),
        'a1_opening_pools_sha256': sha(A1_POOLS),
        'a1_case_ids': sorted(a1_case_ids),
        'a1_orbit_ids': sorted(a1_orbit_ids),
        'history_sources': history_sources,
        'verified_history_source_count': len(checked_sources),
        'history_unique_case_count': len(history_case_ids),
        'history_unique_orbit_count': len(history_orbit_ids),
        'historical_case_ids': sorted(history_case_ids),
        'historical_orbit_ids': sorted(history_orbit_ids),
        'historical_population_hashes': sorted(history_population_hashes),
        'held_out_population_hashes': sorted(held_out_hashes),
        'held_out_population_count': len(held_out_hashes),
        'history_overlap': {
            'case_ids': len(historical_case_overlap),
            'd4_orbits': len(historical_orbit_overlap),
        },
        'a1_overlap': {'case_ids': 0, 'd4_orbits': 0},
        'teacher_key_audit': 'not_repeated; selection uses historical opening populations and A1 selected D4 IDs',
    }
    replace_json(OUTPUT / 'opening-audit.json', audit)
    config['openings']['audit_sha256'] = sha(OUTPUT / 'opening-audit.json')
    config['openings']['pools_sha256'] = sha(OUTPUT / 'opening-pools.json')
    config['openings']['generated_population_sha256'] = sha(OUTPUT / 'opening-population.json')
    config['openings']['eligible_population_sha256'] = sha(
        OUTPUT / 'opening-eligible-population.json'
    )
    config['local_assets']['submission-a/20261213-01/opening-audit.json'] = sha(
        OUTPUT / 'opening-audit.json'
    )
    config['local_assets']['submission-a/20261213-01/opening-population.json'] = sha(
        OUTPUT / 'opening-population.json'
    )
    config['local_assets']['submission-a/20261213-01/opening-pools.json'] = sha(
        OUTPUT / 'opening-pools.json'
    )
    config['local_assets']['submission-a/20261213-01/opening-eligible-population.json'] = sha(
        OUTPUT / 'opening-eligible-population.json'
    )
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    replace_json(CONFIG, config)
    return {
        'config': str(CONFIG.relative_to(ROOT)),
        'config_sha256': sha(CONFIG),
        'opening_audit_sha256': sha(OUTPUT / 'opening-audit.json'),
        'opening_pools_sha256': sha(OUTPUT / 'opening-pools.json'),
        'eligible_population_sha256': sha(OUTPUT / 'opening-eligible-population.json'),
        'generation_seed': GENERATION_SEED,
        'selection_seed': SELECTION_SEED,
        'verified_history_sources': len(checked_sources),
        'held_out_population_count': audit['held_out_population_count'],
        'production_pairs': len(pools['production']),
        'smoke_pairs': len(pools['smoke']),
    }


def main() -> int:
    """登録前に一度だけA2の序盤・設定・監査証拠を生成する。"""
    print(json.dumps(prepare(), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
