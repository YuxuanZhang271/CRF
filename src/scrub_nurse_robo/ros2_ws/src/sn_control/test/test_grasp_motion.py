"""Exercise the grasp planner and action lifecycle with fake ROS endpoints."""

from types import SimpleNamespace

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

pytest.importorskip('rclpy')
pytest.importorskip('moveit_msgs.srv')

from action_msgs.msg import GoalStatus
from control_msgs.action import FollowJointTrajectory
from geometry_msgs.msg import PoseStamped
from moveit_msgs.srv import GetCartesianPath, GetStateValidity
from rclpy.task import Future
from trajectory_msgs.msg import JointTrajectoryPoint

from sn_control.grasp_motion import GraspMotion, JOINTS, blended_waypoints


class Endpoint:
    def __init__(self):
        self.requests = []

    def service_is_ready(self):
        return True

    server_is_ready = service_is_ready

    def call_async(self, request):
        future = Future()
        self.requests.append((request, future))
        return future

    send_goal_async = call_async


@pytest.fixture
def rig():
    services = {}
    parameters = {}
    logger = SimpleNamespace(info=lambda _: None, error=lambda _: None)
    node = SimpleNamespace(
        declare_parameter=lambda name, value: parameters.update({name: value}),
        get_parameter=lambda name: SimpleNamespace(value=parameters[name]),
        create_client=lambda _, name: services.setdefault(name, Endpoint()),
        create_timer=lambda *args, **kwargs: None,
        create_service=lambda *args: None,
        get_clock=lambda: SimpleNamespace(now=lambda: SimpleNamespace(nanoseconds=100)),
        get_logger=lambda: logger,
    )
    feedback = SimpleNamespace(
        active=False, motion=Endpoint(), controller_parameters=Endpoint(),
        joints=np.zeros(6), reference=(np.zeros(6),)*3, joint_stamp=100, scaling=1.,
        fresh_joints=lambda _: True, fresh_reference=lambda _: True,
        fresh_scaling=lambda _: True, actual_stopped=lambda _: True,
        cfg={'response_timeout_sec': .5, 'stopped_velocity_rad_s': .02, 'tcp_frame': 'tcp'},
    )
    results = []
    motion = GraspMotion(node, feedback, lambda *args: results.append(args))
    pose = PoseStamped()
    pose.header.frame_id = 'world'
    pose.pose.position.x = .2
    pose.pose.position.z = .9
    pose.pose.orientation.w = 1.
    motion.current_pose = lambda min_stamp=0: (np.array([0., 0., 1.]), Rotation.identity())
    preparation = []

    def prepare():
        preparation.append('done')
        return {'Success': True}

    assert motion.start(pose, .015, prepare)
    motion.set_state('READY_TO_PLAN')
    motion.tick()
    return SimpleNamespace(motion=motion, feedback=feedback, results=results, preparation=preparation)


def planned_path(rig, fraction=1.):
    request, future = rig.motion.cartesian.requests[-1]
    assert request.avoid_collisions and request.header.frame_id == 'world'
    assert request.link_name == 'tcp'
    response = GetCartesianPath.Response()
    response.error_code.val, response.fraction = 1, fraction
    joints = response.solution.joint_trajectory
    joints.joint_names = list(JOINTS)
    joints.points = [JointTrajectoryPoint(positions=[q]*6) for q in (0., .015, .025, .04)]
    future.set_result(response)


def validated_goal(rig):
    planned_path(rig)
    rig.motion.tick()
    assert rig.motion.validity.requests
    while rig.motion.state == 'VALIDATING':
        for _, pending in rig.motion.validity.requests:
            if not pending.done():
                pending.set_result(GetStateValidity.Response(valid=True))
        rig.motion.tick()
    assert not rig.preparation and not rig.feedback.motion.requests
    rig.motion.tick()
    assert rig.preparation == ['done'] and not rig.feedback.motion.requests
    rig.motion.tick()
    return rig.feedback.motion.requests[0]


def test_blend_stays_above_clearance_until_vertical_descent():
    start, target = [.0, .1, .85], [.3, .2, .9]
    path = np.array(blended_waypoints(start, target, .015, .01))
    np.testing.assert_allclose(path[0, :2], start[:2])
    assert np.all(path[:-1, 2] >= .915)
    np.testing.assert_allclose(path[-2], [.3, .2, .915])
    np.testing.assert_allclose(path[-1], target)


@pytest.mark.parametrize('incomplete', [True, False])
def test_invalid_path_never_prepares_gripper_or_sends_goal(rig, incomplete):
    planned_path(rig, fraction=.65 if incomplete else 1.)
    if not incomplete:
        rig.motion.tick()
        _, future = rig.motion.validity.requests[0]
        future.set_result(GetStateValidity.Response(valid=False))
    rig.motion.tick()
    assert rig.results and rig.results[0][0] is False
    assert not rig.preparation and not rig.feedback.motion.requests


def test_single_goal_passes_waypoints_then_confirms_actual_arrival(rig):
    goal, accepted = validated_goal(rig)
    assert len(goal.trajectory.points) == 4
    assert np.any(goal.trajectory.points[1].velocities)
    assert not np.any(goal.trajectory.points[-1].velocities)
    terminal = Future()
    accepted.set_result(SimpleNamespace(accepted=True, get_result_async=lambda: terminal))
    terminal.set_result(SimpleNamespace(status=GoalStatus.STATUS_SUCCEEDED, result=FollowJointTrajectory.Result()))
    rig.motion.tick()
    assert rig.motion.state == 'CONFIRMING_ARRIVAL' and not rig.results
    rig.feedback.joints = np.full(6, .04)
    rig.motion.current_pose = lambda min_stamp=0: (rig.motion.target, Rotation.identity())
    rig.motion.tick()
    assert rig.results == [(True, 'TCP reached the grasp pose and stopped')]


def test_cancel_before_goal_acceptance_waits_for_terminal_result(rig):
    _, accepted = validated_goal(rig)
    rig.motion.stop('Stop requested')
    rig.motion.tick()
    assert rig.motion.active and not rig.results
    canceled = []
    terminal = Future()
    accepted.set_result(SimpleNamespace(accepted=True, get_result_async=lambda: terminal,
                                        cancel_goal_async=lambda: canceled.append(True)))
    assert canceled == [True]
    rig.motion.tick()
    assert rig.motion.active and not rig.results
    terminal.set_result(SimpleNamespace(status=GoalStatus.STATUS_CANCELED, result=FollowJointTrajectory.Result()))
    rig.motion.tick()
    assert rig.results == [(False, 'Stop requested')]
