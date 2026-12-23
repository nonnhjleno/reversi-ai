"""同一親局面の教師順位から、疎なペア選好損失と勾配を計算する。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite

import numpy as np
from numpy.typing import NDArray

from reversi_player.eval_2_features import SparseRow
from tools.eval_2_optimize import SparseData, objective_gradient, predict, prepare

_F64 = NDArray[np.float64]
PreferenceGroup = tuple[Sequence[SparseRow], Sequence[int]]


@dataclass(frozen=True)
class Preferences:
    """厳密な順位対の特徴差と、親局面ごとに正規化した重み。"""

    data: SparseData
    weights: _F64
    groups: int
    total_groups: int


def _difference(left: SparseRow, right: SparseRow) -> SparseRow:
    """2つの検証済み疎行の差を列順に集約する。"""
    values: dict[int, float] = dict(left)
    for column, value in right:
        values[column] = values.get(column, 0.0) - value
    return tuple(sorted((column, value) for column, value in values.items() if value != 0.0))


def prepare_preferences(
    groups: Sequence[PreferenceGroup],
    width: int,
    *,
    max_pairs: int,
    offsets: Sequence[Sequence[float]] | None = None,
) -> Preferences:
    """同値を除いた全手対を親局面別に等重みで作る。上限超過は失敗する。"""
    if type(width) is not int or width <= 0 or type(max_pairs) is not int or max_pairs <= 0:
        raise ValueError('invalid_preference_config')
    if not groups:
        raise ValueError('empty_preference_groups')
    if offsets is not None and len(offsets) != len(groups):
        raise ValueError('invalid_preference_offsets')
    differences: list[SparseRow] = []
    difference_offsets: list[float] = []
    group_sizes: list[int] = []
    for group_index, (rows, scores) in enumerate(groups):
        if not rows or len(rows) != len(scores):
            raise ValueError('invalid_preference_group')
        if any(type(score) is not int or not -64 <= score <= 64 for score in scores):
            raise ValueError('invalid_preference_score')
        fixed = (0.0,) * len(rows) if offsets is None else offsets[group_index]
        if len(fixed) != len(rows) or any(
            type(value) not in (int, float) or not isfinite(value) or abs(value) > 64
            for value in fixed
        ):
            raise ValueError('invalid_preference_offsets')
        # 打消し合う入力でも不正な列・値を隠さない。
        prepare(rows, (0.0,) * len(rows), width, offsets=fixed)
        before = len(differences)
        for left in range(len(rows)):
            for right in range(left + 1, len(rows)):
                if scores[left] == scores[right]:
                    continue
                if len(differences) >= max_pairs:
                    raise ValueError('preference_pair_limit')
                good, bad = (left, right) if scores[left] > scores[right] else (right, left)
                differences.append(_difference(rows[good], rows[bad]))
                difference_offsets.append(fixed[good] - fixed[bad])
        count = len(differences) - before
        if count:
            group_sizes.append(count)
    if not differences:
        raise ValueError('no_strict_preferences')
    data = prepare(differences, (1.0,) * len(differences), width, offsets=difference_offsets)
    weights = np.asarray(
        [1.0 / (len(group_sizes) * count) for count in group_sizes for _ in range(count)],
        dtype=np.float64,
    )
    return Preferences(data, weights, len(group_sizes), len(groups))


def preference_gradient(
    preferences: Preferences, weights: _F64, temperature: float
) -> tuple[float, _F64]:
    """親局面別平均の対数順位損失と重みに関する勾配を返す。"""
    if type(temperature) not in (int, float) or not isfinite(temperature) or temperature <= 0:
        raise ValueError('invalid_temperature')
    data = preferences.data
    group_weights = preferences.weights
    if (
        group_weights.shape != data.target.shape
        or not np.isfinite(group_weights).all()
        or np.any(group_weights <= 0)
        or not np.isclose(np.sum(group_weights), 1.0, atol=1e-12, rtol=0.0)
    ):
        raise ValueError('invalid_preference_weights')
    with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
        scaled = predict(data, weights) / temperature
    if not np.isfinite(scaled).all():
        raise ValueError('nonfinite_preference_prediction')
    loss = float(np.dot(group_weights, np.logaddexp(0.0, -scaled)))
    derivative = -group_weights * np.exp(-np.logaddexp(0.0, scaled)) / temperature
    gradient = np.bincount(
        data.columns,
        weights=data.values * derivative[data.row_ids],
        minlength=data.width,
    )
    if not isfinite(loss) or not np.isfinite(gradient).all():
        raise ValueError('nonfinite_preference_objective')
    return loss, np.asarray(gradient, dtype=np.float64)


def joint_gradient(
    regression: SparseData,
    preferences: Preferences,
    weights: _F64,
    *,
    alpha: float,
    mix: float,
    temperature: float,
) -> tuple[float, _F64]:
    """石差回帰と順位損失を指定比率で混ぜた目的値・勾配を返す。"""
    if regression.width != preferences.data.width:
        raise ValueError('feature_width_mismatch')
    if type(mix) not in (int, float) or not isfinite(mix) or not 0 <= mix <= 1:
        raise ValueError('invalid_loss_mix')
    regression_loss, regression_gradient = objective_gradient(regression, weights, alpha)
    rank_loss, rank_gradient = preference_gradient(preferences, weights, temperature)
    return (
        (1 - mix) * regression_loss + mix * rank_loss,
        np.asarray((1 - mix) * regression_gradient + mix * rank_gradient, dtype=np.float64),
    )


@dataclass(frozen=True)
class JointFit:
    """選択した重み、validation指標、各epochのRMSEと順位損失。"""

    weights: _F64
    best_epoch: int
    best_validation_metric: float
    history: tuple[tuple[int, float, float, float], ...]
    stop_reason: str


def fit_joint(
    train: SparseData,
    train_preferences: Preferences,
    validation: SparseData,
    validation_preferences: Preferences,
    *,
    alpha: float,
    mix: float,
    temperature: float,
    rate: float,
    epochs: int,
    patience: int,
    min_delta: float,
    selection_metric: str,
    momentum: float = 0.0,
) -> JointFit:
    """回帰・順位混合を学習し、指定したvalidation指標で早期停止する。"""
    if (
        len(
            {
                train.width,
                train_preferences.data.width,
                validation.width,
                validation_preferences.data.width,
            }
        )
        != 1
    ):
        raise ValueError('feature_width_mismatch')
    if (
        type(rate) not in (int, float)
        or not isfinite(rate)
        or rate <= 0
        or type(epochs) is not int
        or epochs <= 0
        or type(patience) is not int
        or patience <= 0
        or type(min_delta) not in (int, float)
        or not isfinite(min_delta)
        or min_delta < 0
        or selection_metric not in ('rmse', 'rank_loss')
        or type(momentum) not in (int, float)
        or not isfinite(momentum)
        or not 0 <= momentum < 1
    ):
        raise ValueError('invalid_training_config')
    weights = np.zeros(train.width, dtype=np.float64)
    velocity = np.zeros(train.width, dtype=np.float64)

    def metrics(current: _F64) -> tuple[float, float, float]:
        """train RMSE、validation RMSE、validation順位損失を返す。"""
        train_error = predict(train, current) - train.target
        validation_error = predict(validation, current) - validation.target
        train_rmse = float(np.sqrt(np.mean(train_error**2)))
        validation_rmse = float(np.sqrt(np.mean(validation_error**2)))
        rank_loss, _ = preference_gradient(validation_preferences, current, temperature)
        if not isfinite(train_rmse) or not isfinite(validation_rmse):
            raise ValueError('nonfinite_rmse')
        return train_rmse, validation_rmse, rank_loss

    first = metrics(weights)
    history = [(0, *first)]
    best_metric = first[1] if selection_metric == 'rmse' else first[2]
    significant_metric = best_metric
    best_weights = weights.copy()
    best_epoch = 0
    stagnant = 0
    stop_reason = 'epochs'
    for epoch in range(1, epochs + 1):
        _, gradient = joint_gradient(
            train, train_preferences, weights, alpha=alpha, mix=mix, temperature=temperature
        )
        velocity = momentum * velocity + gradient
        weights = weights - rate * velocity
        current = metrics(weights)
        history.append((epoch, *current))
        value = current[1] if selection_metric == 'rmse' else current[2]
        if value < best_metric:
            best_metric = value
            best_epoch = epoch
            best_weights = weights.copy()
        if value < significant_metric - min_delta:
            significant_metric = value
            stagnant = 0
        else:
            stagnant += 1
            if stagnant >= patience:
                stop_reason = 'early_stopping'
                break
    return JointFit(best_weights, best_epoch, best_metric, tuple(history), stop_reason)
