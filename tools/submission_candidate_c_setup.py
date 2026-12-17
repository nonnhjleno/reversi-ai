"""Candidate-Cの独立序盤母集団・重複監査・正式事前登録設定を決定的に作成する。

Phase 7・教師データ・既存の登録済み序盤集合と重複しない12着手のheld-out母集合を
生成し、50ペアを固定seedで選択する。対局や探索は実行せず、候補の強さを確認しない。
出力は研究資産root（evaluation_results）と設定ファイルへ保存する。
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import cast

from harness import openings
from tools import research_assets
from tools.manual_b_backend import Raw, read, sha
from tools.phase7_longrun_os import replace_json
from tools.submission_candidate_b_setup import (
    A2_AUDIT,
    PHASE65_NORMALIZED,
    _collect_history,
    _history,
    _phase7_orbits,
    _subset,
    _teacher_orbits,
)

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'evaluation_results'
EXPERIMENT = '20261217-01'
GENERATION_SEED = 202612170701
SELECTION_SEED = 202612170711
MATCH_SEED = 202612170721
BOOTSTRAP_SEED = 202612170731
POOL_SIZE = 512
PAIR_COUNT = 50
PLACEMENTS = 12
OUTPUT = ASSETS / 'submission-c' / EXPERIMENT
TEMPLATE = ROOT / 'benchmark_sets' / 'submission_candidate_c' / 'template.json'
CONFIG = ROOT / f'benchmark_sets/submission_candidate_c/{EXPERIMENT}.json'
QUALITY_PLACEHOLDER = 'evaluation_results/quality-PENDING-RESEARCH-FULL'


def _git(*arguments: str) -> str:
    """Gitの標準出力をUTF-8で返す。"""
    return subprocess.check_output(
        ['git', *arguments], cwd=ROOT, text=True, encoding='utf-8'
    ).strip()


def _asset(relative: str | Path, expected_sha256: str | None = None) -> Path:
    """登録済み相対pathを研究資産rootから個別に解決する。"""
    return research_assets.resolve_asset(relative, expected_sha256=expected_sha256)


def _directory_files(source_root: Path) -> dict[str, str]:
    """候補ディレクトリ内の実行対象ファイルを実bytesでハッシュ化する。"""
    result: dict[str, str] = {}
    for path in sorted(source_root.rglob('*')):
        if not path.is_file() or '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        result[path.relative_to(source_root).as_posix()] = sha(path)
    return result


def _extra_history() -> tuple[set[str], set[str], dict[str, str]]:
    """Candidate-B・A1/A2・Ordering-3・Search Qualityの既使用序盤を追加で集める。"""
    case_ids: set[str] = set()
    orbit_ids: set[str] = set()
    populations: set[str] = set()
    sources: dict[str, str] = {}
    relatives: list[str] = [str(A2_AUDIT)]
    for pattern in (
        'submission-a/*/opening-*.json',
        'submission-b/*/*.json',
    ):
        for path in sorted(ASSETS.glob(pattern)):
            if path.is_file():
                relative = path.relative_to(ASSETS).as_posix()
                if relative not in relatives:
                    relatives.append(relative)
    for source in (
        ROOT / 'benchmark_sets/ordering_3/20261216-01.json',
        ROOT / 'benchmark_sets/search_quality/20261215-01/development.json',
        ROOT / 'benchmark_sets/search_quality/20261215-01/held_out.json',
    ):
        relative = source.relative_to(ROOT).as_posix()
        if relative not in relatives:
            relatives.append(relative)
    for relative in relatives:
        if relative.startswith('benchmark_sets/'):
            path = ROOT / relative
        else:
            path = _asset(relative)
        sources[relative] = sha(path)
        if relative.startswith('benchmark_sets/'):
            value = cast(object, json.loads(path.read_text(encoding='utf-8')))
        else:
            value = cast(object, read(path))
        _collect_history(value, case_ids, orbit_ids, populations)
        if isinstance(value, dict):
            for key in ('historical_case_ids', 'prior_case_ids'):
                items = value.get(key)
                if isinstance(items, list):
                    case_ids.update(
                        item for item in items if isinstance(item, str) and len(item) == 64
                    )
            for key in ('historical_d4_orbits', 'prior_orbits', 'selected_case_ids'):
                items = value.get(key)
                if isinstance(items, list):
                    if key == 'selected_case_ids':
                        case_ids.update(
                            item for item in items if isinstance(item, str) and len(item) == 64
                        )
                    else:
                        orbit_ids.update(
                            item for item in items if isinstance(item, str) and len(item) == 64
                        )
            positions = value.get('positions')
            if isinstance(positions, list):
                for item in positions:
                    if not isinstance(item, dict):
                        continue
                    board = item.get('board')
                    turn = item.get('to_move')
                    if (
                        isinstance(board, list)
                        and len(board) == 8
                        and all(isinstance(row, str) and len(row) == 8 for row in board)
                        and turn in ('B', 'W')
                    ):
                        orbit_ids.add(
                            openings.orbit_id(tuple(str(row) for row in board), str(turn))
                        )
    return case_ids, orbit_ids, sources


def _validate_frozen(template: Raw) -> None:
    """テンプレートの凍結比較対象が公開資産の実bytesと一致することを確認する。"""
    manifest = research_assets.read_manifest()
    asset = manifest.assets['phase10b-frozen-candidate']
    b = cast(Raw, cast(Raw, template['candidates'])['B'])
    frozen = cast(Raw, b['frozen'])
    if (
        str(frozen['path']) != asset.path
        or str(frozen['sha256']) != asset.sha256
        or frozen['members'] != b['source_sha256']
    ):
        raise ValueError('template_frozen_baseline_mismatch')
    path = _asset(asset.path, expected_sha256=asset.sha256)
    if sha(path) != asset.sha256:
        raise ValueError('frozen_baseline_hash_mismatch')


def prepare(*, quality_report: str | None = None) -> Raw:
    """独立母集団・監査・事前登録設定を作成し、生成結果の概要を返す。"""
    if _git('status', '--porcelain'):
        raise ValueError('worktree_must_be_clean_for_preregistration_setup')
    template = read(TEMPLATE)
    _validate_frozen(template)
    case_ids, orbit_ids, _, history_hashes = _history()
    extra_cases, extra_orbits, extra_sources = _extra_history()
    case_ids |= extra_cases
    orbit_ids |= extra_orbits
    phase7_orbits, phase7 = _phase7_orbits()
    generated = openings.generate_population(
        POOL_SIZE, PLACEMENTS, GENERATION_SEED, purpose='held_out'
    )
    teacher_orbits, teacher = _teacher_orbits(generated)
    excluded_orbits = orbit_ids | phase7_orbits | teacher_orbits
    eligible_entries = [
        entry
        for entry in generated['entries']
        if entry['case_id'] not in case_ids and entry['orbit_id'] not in excluded_orbits
    ]
    if len(eligible_entries) < PAIR_COUNT:
        raise ValueError(f'not_enough_independent_openings:{len(eligible_entries)}')
    eligible = _subset(generated, eligible_entries)
    selected, selection = openings.select_entries(eligible, PAIR_COUNT, SELECTION_SEED)
    selected_cases = {entry['case_id'] for entry in selected}
    selected_orbits = {entry['orbit_id'] for entry in selected}
    overlap_cases = len(selected_cases & case_ids)
    overlap_d4 = len(selected_orbits & excluded_orbits)
    if overlap_cases or overlap_d4:
        raise ValueError(f'selected_openings_overlap:{overlap_cases}:{overlap_d4}')
    OUTPUT.mkdir(parents=True, exist_ok=True)
    paths = {
        'generated': OUTPUT / 'generated-held-out-population.json',
        'eligible': OUTPUT / 'eligible-held-out-population.json',
        'audit': OUTPUT / 'opening-audit.json',
    }
    for name in ('generated', 'eligible'):
        path = paths[name]
        value = generated if name == 'generated' else eligible
        if path.exists():
            if read(path) != cast(Raw, value):
                raise ValueError(f'partial_preparation_evidence_conflicts:{path}')
        else:
            replace_json(path, value)
    generated_file_sha = sha(paths['generated'])
    eligible_file_sha = sha(paths['eligible'])
    audit: Raw = {
        'experiment': EXPERIMENT,
        'generation_seed': GENERATION_SEED,
        'selection_seed': SELECTION_SEED,
        'match_seed': MATCH_SEED,
        'bootstrap_seed': BOOTSTRAP_SEED,
        'historical_source_count': len(history_hashes),
        'historical_source_hashes': history_hashes,
        'extra_history_sources': extra_sources,
        'historical_case_ids': len(case_ids),
        'historical_d4_orbits': len(orbit_ids),
        'phase7': phase7,
        'phase7_overlap_orbits': len(
            phase7_orbits & {entry['orbit_id'] for entry in generated['entries']}
        ),
        'teacher': teacher,
        'teacher_overlap_orbits': len(
            teacher_orbits & {entry['orbit_id'] for entry in generated['entries']}
        ),
        'historical_overlap_cases': len(
            case_ids & {entry['case_id'] for entry in generated['entries']}
        ),
        'historical_overlap_orbits': len(
            orbit_ids & {entry['orbit_id'] for entry in generated['entries']}
        ),
        'generated_population_hash': generated['population_hash'],
        'eligible_population_hash': eligible['population_hash'],
        'eligible_population_size': eligible['population_size'],
        'generated_file_sha256': generated_file_sha,
        'eligible_file_sha256': eligible_file_sha,
        'eligible_population_sha256': eligible_file_sha,
        'selection_manifest': selection,
        'selected': [
            {'case_id': entry['case_id'], 'orbit_id': entry['orbit_id']} for entry in selected
        ],
        'selected_case_ids': [entry['case_id'] for entry in selected],
        'selected_overlap_case_count': overlap_cases,
        'selected_overlap_d4_count': overlap_d4,
        'phase65_normalized_sha256': sha(_asset(PHASE65_NORMALIZED)),
        'phase65_normalized_bytes': _asset(PHASE65_NORMALIZED).stat().st_size,
        'setup_script_sha256': sha(Path(__file__)),
        'reproducibility': (
            'CPython Random with recorded version, seeds, source hashes, ordered manifest'
        ),
    }
    if paths['audit'].exists():
        if read(paths['audit']) != audit:
            raise ValueError('partial_preparation_audit_conflicts')
    else:
        replace_json(paths['audit'], audit)
    audit_sha = sha(paths['audit'])
    config = template
    config['status'] = 'preregistered'
    config['experiment'] = EXPERIMENT
    config['target_commit'] = _git('rev-parse', 'HEAD')
    a = cast(Raw, cast(Raw, config['candidates'])['A'])
    a['id'] = 'adap-d3-ekh-m1'
    a['source_sha256'] = _directory_files(ROOT / 'reversi_player')
    a_env = cast(Raw, a['environment'])
    a_env['REVERSI_MOVE_ORDERING'] = 'adap-d3-ekh-m1'
    opening = cast(Raw, config['openings'])
    opening['population'] = paths['eligible'].relative_to(ASSETS).as_posix()
    opening['population_sha256'] = eligible_file_sha
    opening['population_hash'] = eligible['population_hash']
    opening['population_size'] = eligible['population_size']
    opening['pair_count'] = PAIR_COUNT
    opening['placements'] = PLACEMENTS
    opening['purpose'] = 'held_out'
    opening['audit'] = paths['audit'].relative_to(ASSETS).as_posix()
    opening['audit_sha256'] = audit_sha
    opening['selection_seed'] = SELECTION_SEED
    opening['match_seed'] = MATCH_SEED
    opening['bootstrap_seed'] = BOOTSTRAP_SEED
    opening['selection_manifest'] = selection
    quality = cast(Raw, config['quality'])
    quality['report'] = quality_report or QUALITY_PLACEHOLDER
    replace_json(CONFIG, config)
    return {
        'experiment': EXPERIMENT,
        'config': str(CONFIG.relative_to(ROOT)),
        'population_sha256': eligible_file_sha,
        'population_hash': eligible['population_hash'],
        'population_size': eligible['population_size'],
        'audit_sha256': audit_sha,
        'selected_count': len(selected),
        'selected_overlap_case_count': overlap_cases,
        'selected_overlap_d4_count': overlap_d4,
        'quality_report': quality['report'],
    }


def main() -> int:
    """正式資産と設定を作成し、概要をJSONで表示する。"""
    try:
        result = prepare()
    except (OSError, ValueError, RuntimeError) as error:
        print(f'{type(error).__name__}: {error}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
