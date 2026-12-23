"""教師の同値を尊重する順位損失と疎勾配を独立に検証する。"""

from math import log

import numpy as np
import pytest

from tools import eval_2_optimize as optimizer
from tools import eval_2_rank as ranking


def test_pairwise_loss_and_gradient_have_known_values():
    first = ((0, 1.0),)
    second = ((1, 1.0),)
    data = ranking.prepare_preferences((((first, second), (5, 2)),), 2, max_pairs=10)
    loss, gradient = ranking.preference_gradient(data, np.zeros(2), 1.0)
    assert loss == pytest.approx(log(2))
    np.testing.assert_allclose(gradient, [-0.5, 0.5])
    assert data.groups == data.total_groups == 1
    assert data.weights.tolist() == [1.0]


def test_parent_groups_have_equal_weight_and_ties_are_excluded():
    a, b, c = ((0, 1.0),), ((1, 1.0),), ((2, 1.0),)
    groups = (
        ((a, b), (4, 2)),
        ((a, b, c), (3, 2, 1)),
        ((a, b), (5, 5)),
        ((a,), (0,)),
    )
    data = ranking.prepare_preferences(groups, 3, max_pairs=4)
    assert data.groups == 2 and data.total_groups == 4
    assert data.weights.tolist() == pytest.approx([0.5, 1 / 6, 1 / 6, 1 / 6])
    assert len(data.data.target) == 4
    with pytest.raises(ValueError, match='preference_pair_limit'):
        ranking.prepare_preferences(groups, 3, max_pairs=3)
    with pytest.raises(ValueError, match='no_strict_preferences'):
        ranking.prepare_preferences(groups[2:], 3, max_pairs=4)


def test_preference_gradient_matches_finite_difference():
    a, b, c = ((0, 1.0), (1, 0.5)), ((0, -0.5),), ((1, 1.0),)
    data = ranking.prepare_preferences((((a, b, c), (2, 1, -1)),), 2, max_pairs=3)
    weights = np.array([0.3, -0.7])
    loss, gradient = ranking.preference_gradient(data, weights, 1.5)
    assert np.isfinite(loss)
    for index in range(2):
        delta = np.zeros(2)
        delta[index] = 1e-6
        above = ranking.preference_gradient(data, weights + delta, 1.5)[0]
        below = ranking.preference_gradient(data, weights - delta, 1.5)[0]
        assert (above - below) / 2e-6 == pytest.approx(gradient[index], rel=1e-8)


def test_identical_features_yield_constant_loss_and_zero_gradient():
    row = ((0, 1.0),)
    data = ranking.prepare_preferences((((row, row), (1, -1)),), 1, max_pairs=1)
    loss, gradient = ranking.preference_gradient(data, np.array([12.0]), 1.0)
    assert loss == pytest.approx(log(2))
    assert gradient.tolist() == [0.0]


def test_joint_loss_endpoints_and_gradient():
    a, b = ((0, 1.0),), ((1, 1.0),)
    preferences = ranking.prepare_preferences((((a, b), (3, -2)),), 2, max_pairs=1)
    regression = optimizer.prepare((a, b), (3.0, -2.0), 2)
    weights = np.array([0.2, -0.1])
    regression_loss, regression_grad = optimizer.objective_gradient(regression, weights, 0.1)
    rank_loss, rank_grad = ranking.preference_gradient(preferences, weights, 2.0)
    for mix in (0.0, 0.3, 1.0):
        loss, gradient = ranking.joint_gradient(
            regression, preferences, weights, alpha=0.1, mix=mix, temperature=2.0
        )
        assert loss == pytest.approx((1 - mix) * regression_loss + mix * rank_loss)
        np.testing.assert_allclose(gradient, (1 - mix) * regression_grad + mix * rank_grad)


def test_invalid_preferences_and_parameters_are_rejected():
    row = ((0, 1.0),)
    with pytest.raises(ValueError, match='invalid_preference_group'):
        ranking.prepare_preferences((((row,), ()),), 1, max_pairs=1)
    with pytest.raises(ValueError, match='invalid_preference_score'):
        ranking.prepare_preferences((((row, row), (True, 0)),), 1, max_pairs=1)
    with pytest.raises(ValueError, match='invalid_sparse_columns'):
        ranking.prepare_preferences((((((1, 1.0),), ((1, 1.0),)), (1, 0)),), 1, max_pairs=1)
    pref = ranking.prepare_preferences((((row, ()), (1, 0)),), 1, max_pairs=1)
    regression = optimizer.prepare((row,), (1.0,), 1)
    with pytest.raises(ValueError, match='invalid_temperature'):
        ranking.preference_gradient(pref, np.zeros(1), 0)
    with pytest.raises(ValueError, match='invalid_loss_mix'):
        ranking.joint_gradient(regression, pref, np.zeros(1), alpha=0, mix=2, temperature=1)


def test_joint_training_regression_endpoint_matches_existing_optimizer():
    a, b = ((0, 1.0),), ((1, 1.0),)
    data = optimizer.prepare((a, b), (3.0, -2.0), 2)
    pref = ranking.prepare_preferences((((a, b), (3, -2)),), 2, max_pairs=1)
    expected = optimizer.fit(
        data,
        data,
        alpha=0.1,
        rate=0.1,
        epochs=20,
        patience=20,
        min_delta=0,
        momentum=0.2,
    )
    actual = ranking.fit_joint(
        data,
        pref,
        data,
        pref,
        alpha=0.1,
        mix=0,
        temperature=1,
        rate=0.1,
        epochs=20,
        patience=20,
        min_delta=0,
        selection_metric='rmse',
        momentum=0.2,
    )
    np.testing.assert_allclose(actual.weights, expected.weights)
    assert actual.best_epoch == expected.best_epoch
    assert actual.best_validation_metric == pytest.approx(expected.validation_rmse)


def test_rank_only_training_improves_validation_preference_loss():
    a, b = ((0, 1.0),), ((1, 1.0),)
    data = optimizer.prepare((a, b), (1.0, -1.0), 2)
    pref = ranking.prepare_preferences((((a, b), (1, -1)),), 2, max_pairs=1)
    result = ranking.fit_joint(
        data,
        pref,
        data,
        pref,
        alpha=0,
        mix=1,
        temperature=1,
        rate=0.1,
        epochs=30,
        patience=30,
        min_delta=0,
        selection_metric='rank_loss',
    )
    assert result.weights[0] > result.weights[1]
    assert result.best_epoch > 0
    assert result.best_validation_metric < log(2)
    assert result.best_validation_metric == min(row[3] for row in result.history)


def test_invalid_joint_training_selection_is_rejected():
    row = ((0, 1.0),)
    data = optimizer.prepare((row,), (1.0,), 1)
    pref = ranking.prepare_preferences((((row, ()), (1, 0)),), 1, max_pairs=1)
    with pytest.raises(ValueError, match='invalid_training_config'):
        ranking.fit_joint(
            data,
            pref,
            data,
            pref,
            alpha=0,
            mix=0.5,
            temperature=1,
            rate=0.1,
            epochs=2,
            patience=1,
            min_delta=0,
            selection_metric='test',
        )
    with pytest.raises(ValueError, match='invalid_training_config'):
        ranking.fit_joint(
            data,
            pref,
            data,
            pref,
            alpha=0,
            mix=0.5,
            temperature=1,
            rate=0.1,
            epochs=2,
            patience=1,
            min_delta=0,
            selection_metric='rmse',
            momentum=-0.1,
        )


def test_terminal_offsets_affect_pairwise_loss_without_fake_weights():
    pref = ranking.prepare_preferences(
        ((((), ()), (10, -2)),), 1, max_pairs=1, offsets=((10.0, -2.0),)
    )
    loss, gradient = ranking.preference_gradient(pref, np.zeros(1), 1.0)
    assert loss == pytest.approx(np.logaddexp(0.0, -12.0))
    assert gradient.tolist() == [0.0]
    with pytest.raises(ValueError, match='invalid_preference_offsets'):
        ranking.prepare_preferences(((((), ()), (1, -1)),), 1, max_pairs=1, offsets=((65.0, 0.0),))
