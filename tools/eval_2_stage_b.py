"""Eval-2 Stage B: 大規模探索実験（D4/D6・6.5s/9s・GA回帰・終盤oracle）の自律ランナー。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, process_time
from typing import Any

from harness import referee
from reversi_player import ai_engine, manual_evaluation, timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.eval_1_model import Model as Eval1Model
from reversi_player.eval_1b_sparse import SparseModel as Eval1BModel
from reversi_player.eval_2_model import load_model
from tools.eval_2_data import CandidatePosition, read_candidates
from tools.experiment_environment import PowerPolicy, _memory, read_power, stop_reason
from tools.phase7_longrun_os import identity, lease, replace_json
from tools.search_quality import exact_endgame

_STAGE_ID = 'eval-2-stage-b-search-20261224-01'
_DB_PATH = Path('../eval-1b/research_data/eval-1b/dataset.sqlite3')
_DB_SHA256 = '1d56ea5a8641318962d91e5a281abc834a55a8ed1fac12926c43fa7b3b57fb6a'
_PROTECTED_PATH = Path('research_data/eval-2-stage-a2/protected-games.json')
_GA_PATH = Path(
    '../game-analysis-1/evaluation_results/game-analysis-1/20261219-01/regression_benchmark.json'
)
_GA_SHA256 = '4a48a874c0a15c495492d5573129f60d9ba4fd1cb138b289a2f69f1e939446c1'
_L3_PATH = Path('../eval-1/research_data/eval-1/eval1-l3-weights.json')
_L4_PATH = Path('../eval-1b/research_data/eval-1b/fit-100000.json')
_EVAL2_LINES_PATH = Path(
    'research_data/eval-2-stage-a2/checkpoints/stage-101066-lines_lin_reg_r20.model.json'
)
_EVAL2_RICH_PATH = Path(
    'research_data/eval-2-stage-a2/checkpoints/stage-101066-rich_lin_reg_r20.model.json'
)

_S5_EVAL_OPTIONS = ('share_leaf_mask', 'skip_leaf_coordinates', 'known_coordinate')
_S5_W0_OPTIONS = (*_S5_EVAL_OPTIONS, 'unroll_w0_sum')

_DEFAULT_MIN_DISK = 8 * 1024**3
_DEFAULT_MIN_MEM = 2 * 1024**3


@dataclass(frozen=True)
class SearchCandidate:
    """Stage Bで比較する評価器と探索オプションの構成。"""

    candidate_id: str
    speed_options: tuple[str, ...]
    bitboard_evaluator: Callable[[BitPosition, str], float]
    masked_bitboard_evaluator: Callable[[BitPosition, str, int], float] | None
    model_size_bytes: int
    model_sha256: str


def _digest(path: Path) -> str:
    """ファイル実bytesのSHA-256を返す。"""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _load_candidates() -> tuple[SearchCandidate, ...]:
    """比較対象の6モデルを読み込む。"""
    l3_raw = _L3_PATH.read_bytes()
    l3_weights = tuple(tuple(row) for row in json.loads(l3_raw))
    l3_model = Eval1Model(l3_weights)

    l4_raw = _L4_PATH.read_bytes()
    l4_weights = tuple(tuple(row) for row in json.loads(l4_raw)['models']['l4'])
    l4_model = Eval1BModel(l4_weights)

    m_lines = load_model(_EVAL2_LINES_PATH)
    m_rich = load_model(_EVAL2_RICH_PATH)

    w0_sha = _digest(Path('reversi_player/manual_evaluation.py'))
    w0_bytes = Path('reversi_player/manual_evaluation.py').stat().st_size

    return (
        SearchCandidate(
            'w0',
            (),
            manual_evaluation._mobility_value,
            None,
            w0_bytes,
            w0_sha,
        ),
        SearchCandidate(
            'w0_s5',
            _S5_W0_OPTIONS,
            manual_evaluation._mobility_value,
            None,
            w0_bytes,
            w0_sha,
        ),
        SearchCandidate(
            'eval1_l3',
            _S5_EVAL_OPTIONS,
            l3_model,
            l3_model.unrolled,
            _L3_PATH.stat().st_size,
            _digest(_L3_PATH),
        ),
        SearchCandidate(
            'eval1b_l4',
            _S5_EVAL_OPTIONS,
            l4_model,
            l4_model.unrolled,
            _L4_PATH.stat().st_size,
            _digest(_L4_PATH),
        ),
        SearchCandidate(
            'eval2_lines',
            _S5_EVAL_OPTIONS,
            m_lines,
            m_lines.unrolled,
            _EVAL2_LINES_PATH.stat().st_size,
            _digest(_EVAL2_LINES_PATH),
        ),
        SearchCandidate(
            'eval2_rich',
            _S5_EVAL_OPTIONS,
            m_rich,
            m_rich.unrolled,
            _EVAL2_RICH_PATH.stat().st_size,
            _digest(_EVAL2_RICH_PATH),
        ),
    )


def _check_resources(root: Path) -> dict[str, Any]:
    """AC電源・空きメモリ・空きディスクを検証し、危険時はRuntimeErrorを送出する。"""
    power = read_power()
    mem = _memory()
    disk_free = shutil.disk_usage(root).free
    reason = stop_reason(power, PowerPolicy(battery_stop_percent=20, require_ac=True))
    if mem is None or int(mem['available_bytes']) < _DEFAULT_MIN_MEM:
        raise RuntimeError('resource_stop: low_memory')
    if reason is not None or disk_free < _DEFAULT_MIN_DISK:
        raise RuntimeError(f'resource_stop: {reason or "low_disk"}')
    return {
        'power': power,
        'available_memory_bytes': mem['available_bytes'],
        'disk_free_bytes': disk_free,
    }


def _emit(root: Path, **state: object) -> None:
    """監視状態と履歴を原子的に保存する。"""
    row: dict[str, object] = {
        'experiment': _STAGE_ID,
        'pid': os.getpid(),
        'worker_cpu_seconds': process_time(),
        'utc': datetime.now(timezone.utc).isoformat(),
        **state,
    }
    replace_json(root / 'state.json', row)
    with (root / 'events.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + '\n')


def _stage_bucket(stones: int) -> str:
    """石数から局面段階を返す。"""
    if stones <= 24:
        return 'early'
    if stones <= 44:
        return 'mid'
    return 'late'


def _legal_rows(rows: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
    return tuple(referee.legal_moves(rows, color))


def _apply_rows(rows: ai_engine.BoardRows, color: str, move: ai_engine.Move) -> ai_engine.BoardRows:
    return tuple(referee.apply_move(rows, color, move))


def _run_search_suite(
    candidate: SearchCandidate,
    positions: Sequence[CandidatePosition],
    *,
    policy: timed_search.ResponsePolicy,
    limit_ns: int | None = None,
) -> dict[str, Any]:
    """指定局面群で探索を実行し、段階別のregret・top1・NPS・完了深度を集計する。"""
    total_nodes = 0
    total_leaves = 0
    total_elapsed_ns = 0
    depths: list[int] = []
    regrets: list[float] = []
    top1_hits = 0
    timeouts = 0
    by_stage: dict[str, dict[str, list[float]]] = {
        'early': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
        'mid': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
        'late': {'regret': [], 'top1': [], 'depth': [], 'nodes': []},
    }
    max_elapsed_ns = 0

    for item in positions:
        board = item.example.board
        rows = board.to_rows()
        moves = _legal_rows(rows, 'B')
        scores = {move: value for move, value in item.candidates}
        best_score = max(scores.values())
        stones = (board.black | board.white).bit_count()
        bucket = _stage_bucket(stones)

        started = perf_counter()
        cmd_ns = int(started * 1_000_000_000)
        result = timed_search.search_iterative(
            rows,
            'B',
            moves,
            _legal_rows,
            _apply_rows,
            command_received_ns=cmd_ns,
            policy=policy,
            limit_ns=limit_ns,
            clock=lambda: int(perf_counter() * 1_000_000_000),
            tt_capacity=0,
            move_ordering='adap-d3-ekh-m1',
            board_backend='bitboard',
            bitboard_evaluator=candidate.bitboard_evaluator,
            speed_options=candidate.speed_options,
            masked_bitboard_evaluator=candidate.masked_bitboard_evaluator,
        )
        elapsed_ns = int((perf_counter() - started) * 1_000_000_000)
        if elapsed_ns > policy.target_ns:
            timeouts += 1
        if elapsed_ns > max_elapsed_ns:
            max_elapsed_ns = elapsed_ns

        selected = result.move
        if selected is None or selected not in scores:
            raise ValueError(f'illegal_or_empty_move: {selected}')
        selected_score = scores[selected]
        reg = float(best_score - selected_score)
        hit = 1.0 if selected_score == best_score else 0.0

        total_nodes += result.nodes
        total_leaves += result.leaves
        total_elapsed_ns += elapsed_ns
        depths.append(result.completed_depth)
        regrets.append(reg)
        top1_hits += int(hit)

        by_stage[bucket]['regret'].append(reg)
        by_stage[bucket]['top1'].append(hit)
        by_stage[bucket]['depth'].append(float(result.completed_depth))
        by_stage[bucket]['nodes'].append(float(result.nodes))

    elapsed_s = total_elapsed_ns / 1_000_000_000
    stage_summary = {
        k: {
            'positions': len(v['regret']),
            'regret': sum(v['regret']) / len(v['regret']) if v['regret'] else 0.0,
            'top1': sum(v['top1']) / len(v['top1']) if v['top1'] else 0.0,
            'mean_depth': sum(v['depth']) / len(v['depth']) if v['depth'] else 0.0,
            'mean_nodes': sum(v['nodes']) / len(v['nodes']) if v['nodes'] else 0.0,
        }
        for k, v in by_stage.items()
    }
    return {
        'positions': len(positions),
        'total_elapsed_seconds': elapsed_s,
        'mean_elapsed_ms': (total_elapsed_ns / len(positions)) / 1_000_000,
        'max_elapsed_ms': max_elapsed_ns / 1_000_000,
        'timeouts': timeouts,
        'total_nodes': total_nodes,
        'total_leaves': total_leaves,
        'nps': total_nodes / elapsed_s if elapsed_s > 0 else 0.0,
        'mean_depth': sum(depths) / len(depths),
        'min_depth': min(depths),
        'max_depth': max(depths),
        'regret': sum(regrets) / len(regrets),
        'top1_accuracy': top1_hits / len(positions),
        'by_stage': stage_summary,
    }


def _eval_cost_task(
    candidate: SearchCandidate, positions: Sequence[CandidatePosition]
) -> dict[str, Any]:
    """評価器単体コスト（us/eval）と容量を計測する。"""
    items = [(p.example.board, 'B', p.example.board.legal_mask('B')) for p in positions]
    fn = candidate.masked_bitboard_evaluator
    if fn is None:
        if 'unroll_w0_sum' in candidate.speed_options:

            def w0_fn(b: BitPosition, t: str, m: int) -> float:
                return manual_evaluation._mobility_value_from_mask_unrolled(b, t, m)

            fn = w0_fn
        else:

            def base_fn(b: BitPosition, t: str, _m: int) -> float:
                return candidate.bitboard_evaluator(b, t)

            fn = base_fn

    for b, t, m in items[:20]:
        fn(b, t, m)
    started = perf_counter()
    for _ in range(25):
        for b, t, m in items:
            fn(b, t, m)
    us = ((perf_counter() - started) / (25 * len(items))) * 1_000_000
    return {
        'us_per_eval': us,
        'model_size_bytes': candidate.model_size_bytes,
        'model_sha256': candidate.model_sha256,
    }


def _run_ga_regression(candidate: SearchCandidate) -> dict[str, Any]:
    """Game Analysis 回帰ベンチマーク（56局面）を6.5s探索で検証する。"""
    if _digest(_GA_PATH) != _GA_SHA256:
        raise ValueError('ga_benchmark_hash_mismatch')
    raw = json.loads(_GA_PATH.read_bytes())
    entries = raw['entries']
    policy = timed_search.ResponsePolicy(
        target_ns=7_000_000_000,
        new_depth_margin_ns=1_000_000_000,
        stop_margin_ns=500_000_000,
        max_depth=6,
        research_depth='time',
    )
    total_nodes = 0
    total_ns = 0
    depths: list[int] = []
    played_matches = 0
    exact_checked = 0
    exact_optimal = 0
    timeouts = 0
    for entry in entries:
        rows = tuple(str(r) for r in entry['board'])
        turn = str(entry['turn'])
        moves = _legal_rows(rows, turn)
        started = perf_counter()
        res = timed_search.search_iterative(
            rows,
            turn,
            moves,
            _legal_rows,
            _apply_rows,
            command_received_ns=int(started * 1_000_000_000),
            policy=policy,
            clock=lambda: int(perf_counter() * 1_000_000_000),
            tt_capacity=0,
            move_ordering='adap-d3-ekh-m1',
            board_backend='bitboard',
            bitboard_evaluator=candidate.bitboard_evaluator,
            speed_options=candidate.speed_options,
            masked_bitboard_evaluator=candidate.masked_bitboard_evaluator,
        )
        elapsed_ns = int((perf_counter() - started) * 1_000_000_000)
        if elapsed_ns > policy.target_ns:
            timeouts += 1
        total_nodes += res.nodes
        total_ns += elapsed_ns
        depths.append(res.completed_depth)
        pm = entry.get('played_move')
        if isinstance(pm, list) and len(pm) == 2 and res.move == (pm[0], pm[1]):
            played_matches += 1
        ex = entry.get('exact', {})
        if ex.get('status') == 'complete' and res.move is not None:
            exact_checked += 1
            best_mvs = {tuple(int(x) for x in m.split()) for m in ex.get('best_moves', ())}
            if res.move in best_mvs:
                exact_optimal += 1
    elapsed_s = total_ns / 1_000_000_000
    return {
        'positions': len(entries),
        'timeouts': timeouts,
        'mean_depth': sum(depths) / len(depths),
        'nps': total_nodes / elapsed_s if elapsed_s > 0 else 0.0,
        'played_move_match_rate': played_matches / len(entries),
        'exact_checked': exact_checked,
        'exact_optimal_rate': exact_optimal / exact_checked if exact_checked else None,
    }


def _run_endgame_oracle(
    candidate: SearchCandidate, positions: Sequence[CandidatePosition]
) -> dict[str, Any]:
    """空き8以下の局面で完全読みoracleと探索手の一致・regretを確認する。"""
    endgame = [
        p
        for p in positions
        if 64 - (p.example.board.black | p.example.board.white).bit_count() <= 8
    ]
    if not endgame:
        return {'positions': 0}
    policy = timed_search.ResponsePolicy(
        target_ns=7_000_000_000,
        new_depth_margin_ns=1_000_000_000,
        stop_margin_ns=500_000_000,
        max_depth=6,
        research_depth='time',
    )
    regrets: list[float] = []
    optimal_hits = 0
    for item in endgame:
        rows = item.example.board.to_rows()
        moves = _legal_rows(rows, 'B')
        oracle = exact_endgame(rows, 'B', max_empties=8)
        oracle_vals = oracle['move_values']
        best_val = max(oracle_vals.values())
        res = timed_search.search_iterative(
            rows,
            'B',
            moves,
            _legal_rows,
            _apply_rows,
            command_received_ns=int(perf_counter() * 1_000_000_000),
            policy=policy,
            clock=lambda: int(perf_counter() * 1_000_000_000),
            tt_capacity=0,
            move_ordering='adap-d3-ekh-m1',
            board_backend='bitboard',
            bitboard_evaluator=candidate.bitboard_evaluator,
            speed_options=candidate.speed_options,
            masked_bitboard_evaluator=candidate.masked_bitboard_evaluator,
        )
        assert res.move is not None
        sel_val = oracle_vals[f'{res.move[0]} {res.move[1]}']
        regrets.append(float(best_val - sel_val))
        if sel_val == best_val:
            optimal_hits += 1
    return {
        'positions': len(endgame),
        'oracle_regret': sum(regrets) / len(regrets),
        'oracle_top1': optimal_hits / len(endgame),
    }


def _run_all(root: Path) -> None:
    """Stage B の全タスクをチェックポイント保存しながら逐次実行する。"""
    root.mkdir(parents=True, exist_ok=True)
    ck_dir = root / 'checkpoints'
    ck_dir.mkdir(parents=True, exist_ok=True)

    protected = frozenset(json.loads(_PROTECTED_PATH.read_bytes())['protected_games'])
    val_2211, _ = read_candidates(_DB_PATH, _DB_SHA256, protected, 'validation', 2211)
    val_200 = val_2211[:200]
    val_144 = val_2211[:144]
    candidates = _load_candidates()

    d4_policy = timed_search.ResponsePolicy(
        target_ns=9_500_000_000,
        new_depth_margin_ns=200_000_000,
        stop_margin_ns=100_000_000,
        max_depth=4,
    )
    d6_policy = timed_search.ResponsePolicy(
        target_ns=9_500_000_000,
        new_depth_margin_ns=200_000_000,
        stop_margin_ns=100_000_000,
        max_depth=6,
    )
    t65_policy = timed_search.ResponsePolicy(
        target_ns=7_000_000_000,
        new_depth_margin_ns=1_000_000_000,
        stop_margin_ns=500_000_000,
        max_depth=6,
        research_depth='time',
    )
    t90_policy = timed_search.ResponsePolicy(
        target_ns=9_500_000_000,
        new_depth_margin_ns=1_000_000_000,
        stop_margin_ns=500_000_000,
        max_depth=6,
        research_depth='time',
    )

    suites: tuple[tuple[str, Callable[[SearchCandidate], dict[str, Any]]], ...] = (
        ('eval_cost', lambda c: _eval_cost_task(c, val_200)),
        ('fixed_d4', lambda c: _run_search_suite(c, val_200, policy=d4_policy)),
        ('fixed_d6', lambda c: _run_search_suite(c, val_200, policy=d6_policy)),
        ('endgame_oracle', lambda c: _run_endgame_oracle(c, val_2211)),
        ('game_analysis', _run_ga_regression),
        (
            'timed_6_5s',
            lambda c: _run_search_suite(c, val_144, policy=t65_policy, limit_ns=6_500_000_000),
        ),
        ('timed_9_0s', lambda c: _run_search_suite(c, val_144, policy=t90_policy, limit_ns=None)),
    )

    total = len(suites) * len(candidates)
    completed = 0
    for suite_name, fn in suites:
        for cand in candidates:
            ck_path = ck_dir / f'{suite_name}-{cand.candidate_id}.json'
            if ck_path.exists():
                completed += 1
                continue
            res_info = _check_resources(root)
            _emit(
                root,
                stage='running',
                suite=suite_name,
                candidate=cand.candidate_id,
                completed_tasks=completed,
                total_tasks=total,
                **res_info,
            )
            payload = {
                'stage_id': _STAGE_ID,
                'suite': suite_name,
                'candidate_id': cand.candidate_id,
                'model_sha256': cand.model_sha256,
                'result': fn(cand),
            }
            replace_json(ck_path, payload)
            completed += 1
            _emit(
                root,
                stage='checkpoint_saved',
                suite=suite_name,
                candidate=cand.candidate_id,
                completed_tasks=completed,
                total_tasks=total,
            )

    _emit(root, stage='review', completed_tasks=completed, total_tasks=total)


def _analyze(root: Path) -> dict[str, Any]:
    """完了済みStage Bチェックポイントを集計して返す。"""
    ck_dir = root / 'checkpoints'
    results: dict[str, dict[str, Any]] = {}
    if ck_dir.exists():
        for path in sorted(ck_dir.glob('*.json')):
            data = json.loads(path.read_bytes())
            suite = str(data['suite'])
            cid = str(data['candidate_id'])
            results.setdefault(suite, {})[cid] = data['result']
    return {'stage_id': _STAGE_ID, 'suites': results}


def main(argv: Sequence[str] | None = None) -> None:
    """run / analyze / status を提供する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'analyze', 'status'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args(argv)
    root = args.directory.resolve()

    if args.action == 'analyze':
        print(json.dumps(_analyze(root), ensure_ascii=False, indent=2))
        return
    if args.action == 'status':
        state = json.loads((root / 'state.json').read_bytes())
        pid = int(state['pid'])
        print(json.dumps({**state, 'alive': identity(pid) is not None}, ensure_ascii=False))
        return

    root.mkdir(parents=True, exist_ok=True)
    with lease(root / 'worker.lock'):
        try:
            _run_all(root)
        finally:
            replace_json(
                root / 'worker-exit.json',
                {
                    'experiment': _STAGE_ID,
                    'pid': os.getpid(),
                    'utc': datetime.now(timezone.utc).isoformat(),
                },
            )


if __name__ == '__main__':
    main()
