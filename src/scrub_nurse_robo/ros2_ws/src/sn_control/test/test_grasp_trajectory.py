"""Verify the controller spline implied by the grasp trajectory points."""

import numpy as np
import pytest
from scipy.interpolate import BPoly

from sn_control.grasp_trajectory import plan_grasp_trajectory


def test_wrist_finishes_before_descent_without_slowing_the_whole_approach():
    # Synthetic 96-point approach. Wrist rotation ends while joint 2 continues.
    positions = np.zeros((96, 6))
    positions[:, 1] = np.linspace(0., .52, len(positions))
    positions[:, 5] = -np.deg2rad(85.7) * np.minimum(1., np.arange(96) / 80.)
    uniform = plan_grasp_trajectory(positions, 1.2, 2.4, local_retiming=False)
    plan = plan_grasp_trajectory(positions, 1.2, 2.4)
    assert plan.duration < .5 * uniform.duration
    np.testing.assert_array_equal(plan.positions, positions)
    assert np.all(plan.velocities[1:-1, 1] > 0.)
    np.testing.assert_array_equal(plan.velocities[80:, 5], 0.)
    wrist_speed = np.abs(plan.velocities[:81, 5])
    # One smooth acceleration and deceleration, no speed ripples at the corner.
    assert np.sum(np.abs(np.diff(wrist_speed))) == pytest.approx(2 * wrist_speed.max())

    # Reconstruct the spline from ROS timestamps rounded to nanoseconds.
    times = np.round(plan.times, 9)
    assert np.min(np.diff(times)) >= .02
    spline = BPoly.from_derivatives(times, list(zip(positions, plan.velocities, plan.accelerations)))
    np.testing.assert_allclose(spline.c.transpose(1, 0, 2), plan._controls, atol=1e-9)
    assert np.max(np.abs(spline.derivative(1).c)) <= 1.2
    assert np.max(np.abs(spline.derivative(2).c)) <= 2.4
    samples = plan.validation_positions(.02)
    # Joint 2 is strictly increasing, so it identifies the original knots
    # even where collision checking inserts extra intermediate states.
    knots = np.searchsorted(samples[:, 1], positions[:, 1])
    np.testing.assert_allclose(samples[knots], positions, atol=1e-12)
    midpoints = (knots[:-1] + knots[1:]) // 2
    np.testing.assert_allclose(samples[midpoints], spline((times[:-1] + times[1:]) / 2), atol=1e-9)


@pytest.mark.parametrize('count', [2, 5, 60, 140])
def test_local_retiming_keeps_feasible_baseline_and_per_axis_bounds(count):
    rng = np.random.default_rng(count)
    positions = np.cumsum(rng.uniform(-.025, .025, (count, 6)), axis=0)
    positions[count // 2:, 4] = positions[count // 2, 4]
    speed = np.linspace(.4, 1.2, 6)
    acceleration = np.linspace(2.4, .8, 6)
    uniform = plan_grasp_trajectory(positions, speed, acceleration, local_retiming=False)
    plan = plan_grasp_trajectory(positions, speed, acceleration)
    assert plan.duration <= uniform.duration
    spline = BPoly.from_derivatives(np.round(plan.times, 9),
                                    list(zip(plan.positions, plan.velocities, plan.accelerations)))
    assert np.all(np.abs(spline.derivative(1).c) <= speed)
    assert np.all(np.abs(spline.derivative(2).c) <= acceleration)
    assert np.max(np.abs(np.diff(plan.validation_positions(.02), axis=0))) <= .02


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
