"""TT-2Bの軽量置換表候補を、独立プロセスと原証拠保存で検証する。

TT-2の実行基盤（独立worker・環境監視・receipt保存・集計）を再利用し、
軽量エントリ・整数キー・並列配列・圧縮メタデータを比較する。
"""

from __future__ import annotations

import argparse
import platform
import random
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from reversi_player import ai_engine, bitboard
from tools import experiment_environment as environment
from tools import tt_1, tt_2
from tools.development_pairs import _lease
from tools.experiment_environment import PowerPolicy

Raw = dict[str, Any]

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / 'evaluation_results/tt-2b/20261218-01'
EXPERIMENT = 'tt-2b-20261218-01'
CONFIG = ROOT / 'configs/tt_2b/20261218-01.json'
MODE = tt_1.MODE
POWER = PowerPolicy(battery_stop_percent=20, require_ac=True)
CAPACITY = 262_144
PROBE_DEPTH = 2
STORE_DEPTH = 2
TT2B_MODES = ('dict', 'light', 'intkey', 'mixed', 'parallel', 'compact')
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
)
FINAL_CONDITIONS = ('tt_off', 'tt2_best', 'tt2b_best')
_ZOBRIST_RNG = random.Random(20261218)
_ZOBRIST_BLACK = tuple(_ZOBRIST_RNG.getrandbits(64) for _ in range(64))
_ZOBRIST_WHITE = tuple(_ZOBRIST_RNG.getrandbits(64) for _ in range(64))
_ZOBRIST_SIDE = _ZOBRIST_RNG.getrandbits(64)


def _candidate(
    label: str,
    *,
    key_mode: str,
    capacity: int = CAPACITY,
    probe: int = PROBE_DEPTH,
    store: int = STORE_DEPTH,
    profile: bool = False,
) -> Raw:
    """TT-2Bの固定条件に従う候補を返す。"""
    return tt_2._candidate(
        label,
        capacity=capacity,
        key_mode=key_mode,
        replacement='always',
        ways=1,
        min_probe_depth=probe,
        min_store_depth=store,
        profile=profile,
    )


def _tt2_best(*, profile: bool = False, probe: int = PROBE_DEPTH, store: int = STORE_DEPTH) -> Raw:
    """TT-2の最有力構成（packed・always・1way・probe2/store2）を返す。"""
    return _candidate(
        'tt2_best',
        key_mode='packed',
        probe=probe,
        store=store,
        profile=profile,
    )


def _main_positions() -> list[Raw]:
    """開発用主集合24局面をTT-2と同じ契約で返す。"""
    return tt_2._main_positions()


def _holdout_positions() -> list[Raw]:
    """開発用検証24局面をTT-2と同じ契約で返す。"""
    return tt_2._holdout_positions()


def _correctness_positions() -> list[Raw]:
    """Stage B用にPASSを含む開発局面を返す。"""
    fixture = tt_1._endgame_fixtures()[0]
    positions = [
        {
            'id': str(fixture['id']),
            'board': list(cast(list[str], fixture['board'])),
            'to_move': str(fixture['to_move']),
        }
    ]
    for record in _main_positions()[:4]:
        positions.append(
            {
                'id': str(record['id']),
                'board': list(cast(list[str], record['board'])),
                'to_move': str(record['to_move']),
            }
        )
    return positions


def _source_manifest() -> dict[str, str]:
    """実行コード・設定・局面集合の実bytesハッシュを返す。"""
    manifest = tt_2._source_manifest()
    manifest['tools/tt_2b.py'] = tt_1._file_sha(ROOT / 'tools/tt_2b.py')
    manifest['configs/tt_2b/20261218-01.json'] = tt_1._file_sha(CONFIG)
    return manifest


def _read_selection(path: Path) -> Raw:
    """直前段階の選択結果を読み込む。"""
    if not path.is_file():
        raise ValueError('previous_selection_required:' + str(path))
    return tt_1._read_json(path)


def _stage_candidates(stage: str, base: Path) -> tuple[list[Raw], list[Raw]]:
    """段階の比較候補と参照条件を、前段階の選択から決定的に生成する。"""
    off = [tt_2._tt_off()]
    if stage == 'profile':
        conditions = [
            tt_2._tt_off(),
            _candidate('pf_tt2_best', key_mode='packed', probe=0, store=0, profile=True),
        ]
        for mode in TT2B_MODES:
            conditions.append(
                _candidate(f'pf_{mode}', key_mode=mode, probe=0, store=0, profile=True)
            )
        return conditions, off
    if stage in ('correctness', 'screening'):
        conditions = [tt_2._tt_off(), _tt2_best()]
        for mode in TT2B_MODES:
            conditions.append(_candidate(f'{mode}_p2s2', key_mode=mode))
        return conditions, off
    if stage in (
        'final_fixed',
        'holdout_fixed',
        'endgame',
        'time65',
        'time90',
        'holdout_time65',
        'critical',
    ):
        selected = _read_selection(base / 'screening' / 'selection.json')
        best = dict(cast(Raw, selected['selected']))
        best['label'] = 'tt2b_best'
        return [tt_2._tt_off(), _tt2_best(), best], off
    raise ValueError('unknown_stage:' + stage)


def _zobrist_recompute(black: int, white: int, turn: str) -> int:
    """黒白Bitboardと手番からZobristハッシュを毎回計算する。"""
    value = _ZOBRIST_SIDE if turn == 'W' else 0
    bits = black
    while bits:
        low = bits & -bits
        value ^= _ZOBRIST_BLACK[low.bit_length() - 1]
        bits ^= low
    bits = white
    while bits:
        low = bits & -bits
        value ^= _ZOBRIST_WHITE[low.bit_length() - 1]
        bits ^= low
    return value


def _zobrist_incremental(
    old_black: int,
    old_white: int,
    old_turn: str,
    new_black: int,
    new_white: int,
    new_turn: str,
    old_hash: int,
) -> int:
    """差分のない石と手番だけをXORし、更新後のZobristハッシュを返す。"""
    value = old_hash
    changed = old_black ^ new_black
    while changed:
        low = changed & -changed
        value ^= _ZOBRIST_BLACK[low.bit_length() - 1]
        changed ^= low
    changed = old_white ^ new_white
    while changed:
        low = changed & -changed
        value ^= _ZOBRIST_WHITE[low.bit_length() - 1]
        changed ^= low
    if old_turn != new_turn:
        value ^= _ZOBRIST_SIDE
    return value


def _slot_concentration(slots: list[int], capacity: int) -> Raw:
    """添字分布の集中度を返す。同じ局面集合に対する比較用の参考指標。"""
    counts: dict[int, int] = {}
    for slot in slots:
        counts[slot] = counts.get(slot, 0) + 1
    if not slots:
        return {'samples': 0}
    top = max(counts.values())
    return {
        'samples': len(slots),
        'distinct_slots': len(counts),
        'max_bucket': top,
        'max_bucket_share': top / len(slots),
        'top16_share': sum(sorted(counts.values(), reverse=True)[:16]) / len(slots),
        'capacity': capacity,
    }


def _profile_benchmark() -> Raw:
    """キー生成・添字・Zobristの費用と添字分布を通常探索と分離して測る。"""
    positions = _main_positions()
    board_positions = [
        bitboard.BitPosition.from_rows(tuple(cast(list[str], row['board']))) for row in positions
    ]
    turn_positions = [str(row['to_move']) for row in positions]
    sample_keys: list[tuple[int, int, int, tuple[int, int, str]]] = []
    move_samples: list[tuple[int, int, str, int, int, str, int]] = []
    for pos, turn in zip(board_positions, turn_positions):
        old_hash = _zobrist_recompute(pos.black, pos.white, turn)
        for move in pos.legal_moves(turn):
            child = pos.play(turn, move)
            child_turn = 'W' if turn == 'B' else 'B'
            sample_keys.append(
                (
                    child.black,
                    child.white,
                    1 if child_turn == 'W' else 0,
                    (child.black, child.white, child_turn),
                )
            )
            move_samples.append(
                (pos.black, pos.white, turn, child.black, child.white, child_turn, old_hash)
            )

    samples = len(sample_keys)
    key_list = [black | (white << 64) | (turn << 128) for black, white, turn, _ in sample_keys]
    tuple_list = [item[3] for item in sample_keys]

    per_op = max(samples, 1)
    loops = 20
    ops = per_op * loops

    def _loop_int_key() -> int:
        total = 0
        for _ in range(loops):
            for black, white, turn, _ in sample_keys:
                total ^= black | (white << 64) | (turn << 128)
        return total

    def _loop_tuple() -> int:
        total = 0
        for _ in range(loops):
            for item in tuple_list:
                total ^= hash(item)
        return total

    def _loop_int_hash() -> int:
        total = 0
        for _ in range(loops):
            for key in key_list:
                total ^= hash(key)
        return total

    def _loop_mix() -> int:
        total = 0
        for _ in range(loops):
            for key in key_list:
                total ^= ai_engine._mix_tt_key(key)
        return total

    def _loop_zobrist() -> int:
        total = 0
        for _ in range(loops):
            for black, white, turn, _ in sample_keys:
                total ^= _zobrist_recompute(black, white, 'W' if turn else 'B')
        return total

    def _loop_zobrist_incremental() -> int:
        total = 0
        for _ in range(loops):
            for old_b, old_w, old_t, new_b, new_w, new_t, old_hash in move_samples:
                total ^= _zobrist_incremental(old_b, old_w, old_t, new_b, new_w, new_t, old_hash)
        return total

    timings: Raw = {}
    for name, action in (
        ('int_key_create_hash_ns', _loop_int_key),
        ('packed_tuple_hash_ns', _loop_tuple),
        ('int_key_hash_ns', _loop_int_hash),
        ('mixed_hash_ns', _loop_mix),
        ('zobrist_recompute_ns', _loop_zobrist),
        ('zobrist_incremental_step_ns', _loop_zobrist_incremental),
    ):
        started = time.perf_counter_ns()
        checksum = action()
        elapsed = time.perf_counter_ns() - started
        timings[name] = elapsed / ops
        timings[name + '_checksum'] = checksum

    # 添字分布: 単一整数キーのhashと混合関数、タプルhashを比較する。
    index_stats: Raw = {}
    for label, key_mode in (
        ('tt2_best_packed', 'packed'),
        ('intkey', 'intkey'),
        ('mixed', 'mixed'),
        ('parallel', 'parallel'),
        ('compact', 'compact'),
    ):
        table = ai_engine._TranspositionTable(
            CAPACITY, None, key_mode=key_mode, replacement='always', ways=1
        )
        if key_mode == 'packed':
            slots = [table.index(item[3]) for item in sample_keys]
        else:
            slots = [table.index(key) for key in key_list]
        index_stats[label] = _slot_concentration(slots, CAPACITY)
        del table

    # Zobristの再計算と着手・passの差分更新が一致するかを確認する。
    zobrist_checks = 0
    zobrist_mismatches = 0
    for pos, turn in zip(board_positions, turn_positions):
        old_hash = _zobrist_recompute(pos.black, pos.white, turn)
        other = 'W' if turn == 'B' else 'B'
        pass_hash = _zobrist_incremental(
            pos.black, pos.white, turn, pos.black, pos.white, other, old_hash
        )
        zobrist_checks += 1
        if pass_hash != _zobrist_recompute(pos.black, pos.white, other):
            zobrist_mismatches += 1
        for move in pos.legal_moves(turn):
            child = pos.play(turn, move)
            updated = _zobrist_incremental(
                pos.black,
                pos.white,
                turn,
                child.black,
                child.white,
                other,
                old_hash,
            )
            zobrist_checks += 1
            if updated != _zobrist_recompute(child.black, child.white, other):
                zobrist_mismatches += 1

    return {
        'experiment': EXPERIMENT,
        'samples': samples,
        'loops': loops,
        'timings': timings,
        'index_distribution': index_stats,
        'zobrist': {
            'checks': zobrist_checks,
            'mismatches': zobrist_mismatches,
            'recompute_ns': timings['zobrist_recompute_ns'],
            'incremental_step_ns': timings['zobrist_incremental_step_ns'],
        },
        'omitted_from_search': {
            'zobrist': (
                '毎回再計算は添字計算より高く、差分更新は探索再帰へハッシュ状態を渡す'
                '変更が必要なため、TT-2Bの本探索比較から除外する。'
            )
        },
    }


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
        'candidates': candidates,
        'budgets': {
            'fixed6.5': asdict(tt_2._policy_for('fixed6.5')),
            'endgame': asdict(tt_2._policy_for('endgame')),
            'time6.5': asdict(tt_2._policy_for('time6.5')),
            'time9.0': asdict(tt_2._policy_for('time9.0')),
        },
        'selection_rule': (
            'screening: mismatch_count==0 and all completed D1-D6; then minimal total '
            'fixed-depth search elapsed_ns, total_nodes, peak memory, label. '
            'target: fixed-depth total search time <= 95% of tt_off.'
        ),
        'final_targets': {
            'fixed_depth_accuracy': 'D1-D6 move, value, completed_depth match tt_off',
            'time65': 'internal 6.5s, response target 7s, external limit 10s',
            'time90': 'internal 9s, response target 9.5s, external limit 10s',
            'endgame': 'independent oracle match',
        },
        'workers': 1,
        'require_ac': True,
        'repeats': repeats,
        'source_manifest': _source_manifest(),
    }


def _write_stage_summary(output: Path, stage: str, summary: Raw) -> Raw:
    """共通のサマリーを保存し、段階別の選択結果を返す。"""
    conditions, _ = _stage_candidates(stage, output.parent)
    if stage in ('profile', 'correctness', 'screening', 'final_fixed', 'holdout_fixed'):
        pairs = summary.pop('_pair_rows', [])
        tt_2._write_json(output / 'pairs.json', pairs)
    if stage == 'profile':
        summary['profile'] = tt_2._analyze_profile(summary)
        tt_2._write_json(output / 'summary.json', summary)
        return {}
    if stage == 'screening':
        selection = tt_2._select_from_fixed(summary, conditions, stage=stage)
        tt_2._write_json(output / 'summary.json', summary)
        tt_2._write_json(output / 'selection.json', selection)
        return selection
    if stage == 'endgame':
        summary['endgame'] = tt_2._analyze_endgame(output)
    elif stage in ('time65', 'time90', 'holdout_time65'):
        summary['timed'] = tt_2._analyze_timed(output, stage)
    elif stage == 'critical':
        summary['critical'] = tt_2._analyze_critical(output)
    tt_2._write_json(output / 'summary.json', summary)
    return {}


def analyze(output: Path, stage: str) -> Raw:
    """保存済み原証拠から段階のsummary.jsonとselection.jsonを再生成する。"""
    conditions, _ = _stage_candidates(stage, output.parent)
    if stage in ('endgame', 'time65', 'time90', 'holdout_time65', 'critical'):
        summary: Raw = {
            'format_version': 1,
            'experiment': EXPERIMENT,
            'stage': stage,
            'conditions': [candidate['label'] for candidate in conditions],
        }
        _write_stage_summary(output, stage, summary)
        return tt_1._read_json(output / 'summary.json')
    summary = tt_2._analyze_fixed(output, stage, conditions)
    summary['experiment'] = EXPERIMENT
    _write_stage_summary(output, stage, summary)
    return tt_1._read_json(output / 'summary.json')


def run(output: Path, stage: str, repeats: int = 1) -> int:
    """登録を固定し、指定段階を1ワーカーで実行して集計する。"""
    output.mkdir(parents=True, exist_ok=True)
    conditions, _ = _stage_candidates(stage, output.parent)
    registration = _registration(stage, conditions, repeats)
    with _lease(output / 'run.lock'):
        reg_path = output / 'registration.json'
        if reg_path.is_file():
            if tt_1._read_json(reg_path) != registration:
                raise ValueError('registration_changed')
        else:
            tt_2._write_json(reg_path, registration)
            tt_2._write_json(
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
        with environment.Environment(output, POWER, stage='tt-2b').hold():
            if stage == 'profile':
                tt_2._run_positions(output, 'profile', conditions, _main_positions(), 'fixed6.5')
                tt_2._write_json(output / 'key_benchmark.json', _profile_benchmark())
            elif stage == 'correctness':
                tt_2._run_positions(
                    output, 'correctness', conditions, _correctness_positions(), 'fixed6.5'
                )
            elif stage == 'screening':
                tt_2._run_positions(
                    output, 'screening', conditions, _main_positions(), 'fixed6.5', repeats
                )
            elif stage == 'final_fixed':
                tt_2._run_positions(
                    output, 'final_fixed', conditions, _main_positions(), 'fixed6.5', repeats
                )
            elif stage == 'holdout_fixed':
                tt_2._run_positions(
                    output, 'holdout_fixed', conditions, _holdout_positions(), 'fixed6.5', repeats
                )
            elif stage == 'endgame':
                tt_2._run_endgame(output, conditions)
            elif stage == 'time65':
                tt_2._run_positions(
                    output, 'time65', conditions, _main_positions(), 'time6.5', repeats
                )
            elif stage == 'time90':
                if tt_2._run_time9_safe(output, conditions):
                    tt_2._run_positions(
                        output, 'time90', conditions, _main_positions(), 'time9.0', repeats
                    )
                else:
                    tt_2._write_json(
                        output / 'time90-preflight' / 'skipped.json',
                        {'reason': 'time90_safety_preflight_failed', 'at': tt_1._now()},
                    )
            elif stage == 'holdout_time65':
                tt_2._run_positions(
                    output, 'holdout_time65', conditions, _holdout_positions(), 'time6.5', repeats
                )
            elif stage == 'critical':
                tt_2._run_critical(output, conditions)
            else:
                raise ValueError('unknown_stage:' + stage)
        analyze(output, stage)
    return 0


def main() -> int:
    """CLI入口。workerはTT-2の実装を再利用する。"""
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
        return tt_2._worker(args.request)
    if args.command == 'analyze':
        analyze(args.output, args.stage)
        return 0
    if args.repeats < 1 or args.repeats > 10:
        raise ValueError('invalid_repeats')
    return run(args.output, args.stage, args.repeats)


if __name__ == '__main__':
    raise SystemExit(main())
