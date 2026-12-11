"""Manual-Aの保存済み評価アダプターをManual-Bの係数比較に接続する。"""

from __future__ import annotations

import importlib
import json
import os
import sys
from contextlib import contextmanager
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path
from time import perf_counter
from types import ModuleType
from typing import TYPE_CHECKING, Any, TypedDict, cast
from unittest.mock import patch

from tools.manual_b_state import STAGED_BOUNDARIES, STAGED_DESIGN, Mode, Result, Weights
from tools.phase7_longrun_os import shared_bytes

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

# Manual-A/Depthの保存済み探索・ハーネス証拠の動的JSON境界だけで使う。
type Raw = dict[str, Any]


class PairTask(TypedDict):
    """別プロセスに渡せる固定対局条件。"""

    assets: str
    output: str
    mode: Mode
    candidate: list[int]
    opponent: list[int]
    opening: dict[str, str]
    key: str
    registration: str


def read(path: Path) -> Raw:
    """Windowsで原子的に更新されるJSONを読み、オブジェクト形状を確認する。"""
    value: object = json.loads(shared_bytes(path))
    if not isinstance(value, dict):
        raise ValueError(f'expected JSON object: {path}')
    return cast(Raw, value)


def sha(path: Path) -> str:
    """保存済み実体のSHA-256を返す。"""
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


@lru_cache(maxsize=1)
def legacy(assets: Path) -> ModuleType:
    """共通作業フォルダにある事前検証済みManual-Aアダプターを読み込む。"""
    original = Path.cwd()
    paths = [str(assets / 'manual-a/20261205-01'), str(assets / 'depth/20261204-01')]
    with patch.object(sys, 'path', [*paths, *sys.path]):
        os.chdir(assets.parent)
        try:
            module = importlib.import_module('manual_pairs')
        finally:
            os.chdir(original)
    if Path(module.__file__ or '').resolve() != assets / 'manual-a/20261205-01/manual_pairs.py':
        raise ValueError('unexpected Manual-A adapter')
    return module


def _job(task: PairTask) -> Raw:
    """元の保存形式を保ちつつ、固定D5を明示する。"""
    return {
        'a': 'candidate',
        'b': 'opponent',
        'key': task['key'],
        'regime': 'mt' if task['mode'] == 'MT' else 'd3',
        'mode': task['mode'],
        'opening': task['opening'],
        'registration': task['registration'],
    }


def staged_table(weights: Weights) -> tuple[tuple[Weights, int], ...]:
    """Cの24係数をS05の葉占有数で引く表にする。固定係数の変更は拒否する。"""
    if len(weights) != len(STAGED_DESIGN.baseline) or any(
        type(weight) is not int or not low <= weight <= high
        for weight, (low, high) in zip(weights, STAGED_DESIGN.bounds, strict=True)
    ):
        raise ValueError('invalid Manual-C stage weights')
    middle, late = STAGED_BOUNDARIES
    early_row, middle_row, late_row = weights[:8], weights[8:16], weights[16:]
    return tuple(
        (early_row if n < middle else middle_row if n < late else late_row, 5000) for n in range(65)
    )


@contextmanager
def _bindings(task: PairTask) -> Iterator[ModuleType]:
    """既存処理の書込先と係数を試行内に束縛し、原実験には書き込まない。"""
    old = legacy(Path(task['assets']))
    directory = Path(task['output'])
    variants = {
        'candidate': {'weights': task['candidate']},
        'opponent': {'weights': task['opponent']},
    }
    with patch.object(old, 'OUT', directory), patch.object(old, 'VARIANTS', variants):
        original_write = old.write_arm

        def write_arm(path: Path, arm: str, role: str, regime: str) -> Path:
            """凍結済みの葉評価を試行用の係数表に結び付ける。"""
            original_write(path, arm, role, regime)
            weights = tuple(variants[arm]['weights'])
            if len(weights) == 8 and task['mode'] != 'D5':
                return path
            source = path.read_text(encoding='utf-8')
            if len(weights) != 8:
                table = staged_table(weights)
                anchor = f'manual_evaluation._MIDDLE = {weights!r}\n'
                if source.count(anchor) != 1:
                    raise ValueError('frozen coefficient adapter has changed')
                source = source.replace(
                    anchor,
                    anchor
                    + 'manual_evaluation._EVALUATORS["manual-mobility"] = '
                    + f'manual_evaluation._table_evaluator({table!r})\n',
                    1,
                )
            if task['mode'] == 'D5':
                cap = "os.environ['REVERSI_MAX_DEPTH']='3'"
                if source.count(cap) != 1:
                    raise ValueError('fixed depth adapter has changed')
                source = source.replace(cap, cap.replace("'3'", "'5'"), 1)
            path.write_text(source, encoding='utf-8')
            return path

        def assess_d5(attempt: Path, job: Raw, wall: float) -> Raw:
            def diagnostic(
                obj: Raw,
                board: tuple[str, ...],
                turn: str,
                move: tuple[int, int],
                command: Raw,
                _arm: str,
            ) -> Raw:
                with patch.dict(old.diagnostic.SETTINGS, {'MB5': ('manual', '5')}):
                    return cast(
                        Raw,
                        old.diagnostic.assert_diagnostic(
                            obj,
                            board,
                            turn,
                            move,
                            command,
                            'MB5',
                            tight=True,
                        ),
                    )

            with (
                patch.object(old.depth, 'OUT', directory),
                patch.object(old.depth, 'assert_diagnostic', diagnostic),
            ):
                result = cast(Raw, old.depth.assess(attempt, job, wall))
            report = read(attempt / 'report.json')
            old.verify_arm_record(attempt, job, report)
            incomplete = sum(
                move['completed_depth'] != 5 for leg in result['legs'] for move in leg['moves']
            )
            timing = read(attempt / 'timing.json')
            if len(report['games']) != len(timing['games']):
                raise ValueError('D5 timing coverage differs')
            if incomplete or wall > 1200:
                result['status'] = 'diagnostic'
                result['faults'].append('d5_incomplete' if incomplete else 'pair_wall_over_limit')
            return {**result, 'timing': timing, 'fixed_incomplete': incomplete}

        with patch.object(old, 'write_arm', write_arm):
            if task['mode'] == 'D5':
                with patch.object(old, 'assessment', assess_d5):
                    yield old
            else:
                yield old


def collect_pair(attempt: Path, task: PairTask) -> Raw:
    """既存ハーネスで候補対現係数の先後交換ペアを保存する。"""
    with _bindings(task) as old:
        return cast(Raw, old.capture(attempt, _job(task)))


def verify_pair(attempt: Path, task: PairTask) -> Raw:
    """保存した通信、独立referee、探索証拠と候補係数を再照合する。"""
    with _bindings(task) as old:
        return cast(Raw, old.verify(attempt, _job(task)))


def eligible(record: Raw) -> bool:
    """先後が揃い、指定深度・通信・応答に異常がない場合だけ比較に使う。"""
    return (
        record['status'] == 'eligible'
        and record['over7'] == 0
        and not record['faults']
        and not record['fixed_incomplete']
        and len(record['legs']) == 2
    )


def _signature(attempt: Path, game: Raw, depth: int) -> object:
    """完了した固定深度の半ペアを時計欄を除いて比較する。"""
    search = {}
    fields = ('turn', 'move', 'value', 'completed_depth', 'nodes', 'leaves', 'passes', 'cutoffs')
    for role in ('A', 'B'):
        (trace,) = attempt.glob(f'search-game-{game["leg"]}-{role}-*.jsonl')
        records = [json.loads(line) for line in trace.read_bytes().splitlines()]
        if any(row['completed_depth'] != depth for row in records):
            raise ValueError('previously completed leg has an incomplete search')
        search[role] = [[row[key] for key in fields] for row in records]
    return {
        'search': search,
        'game': [game[k] for k in ('colors', 'seeds', 'score_a', 'result', 'final_board')],
        'moves': [
            [move[k] for k in ('color', 'player', 'position', 'board')] for move in game['moves']
        ],
    }


def startup_recovery(
    task: PairTask,
    attempt: Path,
    result: Raw,
    replacement: Path | None = None,
) -> bool:
    """name段階の障害だけを再試行し、固定深度の完了済み片側を照合する。"""
    if result['status'] != 'diagnostic' or result['fixed_incomplete']:
        return False
    old = legacy(Path(task['assets']))
    report = read(attempt / 'report.json')
    if [game['leg'] for game in report['games']] != [0, 1]:
        return False
    completed = {}
    failed = 0
    for game in report['games']:
        error = game['error'] or {}
        if not error and game['protocol_status'] == 'verified' and task['mode'] != 'MT':
            completed[game['leg']] = game
        elif (
            error.get('kind') == 'timeout'
            and error.get('command') == 'name'
            and not game['moves']
            and game['score_a'] is None
            and game['protocol_status'] == 'failed'
            and all(c['command'] == 'name' for p in game['players'].values() for c in p['commands'])
        ):
            failed += 1
        else:
            return False
    if not failed:
        return False
    if completed:
        audit = old.depth.contracts.inspect_evaluation(report)
        if any(error != 'saved_protocol_invalid' for error in audit['integrity_errors']):
            return False
        verified = {
            g['leg'] for g in audit['gameplay']['per_leg_results'] if g['status'] == 'verified'
        }
        if verified != completed.keys():
            return False
    if completed and replacement is not None:
        games = read(replacement / 'report.json')['games']
        depth = 3 if task['mode'] == 'D3' else 5
        if any(
            _signature(attempt, game, depth) != _signature(replacement, games[i], depth)
            for i, game in completed.items()
        ):
            raise ValueError('completed fixed-depth leg differs after startup recovery')
    return True


def combine(assets: Path, rows: Sequence[Raw], seed: int, repetitions: int) -> Result:
    """保存済みのペアbootstrapと探索集計を呼び、選定用の整数値を取り出す。"""
    from tools.manual_b_state import digest

    if not rows or not all(map(eligible, rows)):
        raise ValueError('candidate has incomplete or unsafe pairs')
    depth = legacy(assets).depth
    with (
        patch.object(depth, 'SEED', {'bootstrap': seed}),
        patch.object(
            depth,
            'REGISTER',
            {'bootstrap': {'iterations': repetitions}},
        ),
    ):
        raw = cast(Raw, depth.group_stats(rows))
    legs = [leg for row in rows for leg in row['legs']]
    points = sum(int(leg['point'] * 2) for leg in legs)
    margin = sum(int(leg['margin']) for leg in legs)
    positions = [('early', 0, 23), ('middle', 24, 48), ('late', 49, 64)]
    diagnostics = {}
    for name, low, high in positions:
        diagnostics[name] = {
            role: depth.depth_stats(
                [
                    move
                    for leg in legs
                    for move in leg['moves']
                    if move['role'] == role and low <= 64 - move['empty_count'] <= high
                ]
            )
            for role in ('A', 'B')
        }
    raw['position_phase_diagnostics'] = diagnostics
    metrics = cast(dict[str, object], json.loads(json.dumps(raw, allow_nan=False)))
    return {
        'games': len(legs),
        'points_twice': points,
        'margin_sum': margin,
        'safe': True,
        'metrics': metrics,
        'evidence_sha256': digest([row['report_sha256'] for row in rows]),
    }


class Environment:
    """Depthと同じCPU・AC・スタンバイ監視をペア境界で再利用する。"""

    def __init__(self, assets: Path, output: Path, name: str = 'manual-b') -> None:
        base = legacy(assets)
        self.module = importlib.import_module('depth_environment', base.__name__)
        self.output = output
        self.name = name
        self.guard = None

    @contextmanager
    def hold(self) -> Iterator[None]:
        """試験中の一時的なスリープ抑止。OSの永続設定は触れない。"""
        with patch.object(self.module, 'OUT', self.output), self.module.sleep_hold():
            self.guard = self.module.Guard(self.name)
            yield

    def boundary(self, label: str) -> float:
        """次の対局群に進む前の観測と待機の実時間を返す。"""
        if self.guard is None:
            raise ValueError('environment hold was not entered')
        started = perf_counter()
        self.guard.boundary(label)
        return perf_counter() - started
