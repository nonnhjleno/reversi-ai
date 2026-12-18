"""TT-3のHash Move Ordering・値再利用・反復間再利用を独立プロセスで検証・集計する。

TT-2のworker/receipt基盤を再利用し、TT-3専用オプションとHashMove診断を
原証拠へ含める。各段階の登録内容は実行前に固定し、後から基準を変更しない。
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from harness import referee
from reversi_player import ai_engine, bitboard, manual_evaluation, timed_search
from tools import experiment_environment as environment
from tools import search_quality
from tools import tt_1, tt_2
from tools.development_pairs import _lease
from tools.experiment_environment import PowerPolicy

Raw = dict[str, Any]

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / 'evaluation_results/tt-3/20261219-01'
EXPERIMENT = 'tt-3-20261219-01'
CONFIG = ROOT / 'configs/tt_3/20261219-01.json'
MODE = tt_1.MODE
POWER = PowerPolicy(battery_stop_percent=20, require_ac=True)
CAPACITY = 262_144
PROBE_DEPTH = 2
STORE_DEPTH = 2
REFERENCE_LABEL = 's0'
STAGES = (
    'profile',
    'correctness',
    'screening',
    'final_fixed',
    'holdout_fixed',
    'endgame',
    'time65',
    'time90',
    'holdout_time65',
    'critical',
    'stage_e_fixed',
    'stage_e_time65',
    'stage_e_time90',
    'stage_e_endgame',
    'stage_e_critical',
    'stage_e_edge_fixed',
    'stage_e_hmo_unavailable',
)
REPEAT_STAGES = ('screening', 'final_fixed', 'holdout_fixed', 'stage_e_fixed')
STAGE_E_IDS = (
    'SQ-009',
    'SQ-010',
    'SQ-011',
    'SQ-025',
    'SQ-026',
    'SQ-041',
    'SQ-042',
    'SQ-057',
    'SQ-058',
    'SQ-073',
    'SQ-090',
    'SQ-091',
)
STAGE_E_ENDGAME_IDS = ('SQ-073', 'SQ-090', 'SQ-091')
STAGE_E_CRITICAL_IDS = ('SQ-074', 'SQ-076', 'SQ-089', 'SQ-092')
EDGE_FIXED_IDS = ('SQ-075', 'SQ-090', 'SQ-026')
HMO_UNAVAILABLE_IDS = ('SQ-073', 'SQ-091')
SCREENING_LABELS = ('s2', 's3', 's4')
HASH_FIELDS = (
    'lookups',
    'hits',
    'legal',
    'illegal',
    'first_explored',
    'first_cutoffs',
    'same_iteration_hits',
    'cross_iteration_hits',
    'duplicate_moves_avoided',
    'lookup_ns',
)
ORDERING_FIELDS = (
    'ordering_ns',
    'root_ordering_ns',
    'internal_ordering_ns',
    'ordering_nodes',
    'first_cutoffs',
    'eager_attempts',
    'eager_cutoffs',
    'pv_exact_nodes',
    'pv_exact_best',
)


def _candidate(
    label: str,
    *,
    value_reuse: bool,
    move_ordering: bool,
    iteration_reuse: bool,
    capacity: int = CAPACITY,
    profile: bool = False,
) -> Raw:
    """TT-3の固定構成を表す候補辞書を返す。"""
    base = tt_2._candidate(
        label,
        capacity=capacity,
        key_mode='packed',
        replacement='always',
        ways=1,
        min_probe_depth=PROBE_DEPTH,
        min_store_depth=STORE_DEPTH,
        profile=profile,
    )
    base['tt_value_reuse'] = value_reuse
    base['tt_move_ordering'] = move_ordering
    base['tt_iteration_reuse'] = iteration_reuse
    return base


def _s0(*, profile: bool = False) -> Raw:
    """TT無効条件を返す。"""
    return _candidate(
        's0',
        value_reuse=False,
        move_ordering=False,
        iteration_reuse=False,
        capacity=0,
        profile=profile,
    )


def _s1(*, profile: bool = False) -> Raw:
    """値再利用だけを有効にしたtt2_best相当を返す。"""
    return _candidate(
        's1',
        value_reuse=True,
        move_ordering=False,
        iteration_reuse=True,
        profile=profile,
    )


def _s2(*, profile: bool = False) -> Raw:
    """値再利用なしのHash Move Ordering単独（同一残り深度）を返す。"""
    return _candidate(
        's2',
        value_reuse=False,
        move_ordering=True,
        iteration_reuse=False,
        profile=profile,
    )


def _s3(*, profile: bool = False) -> Raw:
    """値再利用と同一残り深度Hash Move Orderingを返す。"""
    return _candidate(
        's3',
        value_reuse=True,
        move_ordering=True,
        iteration_reuse=False,
        profile=profile,
    )


def _s4(*, profile: bool = False) -> Raw:
    """s3に反復間の異なる深度のHash Move再利用を加える。"""
    return _candidate(
        's4',
        value_reuse=True,
        move_ordering=True,
        iteration_reuse=True,
        profile=profile,
    )


def _all_conditions(*, profile: bool = False) -> list[Raw]:
    """s0〜s4の固定条件を返す。"""
    return [
        _s0(profile=profile),
        _s1(profile=profile),
        _s2(profile=profile),
        _s3(profile=profile),
        _s4(profile=profile),
    ]


def _main_positions() -> list[Raw]:
    """開発用主集合24局面を返す。"""
    return tt_2._main_positions()


def _holdout_positions() -> list[Raw]:
    """開発用検証24局面を返す。"""
    return tt_2._holdout_positions()


def _positions(ids: tuple[str, ...]) -> list[Raw]:
    """開発母集団から指定IDの局面を指定順で返す。"""
    return tt_2._positions(ids)


def _correctness_positions() -> list[Raw]:
    """Stage B用にPASS・同点・終盤と主集合先頭4局面を返す。"""
    fixtures = tt_1._endgame_fixtures()
    selected = [fixtures[0], fixtures[2], fixtures[5]]
    positions: list[Raw] = [
        {
            'id': str(fixture['id']),
            'board': list(cast(list[str], fixture['board'])),
            'to_move': str(fixture['to_move']),
        }
        for fixture in selected
    ]
    for record in _main_positions()[:4]:
        positions.append(
            {
                'id': str(record['id']),
                'board': list(cast(list[str], record['board'])),
                'to_move': str(record['to_move']),
            }
        )
    if len({str(row['id']) for row in positions}) != len(positions):
        raise ValueError('correctness_position_duplicate')
    return positions


def _stage_e_endgame_fixtures() -> list[Raw]:
    """Stage E用に選定未使用の開発終盤局面を返す。"""
    fixtures: list[Raw] = []
    for record in _positions(STAGE_E_ENDGAME_IDS):
        fixtures.append(
            {
                'id': str(record['id']),
                'board': list(cast(list[str], record['board'])),
                'to_move': str(record['to_move']),
                'empties': int(record['empties']),
                'source': 'stage_e_unused_development',
            }
        )
    return fixtures


def _source_manifest() -> dict[str, str]:
    """実行コード・設定・局面集合の実bytesハッシュを返す。"""
    manifest = tt_2._source_manifest()
    manifest['tools/tt_3.py'] = tt_1._file_sha(ROOT / 'tools/tt_3.py')
    manifest['configs/tt_3/20261219-01.json'] = tt_1._file_sha(CONFIG)
    return manifest


def _read_selection(path: Path) -> Raw:
    """直前段階の選択結果を読み込む。"""
    if not path.is_file():
        raise ValueError('previous_selection_required:' + str(path))
    return tt_1._read_json(path)


def _selected_candidate(base: Path, label: str = 'tt3_best') -> Raw:
    """screeningの選択結果から最終比較候補を作る。"""
    selected = _read_selection(base / 'screening' / 'selection.json')
    best = dict(cast(Raw, selected['selected']))
    best['label'] = label
    return best


def _stage_candidates(stage: str, base: Path) -> tuple[list[Raw], list[Raw]]:
    """段階の比較候補と参照条件を、前段階の選択から決定的に生成する。"""
    off = [_s0()]
    if stage == 'profile':
        return _all_conditions(profile=True), off
    if stage in ('correctness', 'screening'):
        return _all_conditions(), off
    if stage in (
        'final_fixed',
        'holdout_fixed',
        'endgame',
        'time65',
        'time90',
        'holdout_time65',
        'critical',
        'stage_e_fixed',
        'stage_e_time65',
        'stage_e_time90',
        'stage_e_endgame',
        'stage_e_critical',
    ):
        return [_s0(), _s1(), _selected_candidate(base)], off
    if stage == 'stage_e_edge_fixed':
        best = _selected_candidate(base)
        edge = dict(best)
        edge['label'] = 'edge_hmo_cap2'
        edge['tt_capacity'] = 2
        return [_s0(), dict(best), edge], off
    if stage == 'stage_e_hmo_unavailable':
        return [_s0(), _selected_candidate(base)], off
    raise ValueError('unknown_stage:' + stage)


def _policy_for(budget: str) -> timed_search.ResponsePolicy:
    """固定6.5秒・時間優先・Stage E用固定D2の予算を返す。"""
    if budget == 'fixed2':
        return timed_search.ResponsePolicy(
            target_ns=7_000_000_000,
            new_depth_margin_ns=1_000_000_000,
            stop_margin_ns=500_000_000,
            max_depth=2,
            research_depth=None,
        )
    return tt_1._policy_for(budget)


def _legal(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    """独立refereeの合法手列挙を返す。"""
    return tuple(referee.legal_moves(rows, color))


def _worker(request_path: Path) -> int:
    """独立プロセスでTT-3の1探索を実行し、JSONだけをstdoutへ出す。"""
    request = tt_1._read_json(request_path)
    board = request.get('board')
    if not isinstance(board, list) or any(not isinstance(row, str) for row in board):
        raise ValueError('invalid_request_board')
    rows = tuple(cast(list[str], board))
    color = str(request['to_move'])
    ai_engine.validate_position(rows, color)
    capacity = ai_engine.validate_tt_capacity(request['tt_capacity'])
    budget = str(request['budget'])
    policy = _policy_for(budget)
    legal = bitboard.BitPosition.from_rows(rows).legal_moves(color)
    stats = ai_engine.TTDiagnostics()
    iterations: list[timed_search.Iteration] = []
    ordering = timed_search.OrderingDiagnostics()
    hash_stats = timed_search.HashMoveDiagnostics()
    started = time.perf_counter_ns()
    result = timed_search.search_iterative(
        rows,
        color,
        legal,
        _legal,
        referee.apply_move,
        command_received_ns=started,
        policy=policy,
        tt_capacity=capacity,
        tt_stats=stats,
        iterations=iterations,
        ordering_stats=ordering,
        hash_move_stats=hash_stats,
        move_ordering=MODE,
        board_backend='bitboard',
        bitboard_evaluator=manual_evaluation.evaluator('manual-mobility'),
        tt_key_mode=str(request['tt_key_mode']),
        tt_replacement=str(request['tt_replacement']),
        tt_ways=int(request['tt_ways']),
        tt_min_probe_depth=int(request['tt_min_probe_depth']),
        tt_min_store_depth=int(request['tt_min_store_depth']),
        tt_profile=bool(request['tt_profile']),
        tt_value_reuse=request['tt_value_reuse'],
        tt_move_ordering=request['tt_move_ordering'],
        tt_iteration_reuse=request['tt_iteration_reuse'],
    )
    elapsed_ns = time.perf_counter_ns() - started
    payload: Raw = {
        'request_id': request['run_id'],
        'stage': request['stage'],
        'position_id': request['position_id'],
        'condition': request['condition'],
        'budget': budget,
        'tt_capacity': capacity,
        'tt_config': {
            'tt_key_mode': request['tt_key_mode'],
            'tt_replacement': request['tt_replacement'],
            'tt_ways': request['tt_ways'],
            'tt_min_probe_depth': request['tt_min_probe_depth'],
            'tt_min_store_depth': request['tt_min_store_depth'],
            'tt_profile': request['tt_profile'],
            'tt_value_reuse': request['tt_value_reuse'],
            'tt_move_ordering': request['tt_move_ordering'],
            'tt_iteration_reuse': request['tt_iteration_reuse'],
        },
        'mode': MODE,
        'policy': asdict(policy),
        'result': asdict(result),
        'iterations': [asdict(item) for item in iterations],
        'ordering': asdict(ordering),
        'hash_move_diagnostics': asdict(hash_stats),
        'tt_diagnostics': asdict(stats),
        'search_elapsed_ns': elapsed_ns,
        'peak_working_set_bytes': tt_1._peak_working_set(),
        'python': sys.version,
        'executable': sys.executable,
    }
    # Windowsの既定コードページに依存せず、親がUTF-8 JSONとして読めるようにする。
    print(json.dumps(payload, ensure_ascii=True, allow_nan=False), flush=True)
    return 0


def _request(
    stage: str,
    candidate: Raw,
    position_id: str,
    board: list[str],
    to_move: str,
    budget: str,
    repeat: int = 0,
) -> Raw:
    """TT-3の再利用オプションを含む固定requestを作る。"""
    request = tt_2._request(stage, candidate, position_id, board, to_move, budget, repeat=repeat)
    request['tt_value_reuse'] = candidate['tt_value_reuse']
    request['tt_move_ordering'] = candidate['tt_move_ordering']
    request['tt_iteration_reuse'] = candidate['tt_iteration_reuse']
    return request


def _run_worker(request: Raw, output: Path) -> Raw:
    """TT-3 workerを独立プロセスで実行し、環境・原証拠receiptを保存する。"""
    return tt_2._run_worker(request, output, worker_module='tools.tt_3')


def _run_positions(
    output: Path,
    stage: str,
    conditions: list[Raw],
    positions: list[Raw],
    budget: str,
    repeats: int = 1,
) -> None:
    """候補と局面の条件順を回転し、指定反復数だけ独立プロセスで実行する。"""
    for index, record in enumerate(positions):
        for repeat in range(repeats):
            ordered = conditions if (index + repeat) % 2 == 0 else list(reversed(conditions))
            for candidate in ordered:
                request = _request(
                    stage,
                    candidate,
                    str(record['id']),
                    cast(list[str], record['board']),
                    str(record['to_move']),
                    budget,
                    repeat=repeat,
                )
                receipt = _run_worker(request, output)
                print(
                    stage,
                    record['id'],
                    candidate['label'],
                    repeat,
                    receipt['worker']['result']['completed_depth'],
                    receipt['worker']['result']['stop_reason'],
                    flush=True,
                )


def _run_endgame_fixtures(
    output: Path, stage: str, conditions: list[Raw], fixtures: list[Raw]
) -> None:
    """独立oracleと各条件の終盤完全読みを取得する。"""
    tt_1._write_json(output / 'endgame-fixtures.json', fixtures)
    oracle_rows: list[Raw] = []
    for fixture in fixtures:
        rows = tuple(cast(list[str], fixture['board']))
        color = str(fixture['to_move'])
        try:
            exact = search_quality.exact_endgame(
                rows,
                color,
                max_empties=12,
                max_nodes=int(tt_1.ENDGAME_LIMITS['max_nodes']),
                max_seconds=float(tt_1.ENDGAME_LIMITS['max_seconds']),
            )
            oracle: Raw = {'status': 'complete', 'result': exact}
        except search_quality.ExactSearchLimit as error:
            oracle = {'status': 'limit', 'reason': str(error)}
        tt_1._write_json(
            output / 'endgame-oracle' / (str(fixture['id']) + '.json'),
            {'fixture': fixture, 'limits': tt_1.ENDGAME_LIMITS, 'oracle': oracle},
        )
        oracle_rows.append({'id': fixture['id'], **oracle})
    tt_1._write_json(output / 'endgame-oracle' / 'summary.json', oracle_rows)
    for index, fixture in enumerate(fixtures):
        ordered = conditions if index % 2 == 0 else list(reversed(conditions))
        for candidate in ordered:
            request = _request(
                stage,
                candidate,
                str(fixture['id']),
                cast(list[str], fixture['board']),
                str(fixture['to_move']),
                'endgame',
            )
            receipt = _run_worker(request, output)
            print(
                stage,
                fixture['id'],
                candidate['label'],
                receipt['worker']['result']['stop_reason'],
                flush=True,
            )


def _run_time9_safe(
    output: Path,
    conditions: list[Raw],
    *,
    position_id: str,
    preflight_stage: str,
) -> bool:
    """9秒条件の前に最有力候補で1探索と実通信環境を確認し、失敗時は本測定を行わない。"""
    record = _positions((position_id,))[0]
    candidate = conditions[-1]
    request = _request(
        preflight_stage,
        candidate,
        position_id,
        cast(list[str], record['board']),
        str(record['to_move']),
        'time9.0',
    )
    receipt = _run_worker(request, output)
    worker = receipt['worker']
    result = worker['result']
    elapsed = int(worker['search_elapsed_ns'])
    wall = int(receipt['process_wall_ns'])
    hash_stats = cast(Raw, worker.get('hash_move_diagnostics', {}))
    safe = (
        elapsed <= 9_000_000_000
        and wall <= 10_000_000_000
        and result['move'] is not None
        and int(hash_stats.get('illegal', 0)) == 0
        and receipt['stderr_sha256'] == tt_1._bytes_sha(b'')
    )
    tt_1._write_json(
        output / preflight_stage / 'result.json',
        {
            'safe': safe,
            'search_elapsed_ns': elapsed,
            'process_wall_ns': wall,
            'condition': candidate['label'],
            'position_id': position_id,
            'result': result,
        },
    )
    return safe


def _run_critical_ids(
    output: Path,
    conditions: list[Raw],
    ids: tuple[str, ...],
    *,
    stage_prefix: str,
) -> None:
    """指定の敗着・Critical局面を固定D6と時間優先で追加診断する。"""
    positions = {str(row['id']): row for row in _positions(ids)}
    rows_out: list[Raw] = []
    for budget, stage in (
        ('fixed6.5', f'{stage_prefix}-fixed65'),
        ('time6.5', f'{stage_prefix}-time65'),
    ):
        for position_id in ids:
            record = positions[position_id]
            for candidate in conditions:
                request = _request(
                    stage,
                    candidate,
                    position_id,
                    cast(list[str], record['board']),
                    str(record['to_move']),
                    budget,
                )
                receipt = _run_worker(request, output)
                rows_out.append(
                    {
                        'position_id': position_id,
                        'budget': budget,
                        'condition': candidate['label'],
                        'receipt': {
                            'process_wall_ns': receipt['process_wall_ns'],
                            'environment_ok': receipt['environment_ok'],
                            'worker': receipt['worker'],
                        },
                    }
                )
    tt_1._write_json(output / 'critical-runs.json', rows_out)


def _hash_totals_from_rows(rows: list[Raw]) -> dict[str, int]:
    """HashMove診断の整数項目を合計する。"""
    totals = {field: 0 for field in HASH_FIELDS}
    for row in rows:
        worker = cast(Raw, row['worker'])
        hm = worker.get('hash_move_diagnostics')
        if not isinstance(hm, dict):
            raise ValueError('hash_move_diagnostics_required')
        for field in HASH_FIELDS:
            totals[field] += int(hm.get(field, 0))
    return totals


def _hash_rates(totals: dict[str, int]) -> dict[str, float | None]:
    """HashMove診断の分母付き率を返す。"""
    lookups = totals['lookups']
    hits = totals['hits']
    legal = totals['legal']
    first = totals['first_explored']
    return {
        'acquisition_rate': hits / lookups if lookups else None,
        'legal_rate': legal / hits if hits else None,
        'first_explored_rate': first / legal if legal else None,
        'first_cutoff_rate': totals['first_cutoffs'] / first if first else None,
        'same_iteration_hit_rate': totals['same_iteration_hits'] / hits if hits else None,
        'cross_iteration_hit_rate': totals['cross_iteration_hits'] / hits if hits else None,
        'duplicate_avoided_rate': (totals['duplicate_moves_avoided'] / legal if legal else None),
    }


def _aggregate_condition(rows: list[Raw]) -> Raw:
    """1条件の探索量・HashMove・Ordering・TT管理・メモリを集計する。"""
    base = tt_2._aggregate_condition(rows)
    if not rows:
        return base
    workers = [cast(Raw, row['worker']) for row in rows]
    hash_totals = _hash_totals_from_rows(rows)
    base['hash_move'] = {**hash_totals, 'rates': _hash_rates(hash_totals)}
    ordering_totals = {field: 0 for field in ORDERING_FIELDS}
    for worker in workers:
        ordering = cast(Raw, worker.get('ordering', {}))
        for field in ORDERING_FIELDS:
            ordering_totals[field] += int(ordering.get(field, 0))
    base['ordering'] = ordering_totals
    tt = cast(Raw, base.get('tt', {}))
    tt_management = 0
    for field in ('key_ns', 'index_ns', 'probe_ns', 'store_ns', 'move_ns'):
        value = tt.get(field, 0)
        if isinstance(value, int):
            tt_management += value
    base['tt_management_ns'] = tt_management
    return base


def _illegal_hash_moves(rows: list[Raw]) -> int:
    """条件内の不正Hash Move件数を返す。"""
    return _hash_totals_from_rows(rows)['illegal']


def _analyze_fixed(output: Path, stage: str, conditions: list[Raw]) -> Raw:
    """固定深度の候補をs0と照合し、性能・診断・因子別効果を集計する。"""
    rows = tt_2._load_stage_receipts(output, stage)
    if not rows:
        raise ValueError('stage_receipts_required:' + stage)
    grouped = tt_2._grouped_receipts(rows)
    labels = [str(candidate['label']) for candidate in conditions]
    pair_rows: list[Raw] = []
    correctness: dict[str, Raw] = {}
    for label in labels:
        mismatches: list[Raw] = []
        for position_id, pair in sorted(grouped.items()):
            references = pair.get(REFERENCE_LABEL)
            tested_list = pair.get(label)
            if not references or not tested_list:
                raise ValueError('incomplete_pair:' + position_id + ':' + label)
            if label == REFERENCE_LABEL:
                continue
            if len(references) != len(tested_list):
                raise ValueError('repeat_count_mismatch:' + position_id + ':' + label)
            for repeat, (reference, tested) in enumerate(zip(references, tested_list)):
                ref_result = reference['worker']['result']
                our_result = tested['worker']['result']
                if (ref_result['move'], ref_result['value'], ref_result['completed_depth']) != (
                    our_result['move'],
                    our_result['value'],
                    our_result['completed_depth'],
                ):
                    mismatches.append(
                        {
                            'position_id': position_id,
                            'repeat': repeat,
                            'reference': {
                                'move': ref_result['move'],
                                'value': ref_result['value'],
                                'completed_depth': ref_result['completed_depth'],
                            },
                            'tested': {
                                'move': our_result['move'],
                                'value': our_result['value'],
                                'completed_depth': our_result['completed_depth'],
                            },
                        }
                    )
                ref_steps = {
                    int(item['depth']): item
                    for item in reference['worker']['iterations']
                    if item['completed']
                }
                our_steps = {
                    int(item['depth']): item
                    for item in tested['worker']['iterations']
                    if item['completed']
                }
                for depth in sorted(ref_steps.keys() & our_steps.keys()):
                    left, right = ref_steps[depth], our_steps[depth]
                    if (left['move'], left['value']) != (right['move'], right['value']):
                        mismatches.append(
                            {
                                'position_id': position_id,
                                'repeat': repeat,
                                'depth': depth,
                                'reference_move': left['move'],
                                'tested_move': right['move'],
                                'reference_value': left['value'],
                                'tested_value': right['value'],
                            }
                        )
                    pair_rows.append(
                        {
                            'position_id': position_id,
                            'condition': label,
                            'repeat': repeat,
                            'depth': depth,
                            'reference_move': left['move'],
                            'tested_move': right['move'],
                            'reference_value': left['value'],
                            'tested_value': right['value'],
                            'reference_nodes': left['nodes'],
                            'tested_nodes': right['nodes'],
                            'reference_elapsed_ns': left['elapsed_ns'],
                            'tested_elapsed_ns': right['elapsed_ns'],
                        }
                    )
        tested_rows = [row for row in rows if str(row['request']['condition']) == label]
        correctness[label] = {
            'mismatch_count': len(mismatches),
            'mismatches': mismatches,
            'hash_move_illegal_count': _illegal_hash_moves(tested_rows),
        }
    aggregates: dict[str, Raw] = {}
    for label in labels:
        selected = [row for row in rows if str(row['request']['condition']) == label]
        aggregates[label] = _aggregate_condition(selected)
    reference = aggregates[REFERENCE_LABEL]
    ref_elapsed = int(reference['total_elapsed_ns'])
    ref_nodes = int(reference['total_nodes'])
    comparisons: dict[str, Raw] = {}
    for label in labels:
        aggregate = aggregates[label]
        elapsed = int(aggregate['total_elapsed_ns'])
        nodes = int(aggregate['total_nodes'])
        mismatch_count = int(correctness[label]['mismatch_count'])
        illegal = int(correctness[label]['hash_move_illegal_count'])
        comparisons[label] = {
            'mismatch_count': mismatch_count,
            'hash_move_illegal_count': illegal,
            'eligible_correctness': mismatch_count == 0
            and illegal == 0
            and bool(aggregate['all_completed_depth_6']),
            'all_completed_depth_6': aggregate['all_completed_depth_6'],
            'total_elapsed_ns': elapsed,
            'total_nodes': nodes,
            'nps': aggregate['nps'],
            'time_change_percent': (
                (elapsed - ref_elapsed) / ref_elapsed * 100 if ref_elapsed else None
            ),
            'node_change_percent': ((nodes - ref_nodes) / ref_nodes * 100 if ref_nodes else None),
            'meets_5pct_target': elapsed <= ref_elapsed * 0.95,
            'hash_move': aggregate['hash_move'],
            'ordering_ns': aggregate['ordering']['ordering_ns'],
            'tt_management_ns': aggregate['tt_management_ns'],
            'peak_working_set_bytes_max': aggregate.get('peak_working_set_bytes_max'),
        }
    effects: dict[str, Raw] = {}
    for name, tested_label, base_label in (
        ('hmo_without_value_s2_vs_s0', 's2', 's0'),
        ('hmo_on_value_s3_vs_s1', 's3', 's1'),
        ('iteration_reuse_s4_vs_s3', 's4', 's3'),
        ('value_reuse_under_hmo_s3_vs_s2', 's3', 's2'),
    ):
        if tested_label not in comparisons or base_label not in comparisons:
            continue
        tested = comparisons[tested_label]
        baseline = comparisons[base_label]
        base_elapsed = int(baseline['total_elapsed_ns'])
        base_nodes = int(baseline['total_nodes'])
        effects[name] = {
            'tested': tested_label,
            'baseline': base_label,
            'time_change_percent': (
                (int(tested['total_elapsed_ns']) - base_elapsed) / base_elapsed * 100
                if base_elapsed
                else None
            ),
            'node_change_percent': (
                (int(tested['total_nodes']) - base_nodes) / base_nodes * 100 if base_nodes else None
            ),
        }
    return {
        'format_version': 1,
        'experiment': EXPERIMENT,
        'stage': stage,
        'reference': REFERENCE_LABEL,
        'positions': len(grouped),
        'conditions': aggregates,
        'correctness': correctness,
        'comparisons': comparisons,
        'effects': effects,
        '_pair_rows': pair_rows,
    }


def _select_from_fixed(summary: Raw, conditions: list[Raw], *, stage: str) -> Raw:
    """s2〜s4から正確性を満たす最有力候補を事前登録順で選ぶ。"""
    comparisons = cast(dict[str, Raw], summary['comparisons'])
    eligible: list[Raw] = []
    labels = {str(candidate['label']) for candidate in conditions}
    for candidate in conditions:
        label = str(candidate['label'])
        if label not in SCREENING_LABELS or label not in labels:
            continue
        comparison = comparisons[label]
        if comparison['mismatch_count'] != 0:
            continue
        if comparison['hash_move_illegal_count'] != 0:
            continue
        if not comparison['all_completed_depth_6']:
            continue
        aggregate = cast(dict[str, Raw], summary['conditions'])[label]
        eligible.append(
            {
                'label': label,
                'candidate': candidate,
                'total_elapsed_ns': int(comparison['total_elapsed_ns']),
                'total_nodes': int(comparison['total_nodes']),
                'peak_working_set_bytes_max': aggregate.get('peak_working_set_bytes_max'),
                'time_change_percent': comparison['time_change_percent'],
                'node_change_percent': comparison['node_change_percent'],
                'meets_5pct_target': comparison['meets_5pct_target'],
            }
        )
    if not eligible:
        raise ValueError('no_eligible_candidate:' + stage)
    eligible.sort(
        key=lambda item: (
            int(item['total_elapsed_ns']),
            int(item['total_nodes']),
            int(item['peak_working_set_bytes_max'] or 0),
            str(item['label']),
        )
    )
    selected_row = eligible[0]
    selected = dict(cast(Raw, selected_row['candidate']))
    return {
        'stage': stage,
        'rule': (
            's2-s4 only: mismatch_count==0, all completed D1-D6, illegal hash moves 0; '
            'then minimal total fixed-depth elapsed_ns, total_nodes, peak memory, label'
        ),
        'eligible': eligible,
        'selected': selected,
        'selected_label': selected_row['label'],
        'meets_5pct_target': selected_row['meets_5pct_target'],
    }


def _int_or_zero(value: object) -> int:
    """集計値が整数でない場合も0として扱う補助。"""
    return int(value) if isinstance(value, int) else 0


def _analyze_profile(summary: Raw) -> Raw:
    """Stage Cのプロファイル時間とHash Move/TT管理費用を集計する。"""
    conditions = cast(dict[str, Raw], summary['conditions'])
    reference = conditions[REFERENCE_LABEL]
    out: Raw = {'conditions': {}}
    out_conditions = cast(dict[str, Raw], out['conditions'])
    for label, aggregate in conditions.items():
        tt = cast(Raw, aggregate['tt'])
        probes = _int_or_zero(tt.get('probes', 0))
        stores = _int_or_zero(tt.get('stores', 0))
        key_ns = _int_or_zero(tt.get('key_ns', 0))
        index_ns = _int_or_zero(tt.get('index_ns', 0))
        probe_ns = _int_or_zero(tt.get('probe_ns', 0))
        store_ns = _int_or_zero(tt.get('store_ns', 0))
        tt_total = key_ns + index_ns + probe_ns + store_ns
        nodes = int(aggregate['total_nodes'])
        ordering = cast(Raw, aggregate['ordering'])
        out_conditions[label] = {
            'total_nodes': nodes,
            'total_elapsed_ns': aggregate['total_elapsed_ns'],
            'nps': aggregate['nps'],
            'probes': probes,
            'stores': stores,
            'stores_per_probe': stores / probes if probes else None,
            'tt_total_ns': tt_total,
            'tt_ns_per_node': tt_total / nodes if nodes else None,
            'key_ns': key_ns,
            'index_ns': index_ns,
            'probe_ns': probe_ns,
            'store_ns': store_ns,
            'move_ns': _int_or_zero(tt.get('move_ns', 0)),
            'init_ns': _int_or_zero(tt.get('init_ns', 0)),
            'peak_entries': tt.get('peak_entries'),
            'collisions': tt.get('collisions'),
            'replacements': tt.get('replacements'),
            'probes_per_node': probes / nodes if nodes else None,
            'nps_vs_off': (
                float(aggregate['nps']) / float(reference['nps']) if reference['nps'] else None
            ),
            'ordering_ns': ordering['ordering_ns'],
            'tt_management_ns': aggregate['tt_management_ns'],
            'hash_move': aggregate['hash_move'],
        }
    return out


def _analyze_endgame(output: Path, stage: str) -> Raw:
    """終盤fixtureを独立oracleと照合する。"""
    raw_fixtures = json.loads((output / 'endgame-fixtures.json').read_text(encoding='utf-8'))
    if not isinstance(raw_fixtures, list):
        raise ValueError('endgame_fixture_list_required')
    fixture_list = cast(list[Raw], raw_fixtures)
    rows = tt_2._load_stage_receipts(output, stage)
    grouped: dict[str, dict[str, Raw]] = {}
    for receipt in rows:
        request = receipt['request']
        grouped.setdefault(str(request['position_id']), {})[str(request['condition'])] = receipt
    results: list[Raw] = []
    mismatches: list[str] = []
    unverified: list[str] = []
    for fixture in fixture_list:
        position_id = str(fixture['id'])
        oracle_doc = tt_1._read_json(output / 'endgame-oracle' / (position_id + '.json'))
        oracle = cast(Raw, oracle_doc['oracle'])
        optimal: list[str] = []
        expected_value: float | None = None
        if oracle['status'] == 'complete':
            exact = cast(Raw, oracle['result'])
            optimal = [str(move) for move in exact['optimal_moves']]
            expected_value = tt_1._terminal_value(int(exact['margin']))
        for label, receipt in sorted(grouped.get(position_id, {}).items()):
            worker = cast(Raw, receipt['worker'])
            result = cast(Raw, worker['result'])
            move = result['move']
            selected = f'{move[0]} {move[1]}' if move is not None else None
            completed = result['stop_reason'] == 'terminal_depth_completed'
            illegal = int(cast(Raw, worker.get('hash_move_diagnostics', {})).get('illegal', 0))
            if illegal:
                status = 'illegal_hash_move'
                mismatches.append(f'{position_id}:{label}:illegal')
            elif oracle['status'] != 'complete':
                status = 'oracle_unavailable'
            elif not completed:
                status = 'search_incomplete'
            elif selected not in optimal or result['value'] != expected_value:
                status = 'mismatch'
                mismatches.append(f'{position_id}:{label}')
            else:
                status = 'match'
            if oracle['status'] != 'complete' or not completed:
                unverified.append(f'{position_id}:{label}')
            results.append(
                {
                    'position_id': position_id,
                    'condition': label,
                    'status': status,
                    'move': result['move'],
                    'value': result['value'],
                    'optimal': selected in optimal if oracle['status'] == 'complete' else None,
                    'completed_depth': result['completed_depth'],
                    'stop_reason': result['stop_reason'],
                    'nodes': result['nodes'],
                    'elapsed_ns': worker['search_elapsed_ns'],
                    'hash_move_illegal': illegal,
                }
            )
    return {
        'fixtures': len(fixture_list),
        'runs': len(results),
        'mismatch_count': len(mismatches),
        'mismatches': mismatches,
        'unverified_count': len(unverified),
        'unverified': unverified,
        'rows': results,
    }


def _analyze_timed(output: Path, stage: str) -> Raw:
    """時間制限比較を条件別に集計し、D8参照・局面別完了深度を付ける。"""
    rows = tt_2._load_stage_receipts(output, stage)
    if not rows:
        return {'status': 'not_run', 'runs': 0}
    position_ids = sorted({str(row['request']['position_id']) for row in rows})
    references = tt_1._load_reference(position_ids)
    labels = sorted({str(row['request']['condition']) for row in rows})
    target_ns = 9_000_000_000 if stage in ('time90', 'stage_e_time90') else 6_500_000_000
    by_position: dict[str, dict[str, list[int]]] = {}
    for row in rows:
        label = str(row['request']['condition'])
        position_id = str(row['request']['position_id'])
        depth = int(row['worker']['result']['completed_depth'])
        by_position.setdefault(label, {}).setdefault(position_id, []).append(depth)
    depth_by_position = {
        label: {
            position_id: statistics.mean(values) for position_id, values in sorted(items.items())
        }
        for label, items in by_position.items()
    }
    baseline = depth_by_position.get(REFERENCE_LABEL, {})
    by_condition: Raw = {}
    for label in labels:
        selected = [row for row in rows if str(row['request']['condition']) == label]
        aggregate = _aggregate_condition(selected)
        aggregate['reference_metrics'] = tt_1._reference_metrics(selected, references)
        aggregate['response_over_7s'] = sum(
            int(row['process_wall_ns']) > 7_000_000_000 for row in selected
        )
        aggregate['response_over_9_5s'] = sum(
            int(row['process_wall_ns']) > 9_500_000_000 for row in selected
        )
        aggregate['response_over_10s'] = sum(
            int(row['process_wall_ns']) > 10_000_000_000 for row in selected
        )
        aggregate['search_over_target'] = sum(
            int(row['worker']['search_elapsed_ns']) > target_ns for row in selected
        )
        stop_reasons: dict[str, int] = {}
        for row in selected:
            reason = str(row['worker']['result']['stop_reason'])
            stop_reasons[reason] = stop_reasons.get(reason, 0) + 1
        aggregate['stop_reason_counts'] = stop_reasons
        aggregate['completed_depth_by_position'] = depth_by_position.get(label, {})
        aggregate['completed_depth_diff_vs_s0_by_position'] = {
            position_id: value - baseline[position_id]
            for position_id, value in depth_by_position.get(label, {}).items()
            if position_id in baseline
        }
        by_condition[label] = aggregate
    return {'status': 'complete', 'runs': len(rows), 'by_condition': by_condition}


def _analyze_critical(output: Path, ids: tuple[str, ...]) -> Raw:
    """指定Critical局面を保存済み独立oracleと照合する。"""
    critical_path = output / 'critical-runs.json'
    if not critical_path.is_file():
        return {'status': 'not_run'}
    loaded = json.loads(critical_path.read_text(encoding='utf-8'))
    if not isinstance(loaded, list):
        raise ValueError('critical_runs_list_required')
    rows = cast(list[Raw], loaded)
    references: dict[str, Raw] = {}
    for position_id in ids:
        receipt = tt_1._read_json(tt_1.REFERENCE_DIR / f'{position_id}.json')
        row = receipt.get('row')
        if not isinstance(row, dict):
            raise ValueError('reference_row_required')
        exact = row.get('exact')
        if row.get('exact_status') != 'oracle_agrees' or not isinstance(exact, dict):
            raise ValueError('oracle_reference_required:' + position_id)
        references[position_id] = {
            'optimal_moves': [str(move) for move in exact['optimal_moves']],
            'margin': int(exact['margin']),
        }
    details: list[Raw] = []
    mismatches = 0
    incomplete = 0
    for row in rows:
        position_id = str(row['position_id'])
        receipt = cast(Raw, row['receipt'])
        worker = cast(Raw, receipt['worker'])
        result = cast(Raw, worker['result'])
        move = result['move']
        selected = f'{move[0]} {move[1]}' if move is not None else None
        reference = references[position_id]
        expected = tt_1._terminal_value(int(reference['margin']))
        completed = result['stop_reason'] in ('max_depth_completed', 'terminal_depth_completed')
        optimal = selected in reference['optimal_moves']
        value_matches = result['value'] == expected
        illegal = int(cast(Raw, worker.get('hash_move_diagnostics', {})).get('illegal', 0))
        if not (optimal and value_matches) or illegal:
            mismatches += 1
        if not completed:
            incomplete += 1
        details.append(
            {
                'position_id': position_id,
                'budget': row['budget'],
                'condition': row['condition'],
                'selected_move': selected,
                'selected_value': result['value'],
                'optimal': optimal,
                'value_matches': value_matches,
                'hash_move_illegal': illegal,
                'completed': completed,
                'completed_depth': result['completed_depth'],
                'stop_reason': result['stop_reason'],
                'nodes': result['nodes'],
                'elapsed_ns': worker['search_elapsed_ns'],
                'peak_working_set_bytes': worker['peak_working_set_bytes'],
            }
        )
    return {
        'status': 'complete',
        'rows': len(details),
        'mismatch_count': mismatches,
        'incomplete_count': incomplete,
        'details': details,
    }


def _analyze_edge(output: Path, stage: str) -> Raw:
    """Hash Move取得不能・合法手数極端のフォールバック一致を集計する。"""
    rows = tt_2._load_stage_receipts(output, stage)
    if not rows:
        return {'status': 'not_run', 'runs': 0}
    grouped = tt_2._grouped_receipts(rows)
    labels = sorted({str(row['request']['condition']) for row in rows})
    aggregates = {
        label: _aggregate_condition(
            [row for row in rows if str(row['request']['condition']) == label]
        )
        for label in labels
    }
    mismatches: list[Raw] = []
    for position_id, pair in sorted(grouped.items()):
        baseline_list = pair.get(REFERENCE_LABEL)
        if not baseline_list:
            raise ValueError('reference_condition_required:' + position_id)
        baseline = baseline_list[0]['worker']['result']
        for label in labels:
            if label == REFERENCE_LABEL:
                continue
            tested_list = pair.get(label)
            if not tested_list:
                raise ValueError('tested_condition_required:' + position_id + ':' + label)
            tested = tested_list[0]['worker']['result']
            if (
                tested['move'],
                tested['value'],
                tested['completed_depth'],
                tested['stop_reason'],
            ) != (
                baseline['move'],
                baseline['value'],
                baseline['completed_depth'],
                baseline['stop_reason'],
            ):
                mismatches.append(
                    {
                        'position_id': position_id,
                        'condition': label,
                        'reference': {
                            'move': baseline['move'],
                            'value': baseline['value'],
                            'completed_depth': baseline['completed_depth'],
                            'stop_reason': baseline['stop_reason'],
                        },
                        'tested': {
                            'move': tested['move'],
                            'value': tested['value'],
                            'completed_depth': tested['completed_depth'],
                            'stop_reason': tested['stop_reason'],
                        },
                    }
                )
    illegal = sum(int(agg['hash_move']['illegal']) for agg in aggregates.values())
    return {
        'status': 'complete',
        'stage': stage,
        'runs': len(rows),
        'labels': labels,
        'conditions': aggregates,
        'mismatch_count': len(mismatches),
        'mismatches': mismatches,
        'hash_move_illegal_count': illegal,
    }


def _write_stage_summary(output: Path, stage: str, summary: Raw) -> Raw:
    """共通サマリーを保存し、段階別の分析結果を付ける。"""
    conditions, _ = _stage_candidates(stage, output.parent)
    if stage in (
        'profile',
        'correctness',
        'screening',
        'final_fixed',
        'holdout_fixed',
        'stage_e_fixed',
    ):
        pairs = summary.pop('_pair_rows', [])
        tt_1._write_json(output / 'pairs.json', pairs)
    if stage == 'profile':
        summary['profile'] = _analyze_profile(summary)
        tt_1._write_json(output / 'summary.json', summary)
        return {}
    if stage == 'screening':
        selection = _select_from_fixed(summary, conditions, stage=stage)
        tt_1._write_json(output / 'summary.json', summary)
        tt_1._write_json(output / 'selection.json', selection)
        return selection
    if stage in ('endgame', 'stage_e_endgame'):
        summary['endgame'] = _analyze_endgame(output, stage)
    elif stage in ('time65', 'time90', 'holdout_time65', 'stage_e_time65', 'stage_e_time90'):
        summary['timed'] = _analyze_timed(output, stage)
    elif stage == 'critical':
        summary['critical'] = _analyze_critical(output, tt_2.CRITICAL_IDS)
    elif stage == 'stage_e_critical':
        summary['critical'] = _analyze_critical(output, STAGE_E_CRITICAL_IDS)
    elif stage in ('stage_e_edge_fixed', 'stage_e_hmo_unavailable'):
        summary['edge'] = _analyze_edge(output, stage)
    tt_1._write_json(output / 'summary.json', summary)
    return {}


def analyze(output: Path, stage: str) -> Raw:
    """保存済み原証拠から段階のsummary.jsonとselection.jsonを再生成する。"""
    conditions, _ = _stage_candidates(stage, output.parent)
    summary: Raw
    if stage in (
        'profile',
        'correctness',
        'screening',
        'final_fixed',
        'holdout_fixed',
        'stage_e_fixed',
    ):
        summary = _analyze_fixed(output, stage, conditions)
        summary['experiment'] = EXPERIMENT
    else:
        summary = {
            'format_version': 1,
            'experiment': EXPERIMENT,
            'stage': stage,
            'conditions': [str(candidate['label']) for candidate in conditions],
        }
    _write_stage_summary(output, stage, summary)
    return tt_1._read_json(output / 'summary.json')


def _registration(stage: str, candidates: list[Raw], repeats: int = 1) -> Raw:
    """段階の事前登録内容を返す。"""
    return {
        'format_version': 1,
        'experiment': EXPERIMENT,
        'stage': stage,
        'mode': MODE,
        'population': tt_2.POPULATION.relative_to(ROOT).as_posix(),
        'population_sha256': tt_1._file_sha(tt_2.POPULATION),
        'config': CONFIG.relative_to(ROOT).as_posix(),
        'config_sha256': tt_1._file_sha(CONFIG),
        'main_position_ids': list(tt_2.MAIN_IDS),
        'holdout_position_ids': list(tt_2.HOLDOUT_IDS),
        'critical_position_ids': list(tt_2.CRITICAL_IDS),
        'stage_e_position_ids': list(STAGE_E_IDS),
        'stage_e_endgame_ids': list(STAGE_E_ENDGAME_IDS),
        'stage_e_critical_ids': list(STAGE_E_CRITICAL_IDS),
        'edge_fixed_ids': list(EDGE_FIXED_IDS),
        'hmo_unavailable_ids': list(HMO_UNAVAILABLE_IDS),
        'candidates': candidates,
        'budgets': {
            'fixed6.5': asdict(_policy_for('fixed6.5')),
            'fixed2': asdict(_policy_for('fixed2')),
            'endgame': asdict(_policy_for('endgame')),
            'time6.5': asdict(_policy_for('time6.5')),
            'time9.0': asdict(_policy_for('time9.0')),
        },
        'selection_rule': (
            'screening s2-s4: mismatch_count==0, all completed D1-D6, hash_move_illegal==0; '
            'then minimal total fixed-depth elapsed_ns, total_nodes, peak memory, label. '
            'target: total fixed-depth search time <= 95% of s0.'
        ),
        'adoption_criteria': (
            'fixed-depth correctness and oracle mismatch 0, illegal hash moves 0; '
            'final_fixed and holdout_fixed total elapsed <= 95% of s0; '
            'zero time response/target/external violations; mean completed depth >= s0 '
            'in time65, time90, holdout_time65; Stage E correctness/safety violations 0.'
        ),
        'workers': 1,
        'require_ac': True,
        'cpu_ratio_limit': tt_2.CPU_RATIO_LIMIT,
        'endgame_limits': tt_1.ENDGAME_LIMITS,
        'repeats': repeats,
        'source_manifest': _source_manifest(),
    }


def run(output: Path, stage: str, repeats: int = 1) -> int:
    """登録を固定し、指定段階を1ワーカーで実行して集計する。"""
    output.mkdir(parents=True, exist_ok=True)
    effective_repeats = repeats if stage in REPEAT_STAGES else 1
    conditions, _ = _stage_candidates(stage, output.parent)
    registration = _registration(stage, conditions, effective_repeats)
    with _lease(output / 'run.lock'):
        reg_path = output / 'registration.json'
        if reg_path.is_file():
            if tt_1._read_json(reg_path) != registration:
                raise ValueError('registration_changed')
        else:
            tt_1._write_json(reg_path, registration)
            tt_1._write_json(
                output / 'launch.json',
                {
                    'started_at': tt_1._now(),
                    'argv': sys.argv,
                    'python': sys.version,
                    'executable': sys.executable,
                    'platform': platform.platform(),
                    'computer': platform.node(),
                },
            )
        with environment.Environment(output, POWER, stage='tt-3').hold():
            if stage == 'profile':
                _run_positions(output, 'profile', conditions, _main_positions(), 'fixed6.5')
            elif stage == 'correctness':
                _run_positions(
                    output, 'correctness', conditions, _correctness_positions(), 'fixed6.5'
                )
            elif stage == 'screening':
                _run_positions(
                    output,
                    'screening',
                    conditions,
                    _main_positions(),
                    'fixed6.5',
                    effective_repeats,
                )
            elif stage == 'final_fixed':
                _run_positions(
                    output,
                    'final_fixed',
                    conditions,
                    _main_positions(),
                    'fixed6.5',
                    effective_repeats,
                )
            elif stage == 'holdout_fixed':
                _run_positions(
                    output,
                    'holdout_fixed',
                    conditions,
                    _holdout_positions(),
                    'fixed6.5',
                    effective_repeats,
                )
            elif stage == 'endgame':
                _run_endgame_fixtures(output, 'endgame', conditions, tt_1._endgame_fixtures())
            elif stage == 'time65':
                _run_positions(
                    output, 'time65', conditions, _main_positions(), 'time6.5', effective_repeats
                )
            elif stage == 'time90':
                if _run_time9_safe(
                    output,
                    conditions,
                    position_id='SQ-081',
                    preflight_stage='time90-preflight',
                ):
                    _run_positions(
                        output,
                        'time90',
                        conditions,
                        _main_positions(),
                        'time9.0',
                        effective_repeats,
                    )
                else:
                    tt_1._write_json(
                        output / 'time90-preflight' / 'skipped.json',
                        {'reason': 'time90_safety_preflight_failed', 'at': tt_1._now()},
                    )
            elif stage == 'holdout_time65':
                _run_positions(
                    output,
                    'holdout_time65',
                    conditions,
                    _holdout_positions(),
                    'time6.5',
                    effective_repeats,
                )
            elif stage == 'critical':
                _run_critical_ids(output, conditions, tt_2.CRITICAL_IDS, stage_prefix='critical')
            elif stage == 'stage_e_fixed':
                _run_positions(
                    output,
                    'stage_e_fixed',
                    conditions,
                    _positions(STAGE_E_IDS),
                    'fixed6.5',
                    effective_repeats,
                )
            elif stage == 'stage_e_time65':
                _run_positions(
                    output,
                    'stage_e_time65',
                    conditions,
                    _positions(STAGE_E_IDS),
                    'time6.5',
                    effective_repeats,
                )
            elif stage == 'stage_e_time90':
                if _run_time9_safe(
                    output,
                    conditions,
                    position_id=STAGE_E_IDS[0],
                    preflight_stage='stage_e_time90-preflight',
                ):
                    _run_positions(
                        output,
                        'stage_e_time90',
                        conditions,
                        _positions(STAGE_E_IDS),
                        'time9.0',
                        effective_repeats,
                    )
                else:
                    tt_1._write_json(
                        output / 'stage_e_time90-preflight' / 'skipped.json',
                        {
                            'reason': 'stage_e_time90_safety_preflight_failed',
                            'at': tt_1._now(),
                        },
                    )
            elif stage == 'stage_e_endgame':
                _run_endgame_fixtures(
                    output, 'stage_e_endgame', conditions, _stage_e_endgame_fixtures()
                )
            elif stage == 'stage_e_critical':
                _run_critical_ids(
                    output,
                    conditions,
                    STAGE_E_CRITICAL_IDS,
                    stage_prefix='stage-e-critical',
                )
            elif stage == 'stage_e_edge_fixed':
                _run_positions(
                    output,
                    'stage_e_edge_fixed',
                    conditions,
                    _positions(EDGE_FIXED_IDS),
                    'fixed6.5',
                    effective_repeats,
                )
            elif stage == 'stage_e_hmo_unavailable':
                _run_positions(
                    output,
                    'stage_e_hmo_unavailable',
                    conditions,
                    _positions(HMO_UNAVAILABLE_IDS),
                    'fixed2',
                    effective_repeats,
                )
            else:
                raise ValueError('unknown_stage:' + stage)
        analyze(output, stage)
    return 0


def main() -> int:
    """CLI入口。worker・run・analyzeを分ける。"""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest='command', required=True)
    worker = subparsers.add_parser('worker')
    worker.add_argument('--request', type=Path, required=True)
    run_parser = subparsers.add_parser('run')
    run_parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    run_parser.add_argument('--repeats', type=int, default=1)
    run_parser.add_argument('--stage', required=True, choices=STAGES)
    analyze_parser = subparsers.add_parser('analyze')
    analyze_parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    analyze_parser.add_argument('--stage', required=True, choices=STAGES)
    args = parser.parse_args()
    if args.command == 'worker':
        return _worker(args.request)
    if args.command == 'analyze':
        analyze(args.output, args.stage)
        return 0
    if args.repeats < 1 or args.repeats > 10:
        raise ValueError('invalid_repeats')
    return run(args.output, args.stage, args.repeats)


if __name__ == '__main__':
    raise SystemExit(main())
