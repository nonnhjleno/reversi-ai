"""Eval-2の候補手符号化、学習結果の評価、量子化モデルを検証する。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from harness import referee
from reversi_player.bitboard import BitPosition
from reversi_player.eval_2_features import FeatureSpec
from reversi_player.eval_2_model import Eval2Model
from reversi_player.eval_2_patterns import INITIAL_PATTERNS, compile_patterns
from tools.eval_2_actions import encode_actions
from tools.eval_2_data import CandidatePosition, Example
from tools.eval_2_optimize import prepare
from tools.eval_2_train import (
    collect_rows,
    evaluate_rows,
    fit_rank,
    fit_regression,
    group_slices,
    parse_anchors,
    quantize_weights,
    selection_sha256,
)


def _positions() -> list[CandidatePosition]:
    board = BitPosition.from_rows(referee.INITIAL_ROWS)
    spec = FeatureSpec(INITIAL_PATTERNS, (4, 60), 'linear')
    actions = encode_actions(board, 'B', spec)
    values = (3, 1, 2, 0)
    ordered = sorted(zip(actions, values, strict=True), key=lambda item: -item[1])
    candidates = tuple((action.move, value) for action, value in ordered)
    return [CandidatePosition(Example('position-a', '0' * 64, 1, board, 0), candidates)]


def test_collect_rows_preserves_action_order_targets_and_group() -> None:
    positions = _positions()
    spec = FeatureSpec(INITIAL_PATTERNS, (4, 60), 'linear')
    collected = collect_rows(positions, spec)
    board = positions[0].example.board
    actions = encode_actions(board, 'B', spec)
    scores = dict(positions[0].candidates)
    assert collected.positions == 1
    assert collected.rows == tuple(action.row for action in actions)
    assert collected.offsets == tuple(action.offset for action in actions)
    assert collected.targets == tuple(scores[action.move] for action in actions)
    assert len(collected.groups) == 1
    group_rows, group_scores, group_offsets = collected.groups[0]
    assert group_rows == collected.rows
    assert group_scores == collected.targets
    assert group_offsets == collected.offsets
    assert group_slices(positions) == ((0, len(actions)),)


def test_collect_rows_rejects_missing_extra_or_duplicate_teacher_moves() -> None:
    spec = FeatureSpec(INITIAL_PATTERNS, (4,), 'step')
    original = _positions()[0]
    missing = CandidatePosition(original.example, original.candidates[:-1])
    with pytest.raises(ValueError, match='teacher_legal_mismatch'):
        collect_rows([missing], spec)
    extra = CandidatePosition(original.example, (*original.candidates, ((7, 7), 0)))
    with pytest.raises(ValueError, match='teacher_legal_mismatch'):
        collect_rows([extra], spec)
    duplicate = CandidatePosition(
        original.example,
        (
            original.candidates[0],
            original.candidates[0],
            *original.candidates[2:],
        ),
    )
    with pytest.raises(ValueError, match='invalid_candidate_actions'):
        collect_rows([duplicate], spec)


def test_collect_rows_rejects_empty_or_invalid_inputs() -> None:
    spec = FeatureSpec(INITIAL_PATTERNS, (4,), 'step')
    with pytest.raises(ValueError, match='empty_training_rows'):
        collect_rows([], spec)
    with pytest.raises(ValueError, match='invalid_feature_spec'):
        collect_rows(_positions(), None)  # type: ignore[arg-type]


def test_quantize_weights_rounds_and_detects_overflow_or_invalid() -> None:
    assert quantize_weights([0.0, 1.23456, -1.23456], 100000) == (0, 123456, -123456)
    assert quantize_weights(np.array([0.5, -0.5], dtype=np.float64), 1) == (1, -1)
    with pytest.raises(ValueError, match='invalid_quantization_scale'):
        quantize_weights([1.0], 0)
    with pytest.raises(ValueError, match='invalid_quantization_weight'):
        quantize_weights([math.nan], 100)
    with pytest.raises(ValueError, match='quantized_weight_overflow'):
        quantize_weights([float(2**31)], 1)


def test_evaluate_rows_reports_error_correlation_and_regret() -> None:
    rows = (((0, 1.0),), ((1, 1.0),), ((0, 1.0),), ((1, 1.0),))
    data = prepare(rows, (4.0, 2.0, 3.0, 1.0), 3)
    metrics = evaluate_rows(data, np.array([1.0, 0.0, 0.0]), ((0, 2), (2, 4)))
    assert metrics['rmse'] == pytest.approx(math.sqrt(4.5))
    assert metrics['mae'] == pytest.approx(2.0)
    assert metrics['parent_rmse'] == pytest.approx(math.sqrt(6.5))
    assert metrics['parent_mae'] == pytest.approx(2.5)
    assert metrics['regret'] == pytest.approx(0.0)
    assert metrics['top1_accuracy'] == pytest.approx(1.0)
    assert metrics['spearman'] == pytest.approx(0.8944271909999159)
    assert metrics['position_spearman'] == pytest.approx(1.0)


def test_evaluate_rows_uses_fixed_offsets_and_handles_constant_truth() -> None:
    rows = ((), ())
    data = prepare(rows, (5.0, 5.0), 2, offsets=(5.0, 4.0))
    metrics = evaluate_rows(data, np.zeros(2), ((0, 2),))
    assert metrics['rmse'] == pytest.approx(math.sqrt(0.5))
    assert metrics['parent_rmse'] == pytest.approx(0.0)
    assert metrics['parent_mae'] == pytest.approx(0.0)
    assert metrics['regret'] == pytest.approx(0.0)
    assert metrics['spearman'] is None
    assert metrics['position_spearman'] is None


def test_selection_digest_is_order_sensitive_and_anchors_are_validated() -> None:
    positions = _positions()
    digest = selection_sha256(positions)
    assert len(digest) == 64
    assert digest != selection_sha256([])
    original = positions[0]
    second = CandidatePosition(
        Example('position-b', '0' * 64, 2, original.example.board, 0),
        original.candidates,
    )
    assert selection_sha256([original, second]) != selection_sha256([second, original])
    assert parse_anchors('4,60') == (4, 60)
    assert parse_anchors('0') == (0,)
    for invalid in ('', '4,4', '60,4', '-1', '65', 'a,b', '4,', ' 4,60'):
        with pytest.raises(ValueError, match='invalid_phase_anchors'):
            parse_anchors(invalid)


def _small_spec() -> FeatureSpec:
    pattern = compile_patterns((('line4', tuple((x, 0) for x in range(4))),))
    return FeatureSpec(pattern, (4, 60), 'linear')


def test_fit_regression_and_rank_return_quantized_models() -> None:
    spec = _small_spec()
    positions = _positions()
    regression = fit_regression(
        positions,
        positions,
        spec,
        alpha=0.1,
        rate=0.05,
        epochs=3,
        patience=2,
        min_delta=0.0001,
        scale=100000,
    )
    assert isinstance(regression.model, Eval2Model)
    assert len(regression.model.weights) == spec.width
    assert regression.fit.best_epoch >= 0
    assert set(regression.metrics) >= {
        'rmse',
        'mae',
        'parent_rmse',
        'parent_mae',
        'spearman',
        'position_spearman',
        'regret',
        'positions',
        'top1_accuracy',
    }
    assert regression.quantization_error <= 0.5 / 100000 + 1e-12

    ranked = fit_rank(
        positions,
        positions,
        spec,
        alpha=0.1,
        mix=0.5,
        temperature=2.0,
        rate=0.05,
        epochs=3,
        patience=2,
        min_delta=0.0001,
        selection_metric='rmse',
        max_pairs=100,
        scale=100000,
    )
    assert isinstance(ranked.model, Eval2Model)
    assert ranked.fit.best_epoch >= 0
    assert ranked.metrics['rank_loss'] is not None
    assert ranked.metrics['rank_loss'] >= 0.0
