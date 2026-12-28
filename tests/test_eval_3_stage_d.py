"""Eval-3 Stage D の対局ランナーと環境境界記録の回帰検証。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness import referee
from tools import eval_3_stage_d as stage_d
from tools import experiment_environment as env


class _FakePlayer:
    """標準入出力を使わず、同一プロセス内で通常プロトコル対局を再現する。"""

    def __init__(
        self,
        script: Path,
        *,
        seed: int,
        startup_timeout: float,
        command_timeout: float,
        genmove_timeout: float,
    ) -> None:
        self.rows: tuple[str, ...] = referee.INITIAL_ROWS
        self.commands: list[dict[str, Any]] = []
        self.aborted = False

    def command(self, command: str) -> list[str]:
        self.commands.append({'command': command, 'seconds': 0.001, 'phase': None})
        parts = command.split()
        if parts[0] == 'play':
            color = parts[1]
            move = (int(parts[2]), int(parts[3]))
            self.rows = referee.apply_move(self.rows, color, move)
            return ['OK']
        if parts[0] == 'genmove':
            color = parts[1]
            possible = sorted(referee.legal_moves(self.rows, color))
            if not possible:
                return ['NG']
            move = possible[0]
            self.rows = referee.apply_move(self.rows, color, move)
            return [f'{move[0]} {move[1]}']
        if parts[0] == 'showboard':
            return list(self.rows)
        if parts[0] == 'result':
            return [referee.result(self.rows)]
        raise AssertionError(f'unexpected command: {command}')

    def finish(self) -> None:
        return None

    def abort(self) -> None:
        self.aborted = True

    def evidence(self) -> dict[str, int]:
        return {'exit_code': 0}


def _sample(power: env.Power, median: float, idle: tuple[int, int]) -> env._Sample:
    """OS の電源状態に依存しない境界サンプルを作る。"""
    return {
        'time': '2026-12-27T00:00:00+00:00',
        'power': power,
        'power_before_cpu': power,
        'cpu_samples_ns': [int(median)] * 5,
        'cpu_median_ns': median,
        'idle_ticks': idle,
        'memory': None,
        'process_cpu': {'status': 'ok', 'processes': []},
        'events': [],
        'event_error': None,
    }


def test_play_one_game_records_complete_environment_boundaries(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """開始・手番・終局の境界通知が呼ばれ、incomplete_pair にならない。"""
    entries, _selection_hash = stage_d._load_openings()
    case = entries[0]
    monkeypatch.setattr(stage_d, 'Player', _FakePlayer)
    ac = env._decode_power(1, 1, 80, 0)
    readings = iter([(10, 100), (20, 200)])
    monkeypatch.setattr(env, '_sample', lambda: _sample(ac, 100, next(readings)))
    monkeypatch.setattr(env, 'read_power', lambda: ac)
    attempt = tmp_path / 'attempt'
    attempt.mkdir()
    with env.observe_pair(attempt, env.PowerPolicy(require_ac=True)):
        for leg in (0, 1):
            step_paths = {
                'A': attempt / f'step_leg{leg}_A.jsonl',
                'B': attempt / f'step_leg{leg}_B.jsonl',
            }
            peak_paths = {
                'A': attempt / f'peak_leg{leg}_A.json',
                'B': attempt / f'peak_leg{leg}_B.json',
            }
            game = stage_d._play_one_game(
                Path('a.py'),
                Path('b.py'),
                leg=leg,
                case=case,
                pair_id='00-p00',
                seeds={'A': 1, 'B': 2},
                step_paths=step_paths,
                peak_paths=peak_paths,
            )
            assert game['game_status'] == 'complete'
            assert game['protocol_status'] == 'verified'

    record = json.loads((attempt / 'environment.json').read_bytes())
    assert record['blockers'] == []
    assert [point['leg'] for point in record['observations'] if point['point'] == 'end'] == [
        0,
        1,
    ]
    assert record['observations'][0]['point'] == 'start'
