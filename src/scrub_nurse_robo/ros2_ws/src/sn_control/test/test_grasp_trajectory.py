"""Verify the controller spline implied by the grasp trajectory points."""

import numpy as np
import pytest
from scipy.interpolate import BPoly

from sn_control.grasp_trajectory import plan_grasp_trajectory


def test_limits_and_continuity_through_grasp_approach():
    positions = np.array([
        [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        [0.1, -0.3, 0.0, 0.1, 0.0, 0.0],
        [0.4, -0.5, 0.1, -0.1, 0.0, 0.0],
        [0.45, -0.4, 0.2, -0.2, 0.0, 0.0],
    ])
    speed = np.array([.4, .6, .5, .2, .3, .3])
    acceleration = .8
    plan = plan_grasp_trajectory(positions, speed, acceleration)
    np.testing.assert_array_equal(plan.positions, positions)
    np.testing.assert_array_equal(plan.velocities[[0, -1]], np.zeros((2, 6)))
    np.testing.assert_array_equal(plan.accelerations[[0, -1]], np.zeros((2, 6)))
    assert np.all(np.linalg.norm(plan.velocities[1:-1], axis=1) > 0.)

    # Independent interpolation using only the fields sent to the controller.
    spline = BPoly.from_derivatives(plan.times, list(zip(plan.positions, plan.velocities, plan.accelerations)))
    for index, (start, end) in enumerate(zip(plan.times[:-1], plan.times[1:])):
        times = np.linspace(start, end, 301)
        path = spline(times)
        endpoints = positions[index:index + 2]
        assert np.all(path >= np.min(endpoints, axis=0) - 1e-10)
        assert np.all(path <= np.max(endpoints, axis=0) + 1e-10)
        assert np.all(np.abs(spline(times, nu=1)) <= speed + 1e-10)
        assert np.all(np.abs(spline(times, nu=2)) <= acceleration + 1e-10)
        if index:
            for derivative in (1, 2):
                np.testing.assert_allclose(spline(start - 1e-8, nu=derivative),
                                           spline(start + 1e-8, nu=derivative), atol=1e-6)


def test_validation_samples_bound_joint_gaps_and_skip_duplicate_knots():
    positions = np.array([[0.] * 6, [.1] * 6, [.1] * 6, [.2] * 6])
    plan = plan_grasp_trajectory(positions, 1., 1.)
    np.testing.assert_array_equal(plan.positions, positions[[0, 1, 3]])
    states = plan.validation_positions(max_joint_step=.007)
    assert np.max(np.abs(np.diff(states, axis=0))) <= .007
    np.testing.assert_array_equal(states[[0, -1]], positions[[0, -1]])
    assert np.any(np.all(states == positions[1], axis=1))
    with pytest.raises(ValueError, match='too many'):
        plan.validation_positions(max_joint_step=1e-8)


def test_invalid_or_stationary_paths_are_rejected():
    with pytest.raises(ValueError, match='no joint motion'):
        plan_grasp_trajectory([[0.] * 6] * 2, 1., 1.)
    with pytest.raises(ValueError, match='positive finite'):
        plan_grasp_trajectory([[0.] * 6, [1.] * 6], 0., 1.)
    with pytest.raises(ValueError, match='finite six-axis'):
        plan_grasp_trajectory([[0.] * 6, [np.nan] * 6], 1., 1.)
