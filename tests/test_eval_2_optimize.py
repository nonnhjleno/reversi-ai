"""疎Ridge勾配、解析解、validation選定と入力境界を独立に検証する。"""

import numpy as np
import pytest

from tools import eval_2_optimize as optimizer


def _data():
    """手計算可能な2行・2列の疎データ。"""
    return optimizer.prepare((((0, 1.0), (1, 2.0)), ((0, 2.0), (1, -1.0))), (3.0, -1.0), 2)


def test_objective_and_gradient_match_dense_and_finite_difference():
    data = _data()
    matrix = np.array([[1.0, 2.0], [2.0, -1.0]])
    target = np.array([3.0, -1.0])
    weights = np.array([0.25, -0.5])
    alpha = 0.3
    loss, gradient = optimizer.objective_gradient(data, weights, alpha)
    residual = matrix @ weights - target
    expected_loss = residual @ residual / 4 + alpha * (weights @ weights) / 2
    expected_gradient = matrix.T @ residual / 2 + alpha * weights
    assert loss == pytest.approx(expected_loss)
    np.testing.assert_allclose(gradient, expected_gradient)
    for index in range(2):
        perturbation = np.zeros(2)
        perturbation[index] = 1e-6
        above = optimizer.objective_gradient(data, weights + perturbation, alpha)[0]
        below = optimizer.objective_gradient(data, weights - perturbation, alpha)[0]
        assert (above - below) / 2e-6 == pytest.approx(gradient[index], rel=1e-8)


def test_fit_converges_to_independent_ridge_solution():
    data = _data()
    matrix = np.array([[1.0, 2.0], [2.0, -1.0]])
    target = np.array([3.0, -1.0])
    alpha = 0.3
    expected = np.linalg.solve(matrix.T @ matrix / 2 + alpha * np.eye(2), matrix.T @ target / 2)
    result = optimizer.fit(data, data, alpha=alpha, rate=0.1, epochs=400, patience=400, min_delta=0)
    np.testing.assert_allclose(result.weights, expected, atol=1e-8)
    assert result.validation_rmse == min(item[2] for item in result.history)
    assert result.stop_reason == 'epochs'


def test_momentum_training_matches_heavy_ball_recurrence():
    data = _data()
    alpha = 0.3
    rate = 0.05
    momentum = 0.2
    result = optimizer.fit(
        data,
        data,
        alpha=alpha,
        rate=rate,
        epochs=2,
        patience=2,
        min_delta=0,
        momentum=momentum,
    )
    weights = np.zeros(2)
    velocity = np.zeros(2)
    for _ in range(2):
        _, gradient = optimizer.objective_gradient(data, weights, alpha)
        velocity = momentum * velocity + gradient
        weights = weights - rate * velocity
    np.testing.assert_allclose(result.weights, weights)
    assert result.best_epoch > 0
    with pytest.raises(ValueError, match='invalid_training_config'):
        optimizer.fit(
            data,
            data,
            alpha=alpha,
            rate=rate,
            epochs=2,
            patience=2,
            min_delta=0,
            momentum=1.0,
        )


def test_early_stop_keeps_validation_best_not_latest():
    train = optimizer.prepare((((0, 1.0),),), (1.0,), 1)
    validation = optimizer.prepare((((0, 1.0),),), (-1.0,), 1)
    result = optimizer.fit(train, validation, alpha=0, rate=0.1, epochs=20, patience=2, min_delta=0)
    assert result.best_epoch == 0
    assert result.validation_rmse == 1.0
    assert result.weights.tolist() == [0.0]
    assert len(result.history) == 3
    assert result.stop_reason == 'early_stopping'


def test_small_improvements_are_saved_even_if_below_stopping_threshold():
    data = optimizer.prepare((((0, 1.0),),), (1.0,), 1)
    result = optimizer.fit(data, data, alpha=0, rate=0.01, epochs=10, patience=2, min_delta=0.1)
    assert result.stop_reason == 'early_stopping'
    assert result.best_epoch == 2
    assert result.validation_rmse == min(item[2] for item in result.history)


@pytest.mark.parametrize(
    'rows,targets,width,error',
    [
        ((), (), 1, 'invalid_sparse_shape'),
        ((((0, 1.0),),), (), 1, 'invalid_sparse_shape'),
        ((((0, 1.0), (0, 2.0)),), (1.0,), 1, 'invalid_sparse_columns'),
        ((((1, 1.0),),), (1.0,), 1, 'invalid_sparse_columns'),
        ((((0, float('nan')),),), (1.0,), 1, 'invalid_sparse_value'),
        ((((0, 0.0),),), (1.0,), 1, 'invalid_sparse_value'),
        ((((0, 1.0),),), (65.0,), 1, 'invalid_target'),
        ((((0, 1.0),),), (float('nan'),), 1, 'invalid_target'),
    ],
)
def test_invalid_data_is_rejected(rows, targets, width, error):
    with pytest.raises(ValueError, match=error):
        optimizer.prepare(rows, targets, width)


def test_invalid_config_and_weights_are_rejected():
    data = _data()
    with pytest.raises(ValueError, match='invalid_weights'):
        optimizer.predict(data, np.array([float('nan'), 0]))
    with pytest.raises(ValueError, match='invalid_alpha'):
        optimizer.objective_gradient(data, np.zeros(2), -1)
    with pytest.raises(ValueError, match='invalid_training_config'):
        optimizer.fit(data, data, alpha=0, rate=0, epochs=2, patience=1, min_delta=0)
    other = optimizer.prepare((((0, 1.0),),), (1.0,), 1)
    with pytest.raises(ValueError, match='feature_width_mismatch'):
        optimizer.fit(data, other, alpha=0, rate=0.1, epochs=2, patience=1, min_delta=0)


def test_fixed_offsets_are_included_at_initialization_and_prediction():
    data = optimizer.prepare(((),), (4.0,), 1, offsets=(4.0,))
    assert optimizer.predict(data, np.zeros(1)).tolist() == [4.0]
    result = optimizer.fit(data, data, alpha=0, rate=0.1, epochs=3, patience=1, min_delta=0)
    assert result.history[0] == (0, 0.0, 0.0)
    assert result.best_epoch == 0 and result.validation_rmse == 0.0
    with pytest.raises(ValueError, match='invalid_offsets'):
        optimizer.prepare(((),), (0.0,), 1, offsets=(float('nan'),))
    with pytest.raises(ValueError, match='invalid_offsets'):
        optimizer.prepare(((),), (0.0,), 1, offsets=())
