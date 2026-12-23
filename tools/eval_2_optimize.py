"""疎なパターン特徴から石差を予測するRidge学習の研究用計算部品。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite

import numpy as np
from numpy.typing import NDArray

from reversi_player.eval_2_features import SparseRow

_F64 = NDArray[np.float64]
_I64 = NDArray[np.int64]


@dataclass(frozen=True)
class SparseData:
    """検証した疎行列の非零要素、ターゲット、列数を保持する。"""

    row_ids: _I64
    columns: _I64
    values: _F64
    offsets: _F64
    target: _F64
    width: int


def prepare(
    rows: Sequence[SparseRow],
    targets: Sequence[float],
    width: int,
    *,
    offsets: Sequence[float] | None = None,
) -> SparseData:
    """列の重複・不正値・ターゲット範囲を検査して疎配列を作る。"""
    if type(width) is not int or width <= 0 or not rows or len(rows) != len(targets):
        raise ValueError('invalid_sparse_shape')
    row_ids: list[int] = []
    columns: list[int] = []
    values: list[float] = []
    for row_id, row in enumerate(rows):
        previous = -1
        for column, value in row:
            if type(column) is not int or not previous < column < width:
                raise ValueError('invalid_sparse_columns')
            if type(value) not in (int, float) or not isfinite(value) or value == 0:
                raise ValueError('invalid_sparse_value')
            row_ids.append(row_id)
            columns.append(column)
            values.append(float(value))
            previous = column
    if any(
        type(value) not in (int, float) or not isfinite(value) or abs(value) > 64
        for value in targets
    ):
        raise ValueError('invalid_target')
    fixed = (0.0,) * len(rows) if offsets is None else offsets
    if len(fixed) != len(rows) or any(
        type(value) not in (int, float) or not isfinite(value) or abs(value) > 128
        for value in fixed
    ):
        raise ValueError('invalid_offsets')
    return SparseData(
        np.asarray(row_ids, dtype=np.int64),
        np.asarray(columns, dtype=np.int64),
        np.asarray(values, dtype=np.float64),
        np.asarray(fixed, dtype=np.float64),
        np.asarray(targets, dtype=np.float64),
        width,
    )


def predict(data: SparseData, weights: _F64) -> _F64:
    """疎行列と重みの積を返す。終局判定や石差へのclipは行わない。"""
    if weights.shape != (data.width,) or not np.isfinite(weights).all():
        raise ValueError('invalid_weights')
    result = (
        np.bincount(
            data.row_ids,
            weights=data.values * weights[data.columns],
            minlength=len(data.target),
        )
        + data.offsets
    )
    if not np.isfinite(result).all():
        raise ValueError('nonfinite_prediction')
    return np.asarray(result, dtype=np.float64)


def objective_gradient(data: SparseData, weights: _F64, alpha: float) -> tuple[float, _F64]:
    """平均二乗誤差とL2正則化の目的値・全バッチ勾配を返す。"""
    if type(alpha) not in (int, float) or not isfinite(alpha) or alpha < 0:
        raise ValueError('invalid_alpha')
    error = predict(data, weights) - data.target
    count = len(data.target)
    loss = float(np.dot(error, error) / (2 * count) + alpha * np.dot(weights, weights) / 2)
    gradient = (
        np.bincount(
            data.columns,
            weights=data.values * error[data.row_ids],
            minlength=data.width,
        )
        / count
        + alpha * weights
    )
    if not isfinite(loss) or not np.isfinite(gradient).all():
        raise ValueError('nonfinite_objective')
    return loss, np.asarray(gradient, dtype=np.float64)


@dataclass(frozen=True)
class Fit:
    """validationで選択した重みと全epochの誤差・停止理由。"""

    weights: _F64
    best_epoch: int
    validation_rmse: float
    history: tuple[tuple[int, float, float], ...]
    stop_reason: str


def fit(
    train: SparseData,
    validation: SparseData,
    *,
    alpha: float,
    rate: float,
    epochs: int,
    patience: int,
    min_delta: float,
    momentum: float = 0.0,
) -> Fit:
    """ゼロ初期化のRidge勾配法をvalidationのRMSEで早期停止する。

    momentumは重み付き速度へ前回速度を残す係数で、0のときは通常の全バッチ勾配法。
    """
    if train.width != validation.width:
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
        or type(momentum) not in (int, float)
        or not isfinite(momentum)
        or not 0 <= momentum < 1
    ):
        raise ValueError('invalid_training_config')
    weights = np.zeros(train.width, dtype=np.float64)
    velocity = np.zeros(train.width, dtype=np.float64)
    best_weights = weights.copy()
    best_rmse = float(np.sqrt(np.mean((predict(validation, weights) - validation.target) ** 2)))
    best_epoch = 0
    significant_rmse = best_rmse
    history = [
        (0, float(np.sqrt(np.mean((predict(train, weights) - train.target) ** 2))), best_rmse)
    ]
    stagnant = 0
    stop_reason = 'epochs'
    for epoch in range(1, epochs + 1):
        _, gradient = objective_gradient(train, weights, alpha)
        velocity = momentum * velocity + gradient
        weights = weights - rate * velocity
        train_error = predict(train, weights) - train.target
        validation_error = predict(validation, weights) - validation.target
        train_rmse = float(np.sqrt(np.mean(train_error**2)))
        rmse = float(np.sqrt(np.mean(validation_error**2)))
        if not isfinite(train_rmse) or not isfinite(rmse):
            raise ValueError('nonfinite_rmse')
        history.append((epoch, train_rmse, rmse))
        if rmse < best_rmse:
            best_weights = weights.copy()
            best_rmse = rmse
            best_epoch = epoch
        if rmse < significant_rmse - min_delta:
            significant_rmse = rmse
            stagnant = 0
        else:
            stagnant += 1
            if stagnant >= patience:
                stop_reason = 'early_stopping'
                break
    return Fit(best_weights, best_epoch, best_rmse, tuple(history), stop_reason)
