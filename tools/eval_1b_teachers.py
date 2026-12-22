"""登録した開発局面の全合法手の教師比較と独立終盤照合。"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from ctypes import wintypes
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter
from typing import cast
from uuid import uuid4

from reversi_player.bitboard import BitPosition
from tools.eval_1_data import _checked
from tools.phase7_longrun_os import child, identity, lease, replace_json
from tools.search_quality import exact_endgame

_EDAX_SHA = 'a0c502713d1ab9c67f70a94e1929d63fde99f00061e0a631e4ef858e2928191c'
_EDAX_EVAL_SHA = 'f8b2299612d9fa4414157e70e932636e33111c2602d0c2fc382a7d90ef21b792'
_EDAX_LINE = re.compile(
    r'^\s*(\d+)\|\s*(\S+)\s+([+-]?\d+)\s+(\d+):(\d+\.\d+)\s+(\d+)(?:\s|$)', re.M
)


@dataclass(frozen=True)
class Score:
    """局面の手番側での候補評価。深度表記は教師の原表記。"""

    value: int
    depth: str
    nodes: int
    reported_seconds: float | None = None


@dataclass(frozen=True)
class Case:
    """学習に使わない比較局面と教師ごとの着手候補。"""

    position_id: str
    ply: int
    board: BitPosition
    lv5: dict[str, Score]
    lv9: dict[str, Score]


def _coordinate(move: tuple[int, int]) -> str:
    """入力の0始まりの着手をオセロの棋譜表記にする。"""
    x, y = move
    return f'{chr(97 + x)}{y + 1}'


def _cases(db: sqlite3.Connection, begin: int, end: int) -> list[Case]:
    """事前登録のvalidation範囲を読み、教師支持集合を独立した盤面と照合する。"""
    cases = []
    for key, ply, a, b in db.execute(
        'SELECT p.id,p.ply,p.a,p.b FROM cohort c JOIN position p USING(id) '
        "WHERE c.split='validation' AND c.seq BETWEEN ? AND ? ORDER BY c.seq",
        (begin, end),
    ):
        board = BitPosition(int(a, 16), int(b, 16))
        legal = {_coordinate(move) for move in board.legal_moves('B')}
        results: dict[int, dict[str, Score]] = {5: {}, 9: {}}
        for level, move, val, depth, nodes in db.execute(
            'SELECT level,move,value,depth,nodes FROM label WHERE id=? AND level IN (5,9) ORDER BY level,rank',
            (key,),
        ):
            if move in results[level] or not -64 <= val <= 64 or nodes < 0:
                raise ValueError(f'invalid label {key}:{level}:{move}')
            results[level][move] = Score(val, depth, nodes)
        if any(
            set(scores) != legal or _regret(next(iter(scores)), scores) != 0
            for scores in results.values()
        ):
            raise ValueError(f'incomplete or unsorted teacher labels: {key}')
        cases.append(Case(key, ply, board, results[5], results[9]))
    if len(cases) != end - begin + 1:
        raise ValueError('missing registered development positions')
    return cases


def _regret(move: str, reference: dict[str, Score]) -> int:
    """参照集合の最善評価から指定着手が失う石差を返す。"""
    return max(item.value for item in reference.values()) - reference[move].value


def _rank(move: str, reference: dict[str, Score]) -> int:
    """同点を同順位とする1始まりの順位。"""
    return 1 + sum(item.value > reference[move].value for item in reference.values())


def _pair(left: dict[str, Score], right: dict[str, Score]) -> dict[str, object]:
    """絶対差、最善集合、双方向のregret・順位、同値を除いた順序の反転を返す。"""
    if set(left) != set(right) or not left:
        raise ValueError('teacher comparison requires equal nonempty actions')
    best_left = [move for move in left if _regret(move, left) == 0]
    best_right = [move for move in right if _regret(move, right) == 0]
    differing = comparable = 0
    moves = list(left)
    for i, a in enumerate(moves):
        for b in moves[i + 1 :]:
            sign = (left[a].value - left[b].value) * (right[a].value - right[b].value)
            if sign:
                comparable += 1
                differing += sign < 0
    return {
        'move_mae': statistics.mean(abs(left[m].value - right[m].value) for m in left),
        'best_value_abs_difference': abs(left[best_left[0]].value - right[best_right[0]].value),
        'best_left': sorted(best_left),
        'best_right': sorted(best_right),
        'best_set_equal': set(best_left) == set(best_right),
        'best_set_intersects': bool(set(best_left) & set(best_right)),
        'left_first_rank_in_right': _rank(best_left[0], right),
        'right_first_rank_in_left': _rank(best_right[0], left),
        'left_first_regret_in_right': _regret(best_left[0], right),
        'right_first_regret_in_left': _regret(best_right[0], left),
        'pair_inversions': differing,
        'pair_comparable': comparable,
    }


def _oracle(board: BitPosition) -> dict[str, Score] | None:
    """6空き以下を配列refereeの独立完全読みで照合する。"""
    if 64 - (board.black | board.white).bit_count() > 6:
        return None
    exact = exact_endgame(board.to_rows(), 'B', max_empties=6)
    return {
        _coordinate((int(coord[0]), int(coord[2]))): Score(value, 'independent-exact', 0)
        for coord, value in exact['move_values'].items()
    }


def _parse_edax(text: str, count: int) -> list[Score]:
    """連番の全結果を検証し、符号、探索深度、ノード数、内蔵時間を読む。"""
    result: list[Score] = []
    for index, depth, value, minutes, seconds, nodes in _EDAX_LINE.findall(text):
        if int(index) != len(result) + 1 or not -64 <= int(value) <= 64:
            raise ValueError(f'invalid Edax solve row: {index}')
        result.append(Score(int(value), depth, int(nodes), int(minutes) * 60 + float(seconds)))
    if len(result) != count:
        raise ValueError(f'Edax solve row count {len(result)}/{count}')
    return result


def _obf(player: int, opponent: int) -> str:
    """手番側をXにそろえたEdaxの局面表記を返す。"""
    return (
        ''.join('X' if player >> i & 1 else 'O' if opponent >> i & 1 else '-' for i in range(64))
        + ' X;'
    )


def _edax_batch(cases: list[Case], exe: Path, evidence: Path) -> list[dict[str, Score]]:
    """全合法な子局面をEdaxで一括評価し、親の手番視点に戻す。"""
    work: list[tuple[int, str, int, str]] = []
    results: list[dict[str, Score]] = [{} for _ in cases]
    for index, case in enumerate(cases):
        for move in case.board.legal_moves('B'):
            key = _coordinate(move)
            child = case.board.play('B', move)
            if child.legal_mask('W'):
                work.append((index, key, -1, _obf(child.white, child.black)))
            elif child.legal_mask('B'):
                work.append((index, key, 1, _obf(child.black, child.white)))
            else:
                results[index][key] = Score(
                    child.black.bit_count() - child.white.bit_count(), 'terminal-board-diff', 0
                )
    source = evidence / 'edax.obf'
    source.write_text(''.join(row[3] + '\n' for row in work), encoding='ascii')
    argv = [
        str(exe),
        '-solve',
        str(source),
        '-l',
        '8',
        '-n',
        '1',
        '-h',
        '18',
        '-book-usage',
        'off',
        '-ponder',
        'off',
    ]
    replace_json(
        evidence / 'request.json',
        {
            'argv': argv,
            'cases': [c.position_id for c in cases],
            'children': [row[:3] for row in work],
        },
    )
    if work:
        started = perf_counter()
        with (
            (evidence / 'stdout.txt').open('xb') as out,
            (evidence / 'stderr.txt').open('xb') as err,
        ):
            process = subprocess.run(
                argv, cwd=exe.parent, stdout=out, stderr=err, timeout=300, check=False
            )
        replace_json(
            evidence / 'exit.json',
            {'code': process.returncode, 'elapsed_seconds': perf_counter() - started},
        )
        process.check_returncode()
        scores = _parse_edax(
            (evidence / 'stdout.txt').read_text(encoding='ascii', errors='replace'), len(work)
        )
        for (index, action, sign, _), score in zip(work, scores, strict=True):
            results[index][action] = Score(
                sign * score.value, score.depth, score.nodes, score.reported_seconds
            )
    return results


def _write_metrics(cases: list[Case], output: Path, edax: list[dict[str, Score]] | None) -> None:
    """局面別の原評価、方向別regret、oracle照合と段階集計を保存する。"""
    rows: list[dict[str, object]] = []
    for i, case in enumerate(cases):
        oracle = _oracle(case.board)
        teachers = {'lv5': case.lv5, 'lv9': case.lv9}
        if edax is not None:
            teachers['edax-root-equivalent9'] = edax[i]
        comparisons = {'lv5_lv9': _pair(case.lv5, case.lv9)}
        if edax is not None:
            comparisons['edax_lv9'] = _pair(edax[i], case.lv9)
        if oracle is not None:
            for label, scores in teachers.items():
                comparisons[label + '_oracle'] = _pair(scores, oracle)
            teachers['oracle'] = oracle
        rows.append(
            {
                'id': case.position_id,
                'ply': case.ply,
                'stage': 'early' if case.ply < 28 else ('middle' if case.ply < 43 else 'late'),
                'teachers': {
                    label: {m: asdict(v) for m, v in scores.items()}
                    for label, scores in teachers.items()
                },
                'comparisons': comparisons,
            }
        )
    summary: dict[str, dict[str, dict[str, object]]] = {}
    for stage in ('all', 'early', 'middle', 'late'):
        group = [
            cast(dict[str, dict[str, object]], row['comparisons'])
            for row in rows
            if stage == 'all' or stage == row['stage']
        ]
        keys = sorted({k for comparisons in group for k in comparisons})
        summary[stage] = {}
        for key in keys:
            entries = [comparison[key] for comparison in group if key in comparison]
            summary[stage][key] = {
                'count': len(entries),
                **{
                    m: statistics.mean(float(cast(float, e[m])) for e in entries)
                    for m in (
                        'move_mae',
                        'best_value_abs_difference',
                        'best_set_equal',
                        'best_set_intersects',
                        'left_first_regret_in_right',
                        'right_first_regret_in_left',
                        'left_first_rank_in_right',
                        'right_first_rank_in_left',
                    )
                },
                'pair_inversions': sum(int(cast(int, e['pair_inversions'])) for e in entries),
                'pair_comparable': sum(int(cast(int, e['pair_comparable'])) for e in entries),
            }
    replace_json(output, {'summary': summary, 'positions': rows})


def _await_primary(pid: int, created: int) -> None:
    """既存の生成プロセスをポーリングせず、Windowsの終了シグナルを待つ。"""
    expected = {'pid': pid, 'created': created}
    if identity(pid) != expected:
        return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x100000, False, pid)
    if not handle:
        if identity(pid) != expected:
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if identity(pid) == expected and kernel.WaitForSingleObject(handle, 0xFFFFFFFF) != 0:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def _audit_sha() -> str:
    """待機中に比較プログラムと登録条件が変更されていないことを確かめる。"""
    paths = (
        'tools/eval_1b_teachers.py',
        'tools/search_quality.py',
        'harness/referee.py',
        'reversi_player/bitboard.py',
        'docs/reports/eval_1b_teacher_audit.md',
    )
    hashes = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in paths}
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def _reserve_edax(root: Path, exe: Path) -> None:
    """既存の分離起動APIで、教師生成後の照合プロセスを1件登録する。"""
    receipt = root / 'edax-queue-launch.json'
    with lease(root / 'edax-queue-launch.lock'):
        if receipt.exists():
            earlier = json.loads(receipt.read_bytes())
            who = identity(earlier['pid'])
            if who is not None and who == earlier['identity']:
                raise ValueError('Edax already queued')
        if (root / 'teacher-audit-edax.json').exists():
            raise ValueError('Edax audit already complete')
        primary = json.loads((root / 'pending.json').read_bytes())['identity']
        if primary is None:
            raise ValueError('primary process identity unavailable')
        log = root / f'edax-queue-{uuid4().hex}.log'
        audit_sha = _audit_sha()
        process = child(
            [
                sys.executable,
                '-B',
                '-m',
                'tools.eval_1b_teachers',
                str(root),
                '--edax',
                str(exe),
                '--after-primary',
                str(primary['pid']),
                str(primary['created']),
                '--audit-sha',
                audit_sha,
            ],
            Path.cwd(),
            log,
            detached=True,
        )
        replace_json(
            receipt,
            {
                'pid': process.pid,
                'identity': identity(process.pid),
                'predecessor': primary,
                'audit_sha256': audit_sha,
                'log': str(log),
            },
        )
        print(f'Edax queue PID {process.pid}')


def _run_edax(root: Path, exe: Path, cases: list[Case]) -> None:
    """計測を重ねず、Edaxのバッチを証拠付きで実行する。"""
    output = root / 'teacher-audit-edax.json'
    if output.exists():
        raise FileExistsError(output)
    _checked(exe, _EDAX_SHA)
    _checked(exe.parent / 'data/eval.dat', _EDAX_EVAL_SHA)
    with lease(root / 'launch.lock'), lease(root / 'worker.lock'), lease(root / 'edax-audit.lock'):
        pending = json.loads((root / 'pending.json').read_bytes())
        who = identity(pending['pid'])
        if who and who == pending['identity']:
            raise ValueError('teacher generation worker is still active')
        batch_dir = root / 'edax-audit'
        batch_dir.mkdir(exist_ok=True)
        results: list[dict[str, Score]] = []
        for start in range(0, len(cases), 16):
            part = cases[start : start + 16]
            saved = batch_dir / f'complete-{start:04}.json'
            if not saved.exists():
                receipt = Path(tempfile.mkdtemp(prefix=f'part-{start:04}-', dir=batch_dir))
                data = _edax_batch(part, exe, receipt)
                replace_json(
                    saved,
                    {
                        'ids': [c.position_id for c in part],
                        'receipt': receipt.name,
                        'receipt_sha256': {
                            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                            for path in receipt.iterdir()
                            if path.is_file()
                        },
                        'results': [
                            {move: asdict(score) for move, score in row.items()} for row in data
                        ],
                    },
                )
            payload = json.loads(saved.read_bytes())
            if payload['ids'] != [c.position_id for c in part]:
                raise ValueError('Edax checkpoint positions changed')
            for name, digest in payload['receipt_sha256'].items():
                _checked(batch_dir / payload['receipt'] / name, digest)
            results.extend(
                {move: Score(**score) for move, score in row.items()} for row in payload['results']
            )
        _write_metrics(cases, output, results)


def main() -> None:
    """台帳を読み取り専用で監査し、別教師の仕事も独立実行へ登録できる。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--edax', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--queue-edax', action='store_true')
    mode.add_argument('--after-primary', type=int, nargs=2, help=argparse.SUPPRESS)
    parser.add_argument('--audit-sha', help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = args.directory.resolve()
    if (args.queue_edax or args.after_primary) and args.edax is None:
        parser.error('Edax executable required')
    if args.queue_edax:
        _reserve_edax(root, args.edax.resolve())
        return
    raw_state = root / 'edax-queue-state.json'
    if args.after_primary:
        pid, stamp = args.after_primary
        replace_json(
            raw_state,
            {'stage': 'waiting', 'pid': os.getpid(), 'primary_pid': pid, 'primary_created': stamp},
        )
        _await_primary(pid, stamp)
        if args.audit_sha != _audit_sha():
            replace_json(
                raw_state,
                {
                    'stage': 'failed',
                    'pid': os.getpid(),
                    'reason': 'registered audit source changed',
                },
            )
            raise ValueError('registered audit source changed')
        primary_stage = json.loads((root / 'state.json').read_bytes())['stage']
        if primary_stage != 'review':
            replace_json(
                raw_state,
                {'stage': 'review_required', 'pid': os.getpid(), 'primary_stage': primary_stage},
            )
            return
        replace_json(raw_state, {'stage': 'running', 'pid': os.getpid()})
    with sqlite3.connect(
        f'{(root / "dataset.sqlite3").as_uri()}?mode=ro', uri=True, timeout=20
    ) as db:
        cases = _cases(db, 1, 512)
    if args.edax is None:
        output = root / 'teacher-audit-ega.json'
        if output.exists():
            raise FileExistsError(output)
        _write_metrics(cases, output, None)
        return
    try:
        _run_edax(root, args.edax.resolve(), cases)
    except Exception as failure:
        if args.after_primary:
            replace_json(
                raw_state, {'stage': 'failed', 'pid': os.getpid(), 'reason': repr(failure)}
            )
        raise
    if args.after_primary:
        replace_json(raw_state, {'stage': 'complete', 'pid': os.getpid(), 'exit_code': 0})


if __name__ == '__main__':
    main()
