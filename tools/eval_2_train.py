"""Eval-2の候補手データを疎特徴へ符号化し、Ridge・順位混合学習と評価を行う。"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from time import perf_counter
from typing import Literal, cast

import numpy as np
from numpy.typing import NDArray

from reversi_player.eval_2_features import FeatureSpec, SparseRow
from reversi_player.eval_2_model import Eval2Model
from reversi_player.eval_2_patterns import INITIAL_PATTERNS
from tools.eval_2_actions import encode_actions
from tools.eval_2_data import CandidatePosition, read_candidates
from tools.eval_2_optimize import Fit, SparseData, fit, predict, prepare
from tools.eval_2_rank import (
    JointFit,
    Preferences,
    fit_joint,
    preference_gradient,
    prepare_preferences,
)

_F64 = NDArray[np.float64]
_MAX_QUANTIZED_WEIGHT = 2**31 - 1


@dataclass(frozen=True)
class TrainingRows:
    """候補手ごとの疎行、固定項、教師値と親局面単位の順位グループ。"""

    rows: tuple[SparseRow, ...]
    offsets: tuple[float, ...]
    targets: tuple[int, ...]
    groups: tuple[tuple[tuple[SparseRow, ...], tuple[int, ...], tuple[float, ...]], ...]
    positions: int

    def sparse(self, width: int) -> SparseData:
        """全候補手を1つの回帰データへ変換する。"""
        return prepare(self.rows, self.targets, width, offsets=self.offsets)

    def preferences(self, width: int, max_pairs: int) -> Preferences:
        """親局面ごとの順位グループから厳密な対の学習データを作る。"""
        groups = tuple((rows, scores) for rows, scores, _ in self.groups)
        offsets = tuple(fixed for _, _, fixed in self.groups)
        return prepare_preferences(groups, width, max_pairs=max_pairs, offsets=offsets)


def collect_rows(positions: Sequence[CandidatePosition], spec: FeatureSpec) -> TrainingRows:
    """rank順の教師候補手を、着手後の子局面から得た親視点の疎行へ変換する。"""
    if not isinstance(spec, FeatureSpec):
        raise ValueError('invalid_feature_spec')
    rows: list[SparseRow] = []
    offsets: list[float] = []
    targets: list[int] = []
    groups: list[tuple[tuple[SparseRow, ...], tuple[int, ...], tuple[float, ...]]] = []
    for item in positions:
        board = item.example.board
        actions = encode_actions(board, 'B', spec)
        scores = {move: value for move, value in item.candidates}
        if len(scores) != len(item.candidates) or not actions:
            raise ValueError('invalid_candidate_actions')
        action_moves = {action.move for action in actions}
        if action_moves != set(scores):
            raise ValueError('teacher_legal_mismatch')
        group_rows: list[SparseRow] = []
        group_scores: list[int] = []
        group_offsets: list[float] = []
        for action in actions:
            target = scores[action.move]
            if type(target) is not int or not -64 <= target <= 64:
                raise ValueError('invalid_teacher_value')
            rows.append(action.row)
            offsets.append(action.offset)
            targets.append(target)
            group_rows.append(action.row)
            group_scores.append(target)
            group_offsets.append(action.offset)
        if not group_rows:
            raise ValueError('empty_candidate_group')
        groups.append((tuple(group_rows), tuple(group_scores), tuple(group_offsets)))
    if not rows:
        raise ValueError('empty_training_rows')
    return TrainingRows(tuple(rows), tuple(offsets), tuple(targets), tuple(groups), len(groups))


def quantize_weights(weights: _F64 | Sequence[float], scale: int) -> tuple[int, ...]:
    """浮動小数係数を指定倍率の整数へ丸め、範囲と有限性を検証する。"""
    if type(scale) is not int or not 1 <= scale <= 2**20:
        raise ValueError('invalid_quantization_scale')
    values: list[int] = []
    for value in weights:
        if isinstance(value, bool) or not isinstance(value, (int, float, np.floating)):
            raise ValueError('invalid_quantization_weight')
        numeric = float(value)
        if not isfinite(numeric):
            raise ValueError('invalid_quantization_weight')
        scaled = numeric * scale
        quantized = int(np.floor(scaled + 0.5)) if scaled >= 0 else int(np.ceil(scaled - 0.5))
        if abs(quantized) > _MAX_QUANTIZED_WEIGHT:
            raise ValueError('quantized_weight_overflow')
        if abs(quantized / scale - numeric) > 0.5 / scale + 1e-12:
            raise ValueError('quantization_error')
        values.append(quantized)
    return tuple(values)


def average_ranks(values: _F64) -> _F64:
    """同値を平均順位へ変換する。"""
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    return np.asarray((np.cumsum(counts) - (counts + 1) / 2)[inverse], dtype=np.float64)


def _spearman(left: _F64, right: _F64) -> float | None:
    """同値に平均順位を用いた順位相関を返す。片方が定数ならNone。"""
    left_rank = average_ranks(left)
    right_rank = average_ranks(right)
    if np.std(left_rank) == 0 or np.std(right_rank) == 0:
        return None
    return float(np.corrcoef(left_rank, right_rank)[0, 1])


def evaluate_rows(
    data: SparseData,
    weights: _F64,
    positions: Sequence[tuple[int, int]],
) -> dict[str, float | int | None]:
    """候補手予測のRMSE・MAE・順位相関と親局面ごとのregretを集計する。"""
    prediction = predict(data, weights)
    error = prediction - data.target
    rmse = float(np.sqrt(np.mean(error**2)))
    mae = float(np.mean(np.abs(error)))
    position_correlations: list[float] = []
    regrets: list[float] = []
    parent_errors: list[float] = []
    top1 = 0
    optimal_top1 = 0
    for start, end in positions:
        if not 0 <= start < end <= len(prediction):
            raise ValueError('invalid_position_slice')
        scores = data.target[start:end]
        predicted = prediction[start:end]
        correlation = _spearman(scores, predicted)
        if correlation is not None:
            position_correlations.append(correlation)
        best = float(np.max(scores))
        selected = int(np.argmax(predicted))
        regrets.append(best - float(scores[selected]))
        parent_errors.append(float(predicted[int(np.argmax(scores))]) - best)
        top1 += 1
        optimal_top1 += int(scores[selected] == best)
    return {
        'rmse': rmse,
        'mae': mae,
        'parent_rmse': float(np.sqrt(np.mean(np.square(parent_errors)))),
        'parent_mae': float(np.mean(np.abs(parent_errors))),
        'spearman': _spearman(data.target, prediction),
        'position_spearman': (
            float(np.mean(position_correlations)) if position_correlations else None
        ),
        'regret': float(np.mean(regrets)),
        'positions': len(regrets),
        'top1_accuracy': (optimal_top1 / top1) if top1 else None,
    }


def group_slices(positions: Sequence[CandidatePosition]) -> tuple[tuple[int, int], ...]:
    """各親局面の候補手数から、連結した候補手行の開始・終了位置を返す。"""
    result: list[tuple[int, int]] = []
    start = 0
    for item in positions:
        end = start + len(item.candidates)
        result.append((start, end))
        start = end
    return tuple(result)


def selection_sha256(positions: Sequence[CandidatePosition]) -> str:
    """選択した局面ID列の順序付きSHA-256を返す。"""
    digest = hashlib.sha256()
    for item in positions:
        digest.update(item.example.position_id.encode('ascii'))
        digest.update(b'\n')
    return digest.hexdigest()


def parse_anchors(text: str) -> tuple[int, ...]:
    """カンマ区切りの段階anchorを検証して整数列へ変換する。"""
    parts = text.split(',')
    values: list[int] = []
    for part in parts:
        if not part or not part.isascii() or not part.isdigit():
            raise ValueError('invalid_phase_anchors')
        values.append(int(part))
    anchors = tuple(values)
    if (
        not anchors
        or any(not 0 <= anchor <= 64 for anchor in anchors)
        or any(left >= right for left, right in zip(anchors, anchors[1:]))
    ):
        raise ValueError('invalid_phase_anchors')
    return anchors


@dataclass(frozen=True)
class RegressionResult:
    """Ridge学習の選択結果とvalidation指標・量子化モデル。"""

    fit: Fit
    metrics: dict[str, float | int | None]
    model: Eval2Model
    quantization_error: float


def fit_regression(
    train_positions: Sequence[CandidatePosition],
    validation_positions: Sequence[CandidatePosition],
    spec: FeatureSpec,
    *,
    alpha: float,
    rate: float,
    epochs: int,
    patience: int,
    min_delta: float,
    scale: int,
    momentum: float = 0.0,
) -> RegressionResult:
    """Ridge回帰を学習し、validation RMSE最小の重みを固定小数点モデルへ変換する。"""
    started = perf_counter()
    train_rows = collect_rows(train_positions, spec)
    validation_rows = collect_rows(validation_positions, spec)
    train_data = train_rows.sparse(spec.width)
    validation_data = validation_rows.sparse(spec.width)
    result = fit(
        train_data,
        validation_data,
        alpha=alpha,
        rate=rate,
        epochs=epochs,
        patience=patience,
        min_delta=min_delta,
        momentum=momentum,
    )
    quantized = quantize_weights(result.weights, scale)
    model = Eval2Model(spec, quantized, scale)
    quantized_weights = np.asarray(quantized, dtype=np.float64) / scale
    metrics = evaluate_rows(validation_data, quantized_weights, group_slices(validation_positions))
    metrics['fit_seconds'] = perf_counter() - started
    quantization_error = float(np.max(np.abs(quantized_weights - result.weights)))
    return RegressionResult(result, metrics, model, quantization_error)


@dataclass(frozen=True)
class RankResult:
    """順位混合学習の選択結果とvalidation指標・量子化モデル。"""

    fit: JointFit
    metrics: dict[str, float | int | None]
    model: Eval2Model
    quantization_error: float


def fit_rank(
    train_positions: Sequence[CandidatePosition],
    validation_positions: Sequence[CandidatePosition],
    spec: FeatureSpec,
    *,
    alpha: float,
    mix: float,
    temperature: float,
    rate: float,
    epochs: int,
    patience: int,
    min_delta: float,
    selection_metric: str,
    max_pairs: int,
    scale: int,
    momentum: float = 0.0,
) -> RankResult:
    """回帰・順位混合を学習し、validationの指定指標で選んだ重みを量子化する。"""
    started = perf_counter()
    train_rows = collect_rows(train_positions, spec)
    validation_rows = collect_rows(validation_positions, spec)
    train_data = train_rows.sparse(spec.width)
    validation_data = validation_rows.sparse(spec.width)
    train_preferences = train_rows.preferences(spec.width, max_pairs)
    validation_preferences = validation_rows.preferences(spec.width, max_pairs)
    result = fit_joint(
        train_data,
        train_preferences,
        validation_data,
        validation_preferences,
        alpha=alpha,
        mix=mix,
        temperature=temperature,
        rate=rate,
        epochs=epochs,
        patience=patience,
        min_delta=min_delta,
        selection_metric=selection_metric,
        momentum=momentum,
    )
    quantized = quantize_weights(result.weights, scale)
    model = Eval2Model(spec, quantized, scale)
    quantized_weights = np.asarray(quantized, dtype=np.float64) / scale
    metrics = evaluate_rows(validation_data, quantized_weights, group_slices(validation_positions))
    rank_loss, _ = preference_gradient(validation_preferences, quantized_weights, temperature)
    metrics['rank_loss'] = rank_loss
    metrics['fit_seconds'] = perf_counter() - started
    quantization_error = float(np.max(np.abs(quantized_weights - result.weights)))
    return RankResult(result, metrics, model, quantization_error)


def _file_sha256(path: Path) -> str:
    """入力ファイルの実bytes SHA-256を返す。"""
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict[str, object]) -> None:
    """上書きせずに整形JSONを保存する。"""
    with path.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write('\n')


def _main() -> None:
    """開発用CLI: 少数件を読み、指定した回帰・順位学習とvalidation評価を実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('database_sha256')
    parser.add_argument('output', type=Path)
    parser.add_argument('--train-count', type=int, default=64)
    parser.add_argument('--validation-count', type=int, default=16)
    parser.add_argument('--mode', choices=('linear', 'step'), default='linear')
    parser.add_argument('--anchors', default='4,60')
    parser.add_argument('--objective', choices=('regression', 'joint'), default='regression')
    parser.add_argument('--mix', type=float, default=0.5)
    parser.add_argument('--temperature', type=float, default=2.0)
    parser.add_argument('--selection-metric', choices=('rmse', 'rank_loss'), default='rmse')
    parser.add_argument('--max-pairs', type=int, default=1000000)
    parser.add_argument('--alpha', type=float, default=0.1)
    parser.add_argument('--rate', type=float, default=0.1)
    parser.add_argument('--epochs', type=int, default=20)
    parser.add_argument('--patience', type=int, default=5)
    parser.add_argument('--min-delta', type=float, default=0.0001)
    parser.add_argument('--momentum', type=float, default=0.0)
    parser.add_argument('--scale', type=int, default=100000)
    parser.add_argument('--protected-game', action='append', default=[])
    parser.add_argument('--source-fingerprint')
    options = parser.parse_args()
    if options.output.exists():
        raise FileExistsError(options.output)
    started = perf_counter()
    protected = frozenset(str(game) for game in options.protected_game)
    train, train_excluded = read_candidates(
        options.database, options.database_sha256, protected, 'train', options.train_count
    )
    validation, validation_excluded = read_candidates(
        options.database,
        options.database_sha256,
        protected,
        'validation',
        options.validation_count,
    )
    anchors = parse_anchors(options.anchors)
    spec = FeatureSpec(INITIAL_PATTERNS, anchors, cast(Literal['step', 'linear'], options.mode))
    objective = str(options.objective)
    if objective == 'regression':
        regression = fit_regression(
            train,
            validation,
            spec,
            alpha=options.alpha,
            rate=options.rate,
            epochs=options.epochs,
            patience=options.patience,
            min_delta=options.min_delta,
            scale=options.scale,
            momentum=options.momentum,
        )
        result: RegressionResult | RankResult = regression
    else:
        result = fit_rank(
            train,
            validation,
            spec,
            alpha=options.alpha,
            mix=options.mix,
            temperature=options.temperature,
            rate=options.rate,
            epochs=options.epochs,
            patience=options.patience,
            min_delta=options.min_delta,
            selection_metric=options.selection_metric,
            max_pairs=options.max_pairs,
            scale=options.scale,
            momentum=options.momentum,
        )
    model_path = options.output.with_suffix('.model.json')
    model_payload = result.model.to_dict()
    _write_json(model_path, model_payload)
    payload: dict[str, object] = {
        'experiment': 'development-cli',
        'database_sha256': options.database_sha256,
        'source_fingerprint': options.source_fingerprint,
        'train_positions': len(train),
        'validation_positions': len(validation),
        'train_games': len({item.example.game for item in train}),
        'validation_games': len({item.example.game for item in validation}),
        'train_selection_sha256': selection_sha256(train),
        'validation_selection_sha256': selection_sha256(validation),
        'excluded': {'train': train_excluded, 'validation': validation_excluded},
        'protected_games': sorted(protected),
        'feature': {
            'patterns': [pattern.name for pattern in spec.patterns],
            'anchors': list(spec.anchors),
            'mode': spec.mode,
            'phase_width': spec.phase_width,
            'width': spec.width,
        },
        'parameters': {
            'objective': objective,
            'mix': options.mix if objective == 'joint' else None,
            'temperature': options.temperature if objective == 'joint' else None,
            'selection_metric': options.selection_metric if objective == 'joint' else 'rmse',
            'max_pairs': options.max_pairs if objective == 'joint' else None,
            'alpha': options.alpha,
            'rate': options.rate,
            'epochs': options.epochs,
            'patience': options.patience,
            'min_delta': options.min_delta,
            'momentum': options.momentum,
            'scale': options.scale,
        },
        'best_epoch': result.fit.best_epoch,
        'stop_reason': result.fit.stop_reason,
        'history': [list(row) for row in result.fit.history],
        'metrics': result.metrics,
        'quantization_error': result.quantization_error,
        'model_file': model_path.name,
        'model_sha256': _file_sha256(model_path),
        'elapsed_seconds': perf_counter() - started,
    }
    _write_json(options.output, payload)


if __name__ == '__main__':
    _main()
