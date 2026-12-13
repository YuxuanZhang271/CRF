"""离线核对课程 PBVS 几何和 LSPB 执行适配，不导入 ROS 或连接硬件。"""

import importlib.util
from pathlib import Path

import numpy as np
import pytest
from scipy.spatial.transform import Rotation


spec = importlib.util.spec_from_file_location('course_pbvs_under_test', Path(__file__).resolve().parents[1]/'sn_control/course_pbvs.py')
course = importlib.util.module_from_spec(spec)
spec.loader.exec_module(course)


def pose(translation=(0., 0., 0.), rotation=(0., 0., 0.)):
    result = np.eye(4)
    result[:3, 3] = translation
    result[:3, :3] = Rotation.from_rotvec(rotation).as_matrix()
    return result


def test_course_analytic_proportional_step_and_independent_caps():
    controller = course.PBVSController()
    current = pose()
    target = pose((.03, 0., 0.), (0., 0., .1))
    status, output = controller.step(current, target)
    assert status == controller.WORKING
    assert np.allclose(output[:3, 3], [.015, 0., 0.])
    assert np.linalg.norm(Rotation.from_matrix(output[:3, :3]).as_rotvec()) == pytest.approx(.05)
    target = pose((1., 0., 0.), (0., 0., 1.))
    _, output = controller.step(current, target)
    assert np.linalg.norm(output[:3, 3]) == pytest.approx(.02)
    assert np.linalg.norm(Rotation.from_matrix(output[:3, :3]).as_rotvec()) == pytest.approx(np.deg2rad(5))


def test_local_error_and_right_multiplication_under_rotated_tool():
    current = pose((-.4, .2, 1.), (0., 0., np.pi/2))
    target = current @ pose((.02, .01, 0.), (.02, 0., 0.))
    _, output = course.PBVSController().step(current, target)
    expected = current @ pose((.01, .005, 0.), (.01, 0., 0.))
    assert np.allclose(output, expected, atol=1e-12)
    assert np.allclose(current, pose((-.4, .2, 1.), (0., 0., np.pi/2)))  # 不修改实测输入


def test_geometric_convergence_to_pose_and_finished_returns_measurement():
    controller = course.PBVSController()
    current = pose((-.4, .1, 1.), (.2, -.1, .4))
    target = pose((-.3, -.04, 1.15), (-.1, .3, -.2))
    for _ in range(200):
        measured = current.copy()
        status, current = controller.step(current, target)
        if status == controller.FINISHED:
            assert np.array_equal(current, measured)
            break
    assert status == controller.FINISHED
    error = np.linalg.inv(current) @ target
    assert np.linalg.norm(error[:3, 3]) < .001
    assert np.linalg.norm(Rotation.from_matrix(error[:3, :3]).as_rotvec()) < np.deg2rad(.5)


def test_workspace_clipping_supports_real_negative_world_x():
    controller = course.PBVSController(workspace_min=[-.41, -.1, .8], workspace_max=[-.39, .1, 1.2])
    _, output = controller.step(pose((-.4, 0., 1.)), pose((-.3, 0., 1.)))
    assert output[0, 3] == pytest.approx(-.39)


@pytest.mark.parametrize('invalid', ['nan', 'inf', 'shape', 'singular'])
def test_invalid_input_produces_no_new_pose(invalid):
    current, target = pose(), pose((.1, 0., 0.))
    if invalid == 'nan': target[0, 3] = np.nan
    if invalid == 'inf': target[0, 3] = np.inf
    if invalid == 'shape': target = np.eye(3)
    if invalid == 'singular': current[:3, :3] = 0.
    status, output = course.PBVSController().step(current, target)
    assert status == course.PBVSController.INVALID
    assert np.array_equal(output, current)


def test_svd_correction_returns_proper_rotation():
    output = course.fix_rotation_matrix(np.diag([1., 1., -1.]))
    assert np.allclose(output.T @ output, np.eye(3))
    assert np.linalg.det(output) == pytest.approx(1.)


@pytest.mark.parametrize('angles', [(0., 0., 0.), (.4, -.7, 1.2), (1.4, .6, -2.), (np.pi, 0., .8)])
def test_vertical_down_target_is_a_proper_minimal_tilt(angles):
    current = Rotation.from_euler('xyz', angles).as_matrix()  # 包含朝上、倾斜和已经朝下的情况
    original = current.copy()  # 保留输入，用于检查函数不会修改实测姿态
    result = course.vertical_down_rotation(current)  # 只构造可选目标，不改变课程 PBVS
    assert np.allclose(result[:, 2], [0., 0., -1.], atol=1e-9)  # TCP +Z 应指向地面
    assert np.allclose(result.T @ result, np.eye(3), atol=1e-12)  # 目标必须是合法旋转
    assert np.linalg.det(result) == pytest.approx(1.)  # 不能产生镜像
    angle = Rotation.from_matrix(result @ current.T).magnitude()  # 实际倾转角
    assert angle == pytest.approx(np.arccos(np.clip(-current[2, 2], -1., 1.)), abs=1e-8)  # 不引入多余旋转
    assert np.array_equal(current, original)  # 原测量保持不变
    if np.allclose(current[:, 2], [0., 0., -1.]):
        assert np.array_equal(result, original)  # 已朝下时不改变水平朝向


@pytest.mark.parametrize('end', [[.01, -.02, .03, 0., 0., 0.], [1., -.5, .2, -.1, 0., .04]])
def test_lspb_endpoints_synchronization_velocity_and_acceleration(end):
    start = np.array([-.3, -1.2, .7, -.8, .4, .1])
    finish = start + end
    times, positions = course.joint_trajectory(start, finish, velocity=.5, acceleration=1., frequency=500.)
    assert times[0] == 0. and np.all(np.diff(times) > 0.)
    assert np.allclose(positions[0], start)
    assert np.array_equal(positions[-1], finish)
    velocities = np.diff(positions, axis=0)/np.diff(times)[:, None]
    accelerations = np.diff(velocities, axis=0)/np.diff(times[:-1])[:, None]
    assert np.max(np.abs(velocities)) <= .5+1e-8
    assert np.max(np.abs(accelerations)) <= 1.+1e-7
    assert np.all(np.sign(end)*np.diff(positions, axis=0) >= -1e-12)


def test_lspb_identical_positions_have_finite_hold_duration():
    current = np.array([-3., -2., 1.8, -1.6, -1.5, -.1])
    times, positions = course.joint_trajectory(current, current)
    assert np.allclose(times, [0., .04])
    assert np.array_equal(positions, np.stack((current, current)))


@pytest.mark.parametrize('start,end,frequency', [([0.]*5, [0.]*6, 50.), ([np.nan]*6, [0.]*6, 50.), ([0.]*6, [0.]*6, 0.)])
def test_lspb_rejects_invalid_joint_or_timing_inputs(start, end, frequency):
    with pytest.raises(ValueError):
        course.joint_trajectory(start, end, frequency=frequency)
