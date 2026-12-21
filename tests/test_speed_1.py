"""Speed-1の局面制約、条件対応、実通信、原証拠を検証する。"""

import cProfile
import json
from pathlib import Path

import pytest

from harness import referee
from tools import speed_1, speed_1_micro, speed_1_summary, speed_1_worker, tt_3


def test_registration_uses_development_and_balanced_pairs() -> None:
    """すべての開発局面を毎反復で比較し、先行条件を両方に割り当てる。"""
    plan, positions = speed_1._load()
    pairs = list(speed_1._schedule(list(positions), 3))
    for key, position in positions.items():
        rows = tuple(position['board'])
        turn = position['to_move']
        assert len(referee.legal_moves(rows, turn)) > 0 or key == 'SQ-075'
        assert [label for _, case, label in pairs if case == key].count('A') == 3
    assert [label for _, _, label in pairs[::2]].count('A') == 11
    common = plan['tt_common']
    for label, candidate in [('A', tt_3._s0()), ('B', tt_3._s4())]:
        for key, value in {**common, **plan['conditions'][label]}.items():
            assert candidate[key] == value


def test_registration_agents_snapshot_guards_live_file(tmp_path: Path) -> None:
    """登録時のAGENTS.mdはスナップショットで照合し、live変更は実行入口で拒否する。"""
    plan, _ = speed_1._load()
    snapshot = speed_1._REGISTRATION_AGENTS.read_bytes()
    assert plan['agents_sha256'] == speed_1._hash(speed_1._REGISTRATION_AGENTS)
    live = tmp_path / 'AGENTS.md'
    live.write_bytes(snapshot)
    speed_1._assert_registered_agents(plan, live)
    live.write_bytes(snapshot + b'\n')
    with pytest.raises(ValueError, match='agents_mismatch'):
        speed_1._assert_registered_agents(plan, live)


@pytest.mark.parametrize('budget', ['fixed6.5', 'time6.5', 'time9.0'])
def test_policy_matches_tt3(budget: str) -> None:
    """6.5秒と9秒の停止・新規反復余裕をTT-3から変えない。"""
    assert speed_1_worker._policy(budget) == tt_3._policy_for(budget)


@pytest.mark.parametrize('case', ['SQ-081', 'SQ-075'])
def test_protocol_uses_real_board_and_omits_pass_genmove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """着手は外部受信し、パス局面では対局仕様どおり生成コマンドを送らない。"""
    plan, positions = speed_1._load()
    position = positions[case]
    request = tmp_path / 'trial.json'
    speed_1._write(
        request,
        dict(
            rows=position['board'],
            turn=position['to_move'],
            budget='time6.5',
            mode='protocol',
            tt={**plan['tt_common'], **plan['conditions']['B']},
        ),
    )
    monkeypatch.setenv('RANGER_SPEED_REQUEST', str(request))
    receipt = speed_1._protocol_trial(tuple(position['board']), position['to_move'])
    child = json.loads(request.with_suffix('.result.json').read_text(encoding='utf-8'))
    assert child['entry_ns'] <= child['imported_ns'] <= child['ready_ns']
    names = [record['command'][0] for record in child['commands']]
    assert 'play' in names
    assert ('genmove' in names) == (case == 'SQ-081')
    assert bool(child['search']) == (case == 'SQ-081')
    assert receipt['exit_code'] == 0


def test_evidence_cannot_be_overwritten(tmp_path: Path) -> None:
    """中断・再試行の証拠を同名の結果で失わない。"""
    path = tmp_path / 'receipt.json'
    speed_1._write(path, {'first': True})
    with pytest.raises(FileExistsError):
        speed_1._write(path, {'first': False})
    assert json.loads(path.read_text(encoding='utf-8')) == {'first': True}


def test_profile_keeps_exclusive_and_caller_data(tmp_path: Path) -> None:
    """プロファイルから自己時間と呼び出し元を再計算できる。"""

    def legal_mask() -> int:
        """呼び出し元照合用の関数。"""
        return 1

    profile = cProfile.Profile()
    profile.runcall(legal_mask)
    path = tmp_path / 'sample.pstats'
    profile.dump_stats(str(path))
    result = speed_1_summary._profile([path])
    assert sum(row['self_s'] for row in result['routines']) == pytest.approx(result['total_s'])
    assert any(
        row['function'].endswith(':legal_mask') and row['calls'] == 1 for row in result['routines']
    )


def test_micro_requires_identical_results() -> None:
    """違う計算結果を速度比較に入れない。"""
    with pytest.raises(ValueError, match='micro_result_mismatch'):
        speed_1_micro._measure({'one': lambda: 1, 'two': lambda: 2}, 1)
