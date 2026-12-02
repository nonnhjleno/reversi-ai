"""Phase 11のデータ・形式・探索境界を学習依存なしで検証する。"""

from __future__ import annotations

from hashlib import sha256
import math
import os
from pathlib import Path
import subprocess
import sys

import pytest

from harness import referee
from reversi_player import (
    ai_engine,
    bitboard,
    manual_evaluation,
    nn_evaluation,
    reversi,
    timed_search,
)
from tools import phase11_data


def _model_values() -> list[float]:
    """重みの配置を誤ると値が変わる1本の経路を作る。"""
    values = []
    for n, m in zip(nn_evaluation.LAYERS, nn_evaluation.LAYERS[1:]):
        weights = [0.0] * (n * m)
        weights[0] = 0.5 if not values else 1.0
        values.extend(weights)
        values.extend([0.0] * m)
    return values


def _fixture(tmp_path: Path, kind: int, values: list[float]) -> tuple[Path, str]:
    """推論形式の試験用ファイルを保存する。"""
    path = tmp_path / 'model.r11'
    raw = nn_evaluation.encode_parameters(kind, values)
    path.write_bytes(raw)
    return path, sha256(raw).hexdigest()


def test_phase11_d4_and_parser_agree_with_coordinates() -> None:
    """一石の全座標と独立座標式を突き合わせる。"""
    for square in range(64):
        x, y = square % 8, square // 8
        expected = {
            1 << (8 * b + a) for i, j in ((x, y), (y, x)) for a in (i, 7 - i) for b in (j, 7 - j)
        }
        assert set(phase11_data.symmetries(1 << square)) == expected
    raw = b'X' + b'-' * 25 + b'XOX' + b'-' * 34 + b'O'
    a, b, score = phase11_data.parse_position(raw + b' -17')
    assert (a, b, score) == (1 | (1 << 26) | (1 << 28), (1 << 27) | (1 << 63), -17)
    assert phase11_data.RECORD.unpack(phase11_data.RECORD.pack(a, b, score / 64)) == (
        a,
        b,
        -17 / 64,
    )
    key = phase11_data.canonical(a, b)
    assert all(
        phase11_data.canonical(x, y) == key
        for x, y in zip(phase11_data.symmetries(a), phase11_data.symmetries(b))
    )


@pytest.mark.parametrize('source', [b'bad', b'X' * 64 + b' -65', b'?' * 64 + b' 0'])
def test_phase11_rejects_invalid_teacher_rows(source: bytes) -> None:
    """破損した盤面や教師をサイレントに受け入れない。"""
    with pytest.raises(ValueError):
        phase11_data.parse_position(source)


def test_phase11_reference_sparse_and_binary_model(tmp_path: Path) -> None:
    """密入力・疎入力・探索側出力の既知値を照合する。"""
    values = _model_values()
    path, digest = _fixture(tmp_path, nn_evaluation.NN, values)
    kind, saved = nn_evaluation.load_parameters(path, digest)
    assert kind == nn_evaluation.NN
    assert saved == tuple(values)
    model = nn_evaluation.NeuralEvaluator.from_values(saved)
    assert model.dense(nn_evaluation.planes(1, 1 << 63)) == 0.5
    assert model.sparse(nn_evaluation.active_planes(1, 1 << 63)) == 0.5
    evaluate = nn_evaluation.load_evaluator(path, digest)
    assert evaluate(bitboard.BitPosition(1, 1 << 63), 'B') == 0.5
    assert evaluate(bitboard.BitPosition(1 << 63, 1), 'W') == -0.5
    assert nn_evaluation.black_value(16, 'B') == 1
    assert nn_evaluation.black_value(-16, 'W') == 1
    with pytest.raises(ValueError, match='nonfinite'):
        nn_evaluation.black_value(math.nan, 'B')
    with pytest.raises(ValueError, match='model_sha256'):
        nn_evaluation.load_parameters(path, '0' * 64)
    corrupted = bytearray(path.read_bytes())
    corrupted[-1] ^= 1
    path.write_bytes(corrupted)
    with pytest.raises(ValueError, match='model_header'):
        nn_evaluation.load_parameters(path)


def test_phase11_ridge_intercept_is_mover_relative(tmp_path: Path) -> None:
    """手番の切片と黒視点への変換を独立に確認する。"""
    path, digest = _fixture(tmp_path, nn_evaluation.RIDGE, [0.0] * 7 + [0.125, 0.25])
    evaluate = nn_evaluation.load_evaluator(path, digest)
    position = bitboard.BitPosition(9, 16)
    assert manual_evaluation.mobility_features(position)[-1] == 1
    assert evaluate(position, 'B') == 0.375
    assert evaluate(position, 'W') == -0.125


@pytest.mark.parametrize('root_color', ['B', 'W'])
def test_phase11_bitboard_minimax_view(tmp_path: Path, root_color: str) -> None:
    """黒視点の葉評価を独立盤面Minimaxと比較する。"""
    path, digest = _fixture(tmp_path, nn_evaluation.RIDGE, [0.0] * 7 + [0.015625, 0.03125])
    evaluate = nn_evaluation.load_evaluator(path, digest)
    rows = referee.INITIAL_ROWS

    def play(board: ai_engine.BoardRows, color: str, move: ai_engine.Move) -> ai_engine.BoardRows:
        """参照盤面の合法着手を適用する。"""
        return referee.apply_move(board, color, move)

    def legal(board: ai_engine.BoardRows, color: str) -> ai_engine.LegalMoves:
        """独立レフェリーの合法手を探索が求める不変形式にそろえる。"""
        return tuple(referee.legal_moves(board, color))

    def leaf(board: ai_engine.BoardRows, turn: str) -> float:
        """このfixtureの石数差+切片を文字盤面から計算する。"""
        black = sum(row.count('B') - row.count('W') for row in board) / 64
        return black + (0.03125 if turn == 'B' else -0.03125)

    expected = ai_engine.search_minimax(rows, root_color, 3, legal, play, leaf_evaluator=leaf)
    result = timed_search.search_iterative(
        rows,
        root_color,
        legal(rows, root_color),
        legal,
        play,
        command_received_ns=0,
        clock=lambda: 0,
        policy=timed_search.load_policy(max_depth=3),
        board_backend='bitboard',
        bitboard_evaluator=evaluate,
    )
    assert result.completed_depth == 3
    assert (result.move, result.value) == (expected.move, expected.value)


def test_phase11_stdin_settings_are_explicit_and_fail_closed(tmp_path: Path) -> None:
    """通常起動と研究起動の標準出力を比較し、破損指定を成功扱いしない。"""
    model, digest = _fixture(tmp_path, nn_evaluation.RIDGE, [0.0] * 9)
    program = Path(reversi.__file__).resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith('REVERSI_')}
    env['PYTHONIOENCODING'] = 'utf-8'
    research = {
        'REVERSI_BOARD_BACKEND': 'bitboard',
        'REVERSI_MAX_DEPTH': '1',
        'REVERSI_PHASE11_MODEL': str(model),
        'REVERSI_PHASE11_MODEL_SHA256': digest,
    }
    args = [sys.executable, '-B', str(program)]
    for custom in ({}, research):
        result = subprocess.run(
            args,
            cwd=tmp_path,
            env={**env, **custom},
            input='name\nquit\n',
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=10,
            check=True,
        )
        assert result.stdout.splitlines()[0] == 'ranger'
        assert result.stderr == ''
    bad = subprocess.run(
        args,
        cwd=tmp_path,
        env={**env, **research, 'REVERSI_PHASE11_MODEL_SHA256': '0' * 64},
        input='name\n',
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=10,
    )
    assert bad.returncode != 0
    assert bad.stdout == ''
    assert 'phase11_model_sha256_mismatch' in bad.stderr


def test_phase11_stratified_sample_is_split_disjoint(tmp_path: Path) -> None:
    """各D4群の所属が固定であり、標本間に交差がないことを検査する。"""
    from collections import Counter

    seed = b'NN-A-test'
    strata = {key: Counter() for key in ('train', 'validation', 'test')}
    entries = set()
    for raw in range(1, 1024):
        a, b = phase11_data.canonical(raw << 17, 1 << 63)
        entries.add((a, b))
    with (tmp_path / 'groups.bin').open('wb') as stream:
        for a, b in sorted(entries):
            count = (a | b).bit_count()
            split = phase11_data._split(phase11_data._rank(seed, a, b))
            strata[split][count] += 1
            stream.write(phase11_data._GROUP.pack(a, b, 2, 8, 40))
    file_info = phase11_data._sample(
        tmp_path, seed, strata, {'train': 20, 'validation': 10, 'test': 10}
    )
    output = {}
    for split in file_info:
        data = (tmp_path / f'{split}.bin').read_bytes()
        assert sha256(data).hexdigest() == file_info[split]['sha256']
        entries = {
            (a, b) for a, b, target in phase11_data.RECORD.iter_unpack(data) if target == 4 / 64
        }
        assert len(entries) == file_info[split]['records']
        assert all(phase11_data._split(phase11_data._rank(seed, a, b)) == split for a, b in entries)
        output[split] = entries
    assert sum(map(len, output.values())) == len(set.union(*output.values())) == 40


def test_phase11_deadline_preserves_existing_safe_move() -> None:
    """第1反復前の期限を超過しても初期盤面の安全な合法手を保持する。"""
    rows = referee.INITIAL_ROWS
    root_moves = reversi.legal_moves_for(rows, 'B')
    ticks = iter([0, 7_000_000_000])
    model = nn_evaluation.NeuralEvaluator.from_values(_model_values())
    result = timed_search.search_iterative(
        rows,
        'B',
        root_moves,
        reversi.legal_moves_for,
        reversi.apply_move,
        command_received_ns=0,
        clock=lambda: next(ticks, 7_000_000_000),
        policy=timed_search.load_policy(max_depth=6),
        board_backend='bitboard',
        bitboard_evaluator=model.black_value,
    )
    assert result.completed_depth == 0 and result.value is None
    assert result.move in root_moves
