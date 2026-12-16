"""离线验证滚动位置轨迹的导数衔接、全程限幅和断流后的有限停止。"""

import importlib.util
from pathlib import Path

import numpy as np
import pytest


path = Path(__file__).resolve().parents[1] / 'sn_control/continuous_trajectory.py'
spec = importlib.util.spec_from_file_location('continuous_trajectory_under_test', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
QuinticTrajectory, plan_quintic = module.QuinticTrajectory, module.plan_quintic


def test_brake_inherits_acceleration_stops_monotonically_and_respects_limits():
    q = np.arange(6)*.1
    v = np.array([.7, -.35, .1, 0., 0., 0.])
    a = np.array([.2, .3, -.1, 0., 0., 0.])
    goal = q + v
    curve = module.plan_braking(q, v, a, goal, 1.5, 1.2, 2.4, .3)
    assert .3 < curve.duration < 1.5
    np.testing.assert_allclose(curve.sample(0.), (q, v, a))
    pos, speed, acc = curve.sample(np.linspace(0., curve.duration, 501))
    np.testing.assert_allclose(pos[-1], q + v*curve.duration/2 + a*curve.duration**2/12)
    assert np.all(speed*v >= -1e-10)
    assert np.all(np.abs(pos-q) <= np.abs(goal-q)+1e-10)
    assert np.max(np.abs(speed)) <= 1.2 and np.max(np.abs(acc)) <= 2.4
    assert np.all(speed[-1] == 0.) and np.all(acc[-1] == 0.)


@pytest.mark.parametrize('remaining,goal,a', [(.1, .2, 0.), (1., .005, 0.), (1., .2, -1.5)])
def test_brake_never_extends_segment_overshoots_or_reverses(remaining, goal, a):
    assert module.plan_braking(np.zeros(6), np.full(6, .1), np.full(6, a), np.full(6, goal),
                               remaining, 1.2, 2.4, .3) is None


def test_endpoint_position_velocity_acceleration_and_terminal_hold():
    q0 = np.arange(6)*.1
    v0, a0 = np.full(6, .1), np.full(6, -.2)
    goal = q0 + .08
    curve = plan_quintic(q0, v0, a0, goal, .5, 1., .1)
    for actual, expected in zip(curve.sample(0.), (q0, v0, a0)):
        assert np.array_equal(actual, expected)
    for time in (curve.duration, curve.duration+5.):
        q, v, a = curve.sample(time)
        assert np.array_equal(q, goal)
        assert np.array_equal(v, np.zeros(6))
        assert np.array_equal(a, np.zeros(6))
    near_start = curve.sample(1e-8)
    near_end = curve.sample(curve.duration-1e-8)
    assert np.allclose(near_start[1], v0, atol=1e-6)
    assert np.allclose(near_start[2], a0, atol=1e-6)
    assert np.allclose(near_end[1], 0., atol=1e-6)
    assert np.allclose(near_end[2], 0., atol=1e-6)


def test_replacement_preserves_nonzero_velocity_and_acceleration():
    first = plan_quintic(np.zeros(6), np.zeros(6), np.zeros(6), np.full(6, .2), .5, 2., .1)
    splice = first.duration*.3
    q, v, a = first.sample(splice)
    assert np.any(abs(v) > .01) and np.any(abs(a) > .01)
    second = plan_quintic(q, v, a, np.full(6, .25), .5, 2., .1)
    for actual, expected in zip(second.sample(0.), (q, v, a)):
        assert np.array_equal(actual, expected)
    assert np.allclose(second.sample(1e-6)[0], q+v*1e-6, atol=1e-10)


def test_analytic_extrema_detect_peak_between_coarse_samples():
    curve = QuinticTrajectory(np.zeros(6), np.zeros(6), np.zeros(6), np.ones(6), 1.)
    peak_v, peak_a = curve.peak_derivatives()
    assert np.allclose(peak_v, 1.875)
    assert np.allclose(peak_a, 10./np.sqrt(3.))
    times, q, v, a = curve.arrays(1.)  # 仅有两端点，其速度和加速度都是零，不能用它们代替限幅检查
    assert np.all(v == 0.) and np.all(a == 0.)


def test_synchronized_retiming_limits_all_joints_over_dense_sampling():
    goal = np.array([.02, -.1, .4, -.3, .8, 0.])
    v0 = np.array([0., .1, .2, -.1, .02, 0.])
    a0 = np.array([0., -.2, .1, 0., .02, 0.])
    v_limit, a_limit = np.array([.2, .3, .4, .3, .5, .2]), np.full(6, 1.)
    curve = plan_quintic(np.zeros(6), v0, a0, goal, v_limit, a_limit, .05)
    q, v, a = curve.sample(np.linspace(0., curve.duration, 20001))
    assert np.all(np.max(np.abs(v), axis=0) <= v_limit*(1.+1e-9))
    assert np.all(np.max(np.abs(a), axis=0) <= a_limit*(1.+1e-9))
    assert np.array_equal(q[-1], goal)
    assert curve.duration > .05


def test_array_api_includes_start_end_and_respects_sampling_period():
    times, q, v, a = module.quintic_trajectory(np.zeros(6), np.zeros(6), np.zeros(6),
                                             np.full(6, .05), .3, 1., .1, 50.)
    assert times[0] == 0. and times[-1] > 0.
    assert np.all(np.diff(times) > 0.) and np.max(np.diff(times)) <= 1./50.+1e-12
    assert q.shape == v.shape == a.shape == (len(times), 6)
    assert np.all(v[[0, -1]] == 0.) and np.all(a[[0, -1]] == 0.)


@pytest.mark.parametrize('field,value', [('q0', [0.]*5), ('v0', [float('nan')]*6),
                                       ('a0', [float('inf')]*6), ('q_goal', [0.]*7),
                                       ('velocity_limit', 0.), ('acceleration_limit', -1.),
                                       ('min_duration', float('nan'))])
def test_invalid_inputs_are_rejected(field, value):
    inputs = dict(q0=np.zeros(6), v0=np.zeros(6), a0=np.zeros(6), q_goal=np.ones(6)*.1,
                  velocity_limit=.5, acceleration_limit=1., min_duration=.1)
    inputs[field] = value
    with pytest.raises(ValueError):
        plan_quintic(**inputs)


@pytest.mark.parametrize('v0,a0', [(np.full(6, .51), np.zeros(6)),
                                  (np.zeros(6), np.full(6, 1.01))])
def test_initial_derivatives_are_never_clipped_to_fake_continuity(v0, a0):
    with pytest.raises(ValueError, match='Starting'):
        plan_quintic(np.zeros(6), v0, a0, np.ones(6), .5, 1., .1)


def test_infeasible_outward_acceleration_at_velocity_limit_is_bounded():
    with pytest.raises(ValueError):
        plan_quintic(np.zeros(6), np.full(6, .5), np.full(6, 1.), np.full(6, .1), .5, 1., .1)


def test_unchanged_target_is_finite_stationary_trajectory():
    q0 = np.full(6, -.3)
    curve = plan_quintic(q0, np.zeros(6), np.zeros(6), q0, .5, 1., .1)
    assert curve.duration == .1
    q, v, a = curve.sample(np.linspace(0., .2, 11))
    assert np.all(q == q0) and np.all(v == 0.) and np.all(a == 0.)


@pytest.mark.parametrize('scaling', [1., .2])
def test_ideal_500hz_position_controller_keeps_motion_continuous_under_20hz_retargeting(scaling):
    """理想插值模型，不连接真实控制器；验证重定向本身不再要求到零速度。"""
    q, v, a = np.zeros(6), np.zeros(6), np.zeros(6)
    curve, virtual_time = None, 0.
    moving_speeds, replans = [], 0
    for index in range(4000):  # 八秒墙钟、五百赫兹位置执行
        wall_time = index/500.
        if index % 25 == 0:  # 二十赫兹重定向，旧轨迹尚未到终点也可以更新
            target = np.zeros(6)
            target[0] = .12*wall_time
            endpoint = q+np.clip(target-q, -.05, .05)
            next_curve = plan_quintic(q, v, a, endpoint, .8, 2., .4)
            for actual, expected in zip(next_curve.sample(0.), (q, v, a)):
                assert np.max(np.abs(actual-expected)) < 1e-12
            curve, virtual_time = next_curve, 0.
            replans += 1
        virtual_time += scaling/500.
        q, v, a = curve.sample(virtual_time)
        assert np.max(np.abs(v)) <= .8*(1.+1e-9)
        assert np.max(np.abs(a)) <= 2.*(1.+1e-9)
        if wall_time >= 1.:
            moving_speeds.append(abs(v[0]))
    assert replans == 160
    assert min(moving_speeds) > 1e-4  # 两档缩放下运动阶段均没有逐段停稳等待
