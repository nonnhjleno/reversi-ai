"""Candidate-B用のheld-out序盤と重複監査を決定的に準備する。"""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import TYPE_CHECKING
from zipfile import ZipFile

from harness import contracts, openings, referee
from tools import phase11_data, phase65_decode, research_assets
from tools.manual_b_backend import Raw, read, sha
from tools.phase7_longrun_os import replace_json
from reversi_player.bitboard import BitPosition

if TYPE_CHECKING:
    from harness.openings import _OpeningEntry, _Population

ROOT = Path(__file__).resolve().parents[1]
# 出力先の基準だけを選び、入力資産は利用箇所で個別に解決する。
ASSETS = research_assets.root_hint()
EXPERIMENT = '20261214-01'
GENERATION_SEED = 202612140701
SELECTION_SEED = 202612140711
SMOKE_GENERATION_SEED = 202612140721
SMOKE_SELECTION_SEED = 202612140731
MATCH_SEED = 202612140751
BOOTSTRAP_SEED = 202612140733
POOL_SIZE = 512
PAIR_COUNT = 50
PHASE7_EXPECTED_ORBITS = 101_757
PHASE7_SHA256 = 'fa7ccffd0d064cab38378e09a5c9efcff2d65ae2f2daf3ed95b4d55cfd1116d2'
PHASE11_TEACHER_SHA256 = '2c2da46c343b167d2a1dfa004881ce2b792425355aeb9378b93d03fa41dcbbd5'
PHASE65_NORMALIZED_SHA256 = '3ca45de94eecfb8e8599ad55a7091b8ecfffa0e11522db428c81b53d8524d067'
A2_CONFIG = ROOT / 'benchmark_sets/submission_candidate_a2/20261213-01.json'
A2_AUDIT = 'submission-a/20261213-01/opening-audit.json'
A2_GENERATED = 'submission-a/20261213-01/opening-population.json'
A2_ELIGIBLE = 'submission-a/20261213-01/opening-eligible-population.json'
A2_POOLS = 'submission-a/20261213-01/opening-pools.json'
PHASE7_ZIP = ROOT / '102400-games.zip'
PHASE65_NORMALIZED = 'phase6-5-supervised-20261118/normalized.jsonl'
TEACHER_ZIP = 'ag/evaluation_results/phase11/nn-a-20261202/teacher.zip'
CONFIG = ROOT / f'benchmark_sets/submission_candidate_b/{EXPERIMENT}.preregistration-draft.json'
OUTPUT = ASSETS / 'submission-b' / EXPERIMENT


def _asset(relative: str | Path, expected_sha256: str | None = None) -> Path:
    """登録済み相対pathをroot候補から個別に解決する。"""
    return research_assets.resolve_asset(relative, expected_sha256=expected_sha256)


def _a2_runtime(a2: Raw) -> Path:
    """登録済みCandidate-A2 runtime全ファイルを個別に照合してrootを返す。"""
    runtime_path = str(a2['depth']['runtime_path'])
    runtime_files = a2['depth']['runtime_files']
    entrypoint = _asset(
        f'{runtime_path}/reversi.py',
        str(runtime_files['reversi.py']),
    )
    for name, expected in runtime_files.items():
        _asset(f'{runtime_path}/{name}', str(expected))
    return entrypoint.parent


def _read_history(path: Path) -> object:
    """履歴JSONをUTF-8で読む。"""
    return json.loads(path.read_text(encoding='utf-8'))


def _resolve_history_source(raw_path: str) -> Path:
    """監査に記録された履歴pathを、別rootへ移動後も相対suffixから解決する。"""
    path = Path(raw_path)
    if path.is_file():
        return path
    parts = path.parts
    index = next(
        (
            position
            for position, part in enumerate(parts)
            if part.casefold() == 'evaluation_results'
        ),
        None,
    )
    if index is not None and index + 1 < len(parts):
        return _asset(Path(*parts[index + 1 :]))
    if not path.is_absolute():
        return _asset(path)
    return path


def _collect_history(
    value: object,
    case_ids: set[str],
    orbit_ids: set[str],
    population_hashes: set[str],
) -> None:
    """旧形式も含む全履歴からcase、D4 orbit、母集団hashを再構成する。"""
    if isinstance(value, dict):
        case_id = value.get('case_id')
        orbit_id = value.get('orbit_id')
        if isinstance(case_id, str) and re.fullmatch(r'[0-9a-f]{64}', case_id):
            case_ids.add(case_id)
        if isinstance(orbit_id, str) and re.fullmatch(r'[0-9a-f]{64}', orbit_id):
            orbit_ids.add(orbit_id)
        population_hash = value.get('population_hash')
        if isinstance(population_hash, str) and re.fullmatch(r'[0-9a-f]{64}', population_hash):
            population_hashes.add(population_hash)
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
            _collect_history(child, case_ids, orbit_ids, population_hashes)
    elif isinstance(value, list):
        for child in value:
            _collect_history(child, case_ids, orbit_ids, population_hashes)


def _subset(population: _Population, entries: list[_OpeningEntry]) -> _Population:
    """登録母集団のsubsetを新しい自己hashで検証する。"""
    result = deepcopy(population)
    result['entries'] = entries
    result['population_size'] = len(entries)
    result.pop('population_hash', None)
    result['population_hash'] = openings.digest(openings._population_content(result))
    return openings.validate_population(result)


def _orbit_after_placements(moves: list[tuple[int, int]], placements: int) -> str | None:
    """棋譜を独立refereeで再生し、指定石数へ到達した盤面のD4 IDを返す。"""
    rows: referee.BoardRows = referee.INITIAL_ROWS
    turn = 'B'
    placed = 0
    for x, y in moves:
        legal = referee.legal_moves(rows, turn)
        if (x, y) == (-1, -1):
            other = 'W' if turn == 'B' else 'B'
            if legal or not referee.legal_moves(rows, other):
                raise ValueError('phase7_game_has_invalid_pass')
        else:
            if (x, y) not in legal:
                raise ValueError('phase7_game_has_illegal_move')
            rows = referee.apply_move(rows, turn, (x, y))
            placed += 1
        turn = 'W' if turn == 'B' else 'B'
        if placed == placements:
            return openings.orbit_id(rows, turn)
    return None


def _history() -> tuple[set[str], set[str], set[str], dict[str, str]]:
    """A2監査が列挙した417原本を再hashし、全履歴IDを再構成する。"""
    audit = read(_asset(A2_AUDIT))
    case_ids: set[str] = set()
    orbit_ids: set[str] = set()
    population_hashes: set[str] = set()
    hashes = audit['history_sources']
    for raw_path, expected in sorted(hashes.items()):
        path = _resolve_history_source(str(raw_path))
        if not path.is_file() or sha(path) != expected:
            raise ValueError(f'historical_opening_source_changed_or_missing:{path}')
        _collect_history(_read_history(path), case_ids, orbit_ids, population_hashes)
    if (
        len(hashes) != 417
        or len(case_ids) != audit['history_unique_case_count']
        or len(orbit_ids) != audit['history_unique_orbit_count']
    ):
        raise ValueError('historical_opening_inventory_did_not_reproduce')
    for relative in (A2_GENERATED, A2_ELIGIBLE):
        path = _asset(relative)
        population = openings.load_population(path)
        _collect_history(population, case_ids, orbit_ids, population_hashes)
    pools = read(_asset(A2_POOLS))
    _collect_history(pools, case_ids, orbit_ids, population_hashes)
    return case_ids, orbit_ids, population_hashes, hashes


def _phase7_orbits() -> tuple[set[str], dict[str, object]]:
    """既知Phase 7/6.5棋譜を安全decoderで再生し、12配置目のD4 orbitを集める。"""
    normalized_path = _asset(PHASE65_NORMALIZED, PHASE65_NORMALIZED_SHA256)
    if sha(PHASE7_ZIP) != PHASE7_SHA256:
        raise ValueError('phase7_archive_hash_mismatch')
    if sha(normalized_path) != PHASE65_NORMALIZED_SHA256:
        raise ValueError('phase65_normalized_hash_mismatch')
    orbits: set[str] = set()
    game_count = 0
    member_meta: list[dict[str, object]] = []
    with ZipFile(PHASE7_ZIP) as archive:
        names = archive.namelist()
        if set(names) != {'102400-games.pkl', 'data.py'} or len(names) != 2:
            raise ValueError('phase7_archive_members_mismatch')
        data = archive.read('102400-games.pkl')
        member_meta.append(
            {
                'name': '102400-games.pkl',
                'sha256': sha256(data).hexdigest(),
                'bytes': len(data),
            }
        )
    from io import BytesIO

    stream = BytesIO(data)
    _, references = phase65_decode._inventory(stream)
    stream.seek(0)
    for moves, _ in phase65_decode.decode(stream, references):
        game_count += 1
        orbit = _orbit_after_placements(moves, 12)
        if orbit is not None:
            orbits.add(orbit)
    if game_count != 102_400:
        raise ValueError(f'phase7_game_count_mismatch:{game_count}')
    if len(orbits) != PHASE7_EXPECTED_ORBITS:
        raise ValueError(f'phase7_orbit_count_mismatch:{len(orbits)}')
    return orbits, {
        'archive_sha256': PHASE7_SHA256,
        'member': member_meta,
        'games': game_count,
        'unique_12_placement_d4_orbits': len(orbits),
        'safe_decoder': 'tools.phase65_decode.decode',
    }


def _teacher_orbits(
    population: _Population,
    additional: _Population | None = None,
) -> tuple[set[str], dict[str, object]]:
    """teacher ZIP全行を走査し、候補と同じ16石・手番相対D4 keyを検査する。"""
    teacher_zip = _asset(TEACHER_ZIP, PHASE11_TEACHER_SHA256)
    if sha(teacher_zip) != PHASE11_TEACHER_SHA256:
        raise ValueError('teacher_archive_hash_mismatch')
    targets: dict[tuple[int, int], str] = {}
    candidate_entries = list(population['entries'])
    if additional is not None:
        candidate_entries.extend(additional['entries'])
    for entry in candidate_entries:
        position = BitPosition.from_rows(tuple(entry['board']))
        player, opponent = (
            (position.black, position.white)
            if entry['to_move'] == 'B'
            else (position.white, position.black)
        )
        targets[phase11_data.canonical(player, opponent)] = entry['orbit_id']
    if len(targets) != len(candidate_entries):
        raise ValueError('teacher_position_key_collision_in_candidate_pools')
    matches: set[str] = set()
    rows = 0
    matching_rows = 0
    invalid_rows = 0
    members: list[dict[str, object]] = []
    with ZipFile(teacher_zip) as archive:
        for member in sorted(archive.infolist(), key=lambda item: item.filename):
            if member.is_dir() or not member.filename.endswith('.txt'):
                continue
            digest = sha256()
            count = 0
            with archive.open(member) as stream:
                for line in stream:
                    digest.update(line)
                    count += 1
                    rows += 1
                    try:
                        player, opponent, _ = phase11_data.parse_position(line)
                    except ValueError as error:
                        invalid_rows += 1
                        raise ValueError(
                            f'invalid_teacher_row:{member.filename}:{count}'
                        ) from error
                    if (player | opponent).bit_count() != 16:
                        continue
                    orbit_id = targets.get(phase11_data.canonical(player, opponent))
                    if orbit_id is not None:
                        matches.add(orbit_id)
                        matching_rows += 1
            members.append(
                {
                    'name': member.filename,
                    'crc32': f'{member.CRC:08x}',
                    'rows': count,
                    'sha256': digest.hexdigest(),
                }
            )
    if rows != 25_514_097 or invalid_rows:
        raise ValueError(f'teacher_row_count_mismatch:{rows}')
    return matches, {
        'archive_sha256': PHASE11_TEACHER_SHA256,
        'rows': rows,
        'invalid_rows': invalid_rows,
        'members': members,
        'candidate_keys': len(targets),
        'matching_candidate_orbits': len(matches),
        'matching_rows': matching_rows,
        'key': 'phase11_data.canonical(side_to_move, opponent) at 16 stones',
    }


def _resume_saved_audit() -> Raw:
    """teacher全件走査済みの保存監査から再現性を検証して登録草案を封印する。"""
    a2 = read(A2_CONFIG)
    if (
        sys.platform != 'win32'
        or sys.version_info[:3] != (3, 13, 5)
        or sys.prefix != sys.base_prefix
    ):
        raise ValueError('direct Windows CPython 3.13.5 is required')
    frozen_zip = _asset(str(a2['frozen']['zip_path']), str(a2['frozen']['sha256']))
    if sha(frozen_zip) != a2['frozen']['sha256']:
        raise ValueError('frozen_F_zip_hash_mismatch')
    _a2_runtime(a2)
    paths = {
        'generated': OUTPUT / 'generated-held-out-population.json',
        'eligible': OUTPUT / 'eligible-held-out-population.json',
        'smoke': OUTPUT / 'smoke-development-population.json',
        'audit': OUTPUT / 'opening-audit.json',
    }
    if any(not path.is_file() for path in paths.values()):
        raise ValueError('saved_opening_audit_is_incomplete')
    audit = read(paths['audit'])
    for name in ('generated', 'eligible', 'smoke'):
        if sha(paths[name]) != audit[f'{name}_file_sha256']:
            raise ValueError(f'saved_opening_population_hash_mismatch:{name}')
    if (
        sha(PHASE7_ZIP) != PHASE7_SHA256
        or sha(_asset(PHASE65_NORMALIZED, PHASE65_NORMALIZED_SHA256)) != PHASE65_NORMALIZED_SHA256
        or sha(_asset(TEACHER_ZIP, PHASE11_TEACHER_SHA256)) != PHASE11_TEACHER_SHA256
        or audit['phase7']['archive_sha256'] != PHASE7_SHA256
        or audit['phase7']['games'] != 102_400
        or audit['phase7']['unique_12_placement_d4_orbits'] != PHASE7_EXPECTED_ORBITS
        or audit['teacher']['archive_sha256'] != PHASE11_TEACHER_SHA256
        or audit['teacher']['rows'] != 25_514_097
        or audit['teacher']['invalid_rows'] != 0
        or audit['historical_source_count'] != 417
    ):
        raise ValueError('saved_opening_audit_source_or_coverage_mismatch')
    generated = openings.load_population(paths['generated'])
    eligible = openings.load_population(paths['eligible'])
    smoke = openings.load_population(paths['smoke'])
    if (
        generated['population_hash'] != audit['generated_population_hash']
        or eligible['population_hash'] != audit['eligible_population_hash']
        or eligible['population_size'] < PAIR_COUNT
        or audit['eligible_population_size'] != eligible['population_size']
        or audit['teacher_candidate_overlap_orbits'] < 0
        or audit['phase7_overlap_orbits'] < 0
    ):
        raise ValueError('saved_opening_population_metadata_mismatch')
    selected, selection = openings.select_entries(eligible, PAIR_COUNT, SELECTION_SEED)
    expected_selected = [
        {'case_id': item['case_id'], 'orbit_id': item['orbit_id']} for item in selected
    ]
    if selection != audit['selection_manifest'] or expected_selected != audit['selected']:
        raise ValueError('saved_opening_selection_mismatch')
    (smoke_selected,) = openings.select_entries(smoke, 1, SMOKE_SELECTION_SEED)[0]
    if (
        smoke_selected['case_id'] != audit['smoke_case_id']
        or smoke_selected['orbit_id'] != audit['smoke_orbit_id']
        or sha(A2_CONFIG) != audit['a2_config_sha256']
        or sha(_asset(A2_AUDIT)) != audit['a2_opening_audit_sha256']
    ):
        raise ValueError('saved_opening_audit_reproduction_mismatch')
    registration: Raw = {
        'format_version': 1,
        'status': 'draft_not_authorized_for_games',
        'experiment': EXPERIMENT,
        'candidate': 'Manual MT vs frozen F; new independent confirmatory-time evaluation',
        'source_commit': subprocess_check_output('git', 'rev-parse', 'HEAD'),
        'setup_script_sha256': sha(Path(__file__)),
        'candidate_a2_reference_only': '20261213-01',
        'frozen_f': a2['frozen'],
        'mt': a2['depth']['profiles']['MT'],
        'mt_runtime_files': a2['depth']['runtime_files'],
        'mt_config_sha256': sha(A2_CONFIG),
        'candidate_a2_result_sha256': sha(_asset('submission-a/20261213-01/p/analysis.json')),
        'openings': {
            'population_path': paths['eligible'].relative_to(ASSETS).as_posix(),
            'population_sha256': sha(paths['eligible']),
            'population_hash': eligible['population_hash'],
            'selection_seed': SELECTION_SEED,
            'selection_manifest': selection,
            'planned_pairs': PAIR_COUNT,
            'planned_games': PAIR_COUNT * 2,
            'eligible_population_size': eligible['population_size'],
            'execution_order': 'selection_manifest_order_pair_major_leg0_then_leg1',
        },
        'smoke': {
            'population_path': paths['smoke'].relative_to(ASSETS).as_posix(),
            'population_sha256': sha(paths['smoke']),
            'case_id': smoke_selected['case_id'],
            'orbit_id': smoke_selected['orbit_id'],
        },
        'audit_path': paths['audit'].relative_to(ASSETS).as_posix(),
        'audit_sha256': sha(paths['audit']),
        'match_seed': MATCH_SEED,
        'role_seed_derivation': 'harness.contracts.seed_for(master, case_id, role, repeat_index=0)',
        'role_seeds': [
            {
                'case_id': item['case_id'],
                'pair_id': contracts.pair_id_for(
                    item['case_id'],
                    {
                        'A': contracts.seed_for(MATCH_SEED, item['case_id'], 'A'),
                        'B': contracts.seed_for(MATCH_SEED, item['case_id'], 'B'),
                    },
                ),
                'A': contracts.seed_for(MATCH_SEED, item['case_id'], 'A'),
                'B': contracts.seed_for(MATCH_SEED, item['case_id'], 'B'),
            }
            for item in selected
        ],
        'bootstrap_seed': BOOTSTRAP_SEED,
        'runtime': {
            'python_version': sys.version,
            'python_executable': str(Path(sys.executable).resolve()),
            'python_executable_sha256': sha(Path(sys.executable).resolve()),
        },
        'diagnostics': {
            'record': [
                'external_genmove_time',
                'completed_depth',
                'nodes',
                'nps',
                'leaves',
                'process_cpu_time',
                'process_priority',
                'rss',
                'os_cpu_load',
                'cpu_probe_raw_samples',
                'power_source',
                'power_saver',
                'battery_percent',
                'standby_events',
            ],
            'F_internal_search_diagnostics': 'unavailable_in_frozen_submission',
            'cpu_probe_ratio_over_1_20': 'diagnostic_only',
        },
        'timeouts_s': {
            'startup': 5,
            'routine': 1,
            'genmove_external': 10,
            'target': 7,
            'mt_internal': 6.5,
        },
        'workers': 1,
        'power': {
            'ac_allowed': True,
            'battery_allowed_above_percent': 20,
            'battery_at_or_below_percent': 20,
            'pair_power_and_saver_state_must_remain_constant': True,
            'cpu_probe_ratio_over_1_20': 'diagnostic_only_no_stop_no_exclusion_no_retry',
            'standby_during_pair': 'environment_ineligible_if_objectively_recorded',
        },
        'retry': {
            'per_pair_limit': 1,
            'eligible_causes': [
                'verified_power_or_power_saver_transition',
                'verified_standby_transition',
            ],
            'ai_fault_or_protocol_violation': 'never_exclude_or_retry_as_environment_fault',
            'winner_reason': 'never_retry_by_outcome',
            'selected_attempt': 'first_attempt_meeting_registered_environment_and_evidence_conditions',
        },
        'analysis': {
            'profile': 'confirmatory-time',
            'source_schema': 5,
            'bootstrap_replicates': 20_000,
            'confidence': 0.95,
            'score_rate_minimum': 0.55,
            'score_interval_lower_exclusive': 0.5,
            'mean_margin_minimum_exclusive': 0,
            'margin_interval_lower_exclusive': 0,
            'all_50_pairs_and_100_games_required': True,
            'candidate_a_a2_and_smoke_not_combined': True,
        },
        'audit_provenance': 'full 417-source, Phase 7 102400-game, and Phase 11 teacher 25514097-row audit completed before registration; source archives and saved output hashes verified during recovery',
    }
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists():
        previous = read(CONFIG)
        if (
            previous.get('status') != 'draft_not_authorized_for_games'
            or previous.get('audit_sha256') != registration['audit_sha256']
            or previous.get('openings', {}).get('population_hash')
            != registration['openings']['population_hash']
        ):
            raise ValueError('existing_candidate_b_draft_has_unexpected_changes')
    replace_json(CONFIG, registration)
    return {
        'config': str(CONFIG.relative_to(ROOT)),
        'config_sha256': sha(CONFIG),
        'audit': str(paths['audit']),
        'audit_sha256': sha(paths['audit']),
        'eligible_pairs': eligible['population_size'],
        'selected_pairs': PAIR_COUNT,
        'phase7_overlap_orbits': audit['phase7_overlap_orbits'],
        'historical_overlap_orbits': audit['historical_overlap_orbits'],
        'teacher_overlap_orbits': audit['teacher_candidate_overlap_orbits'],
    }


def prepare() -> Raw:
    """新規held-out候補を全資料と監査し、登録前の固定manifestを排他的に保存する。"""
    if OUTPUT.exists():
        return _resume_saved_audit()
    if CONFIG.exists():
        raise FileExistsError('Candidate-B preparation already exists')
    a2 = read(A2_CONFIG)
    if (
        sys.platform != 'win32'
        or sys.version_info[:3] != (3, 13, 5)
        or sys.prefix != sys.base_prefix
    ):
        raise ValueError('direct Windows CPython 3.13.5 is required')
    if a2['experiment'] != '20261213-01' or a2['depth']['profiles']['MT'] != {
        'evaluation': 'manual-mobility',
        'weights': [100, 32, 5, -6, 25, -35, -12, 0],
        'depth': 'time',
        'ordering': 'static',
        'tt_capacity': 0,
        'backend': 'bitboard',
    }:
        raise ValueError('Candidate-A2 MT profile differs from requested frozen candidate')
    frozen_zip = _asset(str(a2['frozen']['zip_path']), str(a2['frozen']['sha256']))
    if sha(frozen_zip) != a2['frozen']['sha256']:
        raise ValueError('frozen_F_zip_hash_mismatch')
    _a2_runtime(a2)
    case_ids, old_orbits, old_population_hashes, history_hashes = _history()
    phase7_orbits, phase7 = _phase7_orbits()
    generated = openings.generate_population(POOL_SIZE, 12, GENERATION_SEED, purpose='held_out')
    smoke_generated = openings.generate_population(
        POOL_SIZE, 12, SMOKE_GENERATION_SEED, purpose='development'
    )
    teacher_orbits, teacher = _teacher_orbits(generated, smoke_generated)
    excluded_orbits = old_orbits | phase7_orbits | teacher_orbits
    eligible_entries = [
        entry
        for entry in generated['entries']
        if entry['case_id'] not in case_ids and entry['orbit_id'] not in excluded_orbits
    ]
    if len(eligible_entries) < PAIR_COUNT:
        raise ValueError(f'not_enough_independent_openings:{len(eligible_entries)}')
    eligible = _subset(generated, eligible_entries)
    selected, selection = openings.select_entries(eligible, PAIR_COUNT, SELECTION_SEED)
    smoke_entries = [
        entry
        for entry in smoke_generated['entries']
        if entry['case_id'] not in case_ids
        and entry['orbit_id'] not in excluded_orbits
        and entry['orbit_id'] not in {item['orbit_id'] for item in selected}
    ]
    if not smoke_entries:
        raise ValueError('no_independent_smoke_opening')
    smoke_population = _subset(smoke_generated, smoke_entries)
    (smoke_selected,) = openings.select_entries(smoke_population, 1, SMOKE_SELECTION_SEED)[0]
    output_paths = {
        'generated': OUTPUT / 'generated-held-out-population.json',
        'eligible': OUTPUT / 'eligible-held-out-population.json',
        'smoke': OUTPUT / 'smoke-development-population.json',
        'audit': OUTPUT / 'opening-audit.json',
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, path in output_paths.items():
        if name == 'audit':
            continue
        value = {
            'generated': generated,
            'eligible': eligible,
            'smoke': _subset(smoke_population, [smoke_selected]),
            'audit': {},
        }[name]
        if path.exists():
            if read(path) != value:
                raise ValueError(f'partial_preparation_evidence_conflicts:{path}')
        else:
            replace_json(path, value)
    audit: Raw = {
        'experiment': EXPERIMENT,
        'generation_seed': GENERATION_SEED,
        'selection_seed': SELECTION_SEED,
        'smoke_generation_seed': SMOKE_GENERATION_SEED,
        'smoke_selection_seed': SMOKE_SELECTION_SEED,
        'historical_source_count': len(history_hashes),
        'historical_source_hashes': history_hashes,
        'historical_case_ids': len(case_ids),
        'historical_d4_orbits': len(old_orbits),
        'historical_population_hashes': sorted(old_population_hashes),
        'phase7': phase7,
        'phase7_overlap_orbits': len(phase7_orbits & {e['orbit_id'] for e in generated['entries']}),
        'phase7_smoke_overlap_orbits': len(
            phase7_orbits & {e['orbit_id'] for e in smoke_generated['entries']}
        ),
        'teacher': teacher,
        'historical_overlap_orbits': len(
            old_orbits & {e['orbit_id'] for e in generated['entries']}
        ),
        'historical_smoke_overlap_orbits': len(
            old_orbits & {e['orbit_id'] for e in smoke_generated['entries']}
        ),
        'teacher_candidate_overlap_orbits': len(
            teacher_orbits & {e['orbit_id'] for e in generated['entries']}
        ),
        'teacher_smoke_overlap_orbits': len(
            teacher_orbits & {e['orbit_id'] for e in smoke_generated['entries']}
        ),
        'generated_population_hash': generated['population_hash'],
        'eligible_population_hash': eligible['population_hash'],
        'eligible_population_size': len(eligible_entries),
        'selection_manifest': selection,
        'selected': [
            {'case_id': item['case_id'], 'orbit_id': item['orbit_id']} for item in selected
        ],
        'smoke_case_id': smoke_selected['case_id'],
        'smoke_orbit_id': smoke_selected['orbit_id'],
        'a2_config_sha256': sha(A2_CONFIG),
        'a2_opening_audit_sha256': sha(_asset(A2_AUDIT)),
        'generated_file_sha256': sha(output_paths['generated']),
        'eligible_file_sha256': sha(output_paths['eligible']),
        'smoke_file_sha256': sha(output_paths['smoke']),
        'phase65_normalized_sha256': PHASE65_NORMALIZED_SHA256,
        'phase65_normalized_bytes': _asset(PHASE65_NORMALIZED).stat().st_size,
        'reproducibility': 'CPython Random with recorded version, seeds, source hashes, ordered manifest',
    }
    if output_paths['audit'].exists():
        if read(output_paths['audit']) != audit:
            raise ValueError('partial_preparation_audit_conflicts')
    else:
        replace_json(output_paths['audit'], audit)
    registration = {
        'format_version': 1,
        'status': 'draft_not_authorized_for_games',
        'experiment': EXPERIMENT,
        'candidate': 'Manual MT vs frozen F; new independent confirmatory-time evaluation',
        'source_commit': subprocess_check_output('git', 'rev-parse', 'HEAD'),
        'setup_script_sha256': sha(Path(__file__)),
        'candidate_a2_reference_only': '20261213-01',
        'frozen_f': a2['frozen'],
        'mt': a2['depth']['profiles']['MT'],
        'mt_runtime_files': a2['depth']['runtime_files'],
        'mt_config_sha256': sha(A2_CONFIG),
        'candidate_a2_result_sha256': sha(_asset('submission-a/20261213-01/p/analysis.json')),
        'openings': {
            'population_path': output_paths['eligible'].relative_to(ASSETS).as_posix(),
            'population_sha256': sha(output_paths['eligible']),
            'population_hash': eligible['population_hash'],
            'selection_seed': SELECTION_SEED,
            'selection_manifest': selection,
            'planned_pairs': PAIR_COUNT,
            'planned_games': PAIR_COUNT * 2,
            'eligible_population_size': eligible['population_size'],
            'execution_order': 'selection_manifest_order_pair_major_leg0_then_leg1',
        },
        'smoke': {
            'population_path': output_paths['smoke'].relative_to(ASSETS).as_posix(),
            'population_sha256': sha(output_paths['smoke']),
            'case_id': smoke_selected['case_id'],
            'orbit_id': smoke_selected['orbit_id'],
        },
        'audit_path': output_paths['audit'].relative_to(ASSETS).as_posix(),
        'audit_sha256': sha(output_paths['audit']),
        'match_seed': MATCH_SEED,
        'role_seed_derivation': 'harness.contracts.seed_for(master, case_id, role, repeat_index=0)',
        'role_seeds': [
            {
                'case_id': item['case_id'],
                'pair_id': contracts.pair_id_for(
                    item['case_id'],
                    {
                        'A': contracts.seed_for(MATCH_SEED, item['case_id'], 'A'),
                        'B': contracts.seed_for(MATCH_SEED, item['case_id'], 'B'),
                    },
                ),
                'A': contracts.seed_for(MATCH_SEED, item['case_id'], 'A'),
                'B': contracts.seed_for(MATCH_SEED, item['case_id'], 'B'),
            }
            for item in selected
        ],
        'bootstrap_seed': BOOTSTRAP_SEED,
        'runtime': {
            'python_version': sys.version,
            'python_executable': str(Path(sys.executable).resolve()),
            'python_executable_sha256': sha(Path(sys.executable).resolve()),
        },
        'diagnostics': {
            'record': [
                'external_genmove_time',
                'completed_depth',
                'nodes',
                'nps',
                'leaves',
                'process_cpu_time',
                'process_priority',
                'rss',
                'os_cpu_load',
                'cpu_probe_raw_samples',
                'power_source',
                'power_saver',
                'battery_percent',
                'standby_events',
            ],
            'F_internal_search_diagnostics': 'unavailable_in_frozen_submission',
            'cpu_probe_ratio_over_1_20': 'diagnostic_only',
        },
        'timeouts_s': {
            'startup': 5,
            'routine': 1,
            'genmove_external': 10,
            'target': 7,
            'mt_internal': 6.5,
        },
        'workers': 1,
        'power': {
            'ac_allowed': True,
            'battery_allowed_above_percent': 20,
            'battery_at_or_below_percent': 20,
            'pair_power_and_saver_state_must_remain_constant': True,
            'cpu_probe_ratio_over_1_20': 'diagnostic_only_no_stop_no_exclusion_no_retry',
            'standby_during_pair': 'environment_ineligible_if_objectively_recorded',
        },
        'retry': {
            'per_pair_limit': 1,
            'eligible_causes': [
                'verified_power_or_power_saver_transition',
                'verified_standby_transition',
            ],
            'ai_fault_or_protocol_violation': 'never_exclude_or_retry_as_environment_fault',
            'winner_reason': 'never_retry_by_outcome',
            'selected_attempt': 'first_attempt_meeting_registered_environment_and_evidence_conditions',
        },
        'analysis': {
            'profile': 'confirmatory-time',
            'source_schema': 5,
            'bootstrap_replicates': 20_000,
            'confidence': 0.95,
            'score_rate_minimum': 0.55,
            'score_interval_lower_exclusive': 0.5,
            'mean_margin_minimum_exclusive': 0,
            'margin_interval_lower_exclusive': 0,
            'all_50_pairs_and_100_games_required': True,
            'candidate_a_a2_and_smoke_not_combined': True,
        },
    }
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    replace_json(CONFIG, registration)
    return {
        'config': str(CONFIG.relative_to(ROOT)),
        'config_sha256': sha(CONFIG),
        'audit': str(output_paths['audit']),
        'audit_sha256': sha(output_paths['audit']),
        'eligible_pairs': len(eligible_entries),
        'selected_pairs': PAIR_COUNT,
        'phase7_overlap_orbits': audit['phase7_overlap_orbits'],
        'historical_overlap_orbits': audit['historical_overlap_orbits'],
        'teacher_overlap_orbits': len(teacher_orbits),
    }


def subprocess_check_output(*args: str) -> str:
    """登録時のsource commitを取得する。"""
    return subprocess.check_output(list(args), cwd=ROOT, text=True).strip()


def seal_registration() -> Raw:
    """公開済みmainのclean sourceと保存監査を再検証し、草案を実験前登録へ封印する。"""
    if not CONFIG.is_file():
        raise ValueError('candidate_b_draft_missing')
    if read(CONFIG).get('status') != 'draft_not_authorized_for_games':
        raise ValueError('candidate_b_draft_is_not_sealable')
    branch = subprocess_check_output('git', 'branch', '--show-current')
    commit = subprocess_check_output('git', 'rev-parse', 'HEAD')
    published = subprocess_check_output('git', 'rev-parse', 'origin/main')
    changes = subprocess_check_output('git', 'status', '--porcelain')
    if branch != 'main' or commit != published or changes:
        raise ValueError('candidate_b_seal_requires_clean_published_main')
    audit_result = _resume_saved_audit()
    registration = read(CONFIG)
    if registration.get('status') != 'draft_not_authorized_for_games':
        raise ValueError('candidate_b_rebuilt_draft_status_mismatch')
    registration['status'] = 'preregistered'
    registration['source_commit'] = commit
    registration['setup_script_sha256'] = sha(Path(__file__))
    replace_json(CONFIG, registration)
    return {
        'status': registration['status'],
        'source_commit': commit,
        'config': str(CONFIG.relative_to(ROOT)),
        'config_sha256': sha(CONFIG),
        'audit_sha256': audit_result['audit_sha256'],
        'planned_pairs': PAIR_COUNT,
        'planned_games': PAIR_COUNT * 2,
        'production_games_started': False,
    }


def main() -> int:
    """初回登録用の監査manifestを排他的に生成する。"""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('prepare', 'seal'))
    args = parser.parse_args()
    if args.command == 'prepare':
        print(json.dumps(prepare(), ensure_ascii=False, indent=2))
    elif args.command == 'seal':
        print(json.dumps(seal_registration(), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
