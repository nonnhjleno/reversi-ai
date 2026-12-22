"""Eval-1候補を既存探索と実通信で測定する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from time import perf_counter_ns
from typing import cast
from unittest.mock import patch

from harness import referee
from reversi_player import ai_engine, manual_evaluation, reversi, timed_search
from reversi_player.bitboard import BitPosition
from reversi_player.candidate_d import SPEED_OPTIONS
from reversi_player.eval_1_model import Model
from tools.search_quality import exact_endgame
from tools.tt_1 import _peak_working_set, _policy_for

_CONDITIONS = ('A', 'B', 'C', 'D')
_ORDERING = 'adap-d3-ekh-m1'


def _digest(path: Path) -> str:
    """証拠に付けるSHA-256を返す。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _model(path: Path) -> Model:
    """学習時に選んだ整数係数の形状と値域を検証する。"""
    raw = json.loads(path.read_text(encoding='utf-8'))
    table = raw['models'][raw['winner_by_validation_rmse']]
    if len(table) != 65 or any(
        len(row) != 12 or any(type(v) is not int or abs(v) > 64 * 1024 for v in row)
        for row in table
    ):
        raise ValueError('invalid Eval-1 model')
    return Model(tuple(tuple(row) for row in table))


def _legal(rows: ai_engine.BoardRows, turn: str) -> ai_engine.LegalMoves:
    """独立refereeで照合できる合法手を得る。"""
    return tuple(referee.legal_moves(rows, turn))


def _settings(
    condition: str, model: Model
) -> tuple[
    timed_search.BitboardEvaluator, tuple[str, ...], timed_search.MaskedBitboardEvaluator | None
]:
    """4構成の評価器と速度オプションを決める。"""
    if condition == 'A':
        return manual_evaluation.evaluator('manual-mobility'), (), None
    if condition == 'B':
        return manual_evaluation.evaluator('manual-mobility'), SPEED_OPTIONS, None
    if condition == 'C':
        return model, (), None
    return model, SPEED_OPTIONS[:-1], model.unrolled


def _policy(budget: str) -> timed_search.ResponsePolicy:
    """Speed研究の予算を再利用し、固定深度を4にそろえる。"""
    if budget == 'fixed4':
        return timed_search.ResponsePolicy(max_depth=4)
    return _policy_for(budget)


def _search(
    board: BitPosition,
    turn: str,
    condition: str,
    budget: str,
    model: Model,
) -> dict[str, object]:
    """検索の実測値と合法性を同時に記録する。"""
    rows = board.to_rows()
    legal = _legal(rows, turn)
    evaluator, speed, masked = _settings(condition, model)
    begin = perf_counter_ns()
    result = timed_search.search_iterative(
        rows,
        turn,
        legal,
        _legal,
        referee.apply_move,
        command_received_ns=begin,
        policy=_policy(budget),
        tt_capacity=0,
        move_ordering=_ORDERING,
        board_backend='bitboard',
        bitboard_evaluator=evaluator,
        speed_options=speed,
        masked_bitboard_evaluator=masked,
    )
    elapsed = perf_counter_ns() - begin
    if (legal and result.move not in legal) or (not legal and result.move is not None):
        raise ValueError(f'invalid searched move: {result}')
    return {
        'elapsed_ns': elapsed,
        'nps': 1e9 * result.nodes / elapsed,
        'ns_per_node': elapsed / result.nodes if result.nodes else None,
        'peak_working_set_bytes': _peak_working_set(),
        **asdict(result),
    }


def _protocol(condition: str, budget: str, model: Model) -> None:
    """通常のコマンド処理を研究用評価器に接続する。"""
    original = timed_search.search_iterative
    evaluator, speed, masked = _settings(condition, model)

    def run(
        rows: ai_engine.BoardRows,
        color: str,
        moves: ai_engine.LegalMoves,
        legal_for: ai_engine.LegalMovesFor,
        apply: ai_engine.ApplyMove,
        **settings: object,
    ) -> timed_search.TimedResult:
        """受信時刻を維持して、既存探索に候補設定を渡す。"""
        received = settings['command_received_ns']
        if not isinstance(received, int):
            raise ValueError('invalid command timer')
        return original(
            rows,
            color,
            moves,
            legal_for,
            apply,
            command_received_ns=received,
            policy=_policy(budget),
            tt_capacity=0,
            move_ordering=_ORDERING,
            board_backend='bitboard',
            bitboard_evaluator=evaluator,
            speed_options=speed,
            masked_bitboard_evaluator=masked,
        )

    with patch.object(timed_search, 'search_iterative', run):
        reversi.main()


def _communication(model_path: Path, condition: str, budget: str) -> dict[str, object]:
    """初回応答とgenmoveを実プロセスに送信し、応答の期限を測る。"""
    argv = [
        sys.executable,
        '-B',
        '-u',
        '-m',
        'tools.eval_1_bench',
        'protocol',
        str(model_path),
        condition,
        budget,
    ]
    env = {name: value for name, value in os.environ.items() if not name.startswith('REVERSI_')}
    startup = perf_counter_ns()
    p = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    reader = ThreadPoolExecutor(max_workers=1)
    try:
        assert p.stdin is not None and p.stdout is not None
        p.stdin.write('name\n')
        p.stdin.flush()
        name = reader.submit(p.stdout.readline).result(timeout=10).strip()
        name_ns = perf_counter_ns() - startup
        started = perf_counter_ns()
        p.stdin.write('genmove B\n')
        p.stdin.flush()
        move = reader.submit(p.stdout.readline).result(timeout=10).strip()
        move_ns = perf_counter_ns() - started
        stdout, stderr = p.communicate('quit\n', timeout=5)
        legal = {'%d %d' % xy for xy in _legal(referee.INITIAL_ROWS, 'B')}
        if (
            p.returncode != 0
            or not name
            or move not in legal
            or max(name_ns, move_ns) > 10_000_000_000
        ):
            raise ValueError(f'protocol failure: {name!r}, {move!r}, {stderr!r}')
        return {
            'argv': argv,
            'name': name,
            'move': move,
            'name_ns': name_ns,
            'genmove_ns': move_ns,
            'stdout_after_move': stdout,
            'stderr': stderr,
            'exit_code': p.returncode,
        }
    finally:
        if p.poll() is None:
            p.kill()
            p.communicate()
        reader.shutdown()


def _timing(boards: list[BitPosition], model: Model) -> dict[str, float]:
    """特徴計算を含む評価一回の費用を、順序反転した反復から計測する。"""
    samples: dict[str, list[float]] = {tag: [] for tag in _CONDITIONS}
    masks = [board.legal_mask('B') for board in boards]
    for run in range(9):
        for tag in _CONDITIONS if run % 2 == 0 else _CONDITIONS[::-1]:
            evaluator, speed, masked = _settings(tag, model)
            if tag == 'B':
                masked = manual_evaluation._mobility_value_from_mask_unrolled
            start = perf_counter_ns()
            for _ in range(64):
                for board, mask in zip(boards, masks, strict=True):
                    if masked is not None and speed:
                        masked(board, 'B', mask)
                    else:
                        evaluator(board, 'B')
            samples[tag].append((perf_counter_ns() - start) / (len(boards) * 64))
    return {tag: statistics.median(values) for tag, values in samples.items()}


def _development(db_path: Path, model_path: Path, regression: Path, out: Path) -> None:
    """事前に定義した局面選定規則で、4構成の探索を実行する。"""
    if out.exists():
        raise FileExistsError(out)
    model = _model(model_path)
    boards: list[BitPosition] = []
    refs: list[tuple[str, BitPosition, str, dict[str, int]]] = []
    with sqlite3.connect(f'{db_path.resolve().as_uri()}?mode=ro', uri=True) as db:
        for ply in (21, 33, 45, 53):
            rows = db.execute(
                "SELECT id,a,b FROM position JOIN label USING(id) WHERE split='test' "
                'AND level=5 AND rank=0 AND ply=? ORDER BY game, id LIMIT 8',
                (ply,),
            ).fetchall()
            if len(rows) < 8:
                raise ValueError(f'insufficient comparable test positions: {ply}')
            boards.extend(BitPosition(int(a, 16), int(b, 16)) for _, a, b in rows)
            key, a, b = rows[0]
            scores = dict(db.execute('SELECT move,value FROM label WHERE id=? AND level=5', (key,)))
            refs.append((key, BitPosition(int(a, 16), int(b, 16)), 'B', scores))
    source = json.loads(regression.read_text(encoding='utf-8'))
    if source['formal_independent_evaluation'] is not False:
        raise ValueError('expected only development regression positions')
    records = [row for row in source['entries'] if row['turn'] in ('B', 'W')]
    with out.open('x', encoding='utf-8') as stream:

        def record(value: dict[str, object]) -> None:
            """各計測を行単位で保存する。"""
            stream.write(json.dumps(value, ensure_ascii=True, allow_nan=False) + '\n')
            stream.flush()

        record(
            {
                'model_sha256': _digest(model_path),
                'db_sha256': _digest(db_path),
                'regression_sha256': _digest(regression),
                'python': sys.version,
                'sources': {
                    path: _digest(Path(path))
                    for path in (
                        'tools/eval_1_bench.py',
                        'reversi_player/eval_1_model.py',
                        'reversi_player/timed_search.py',
                    )
                },
                'eval_ns': _timing(boards, model),
            }
        )
        for index, (key, board, turn, scores) in enumerate(refs):
            budgets = ('fixed4', 'time6.5', 'time9.0') if index in (1, 2) else ('fixed4',)
            for budget in budgets:
                for tag in _CONDITIONS if index % 2 == 0 else _CONDITIONS[::-1]:
                    row = _search(board, turn, tag, budget, model)
                    x, y = cast(tuple[int, int], row['move'])
                    move = f'{chr(x + 97)}{y + 1}'
                    record(
                        {
                            'dataset': 'wthor',
                            'id': key,
                            'condition': tag,
                            'budget': budget,
                            'teacher_regret': max(scores.values()) - scores[move],
                            **row,
                        }
                    )
        for entry in records:
            board = BitPosition.from_rows(tuple(entry['board']))
            turn = entry['turn']
            values = entry.get('reference', {}).get('values', {})
            for tag in _CONDITIONS:
                row = _search(board, turn, tag, 'fixed4', model)
                selected = row['move']
                move_key = '%d %d' % cast(tuple[int, int], selected) if selected is not None else ''
                regret = max(values.values()) - values[move_key] if move_key in values else None
                record(
                    {
                        'dataset': 'game-analysis',
                        'id': entry['entry_id'],
                        'condition': tag,
                        'budget': 'fixed4',
                        'reference_regret': regret,
                        **row,
                    }
                )
        oracle_cases = sorted(
            (entry for entry in records if entry['features']['empties'] <= 8),
            key=lambda entry: (entry['features']['empties'], entry['entry_id']),
        )[:4]
        if not oracle_cases:
            raise ValueError('no endgame fixtures')
        for entry in oracle_cases:
            board = BitPosition.from_rows(tuple(entry['board']))
            oracle_turn = entry['turn']
            exact = exact_endgame(board.to_rows(), oracle_turn, max_empties=8)
            for tag in _CONDITIONS:
                row = _search(board, oracle_turn, tag, 'time9.0', model)
                selected = row['move']
                if selected is not None:
                    key = '%d %d' % cast(tuple[int, int], selected)
                    if key not in exact['optimal_moves'] or row[
                        'value'
                    ] != ai_engine._terminal_score(exact['margin']):
                        raise ValueError(f'exact endgame mismatch: {entry["entry_id"]} {tag}')
                record(
                    {
                        'dataset': 'endgame',
                        'id': entry['entry_id'],
                        'condition': tag,
                        'budget': 'time9.0',
                        'oracle': exact,
                        **row,
                    }
                )
        for budget in ('time6.5', 'time9.0'):
            for tag in _CONDITIONS:
                record(
                    {
                        'dataset': 'live',
                        'condition': tag,
                        'budget': budget,
                        **_communication(model_path, tag, budget),
                    }
                )


def main() -> None:
    """比較と実通信の子プロセスで共通のCLIを使う。"""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    live = sub.add_parser('protocol')
    live.add_argument('model', type=Path)
    live.add_argument('condition', choices=_CONDITIONS)
    live.add_argument('budget', choices=('time6.5', 'time9.0'))
    run = sub.add_parser('development')
    for path in ('database', 'model', 'regression', 'out'):
        run.add_argument(path, type=Path)
    args = parser.parse_args()
    if args.action == 'protocol':
        _protocol(args.condition, args.budget, _model(args.model))
    else:
        _development(args.database, args.model, args.regression, args.out)


if __name__ == '__main__':
    main()
