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
from sn_control.grasp_trajectory import plan_grasp_trajectory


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


def planned_path(rig, fraction=1., waypoints=(0., .015, .025, .04)):
    request, future = rig.motion.cartesian.requests[-1]
    assert request.avoid_collisions and request.header.frame_id == 'world'
    assert request.link_name == 'tcp'
    response = GetCartesianPath.Response()
    response.error_code.val, response.fraction = 1, fraction
    joints = response.solution.joint_trajectory
    joints.joint_names = list(JOINTS)
    joints.points = [JointTrajectoryPoint(positions=[float(q)]*6) for q in waypoints]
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


@pytest.mark.parametrize('phase', ['approach', 'lift'])
def test_only_approach_uses_local_timing_before_collision_checks(rig, phase):
    motion = rig.motion
    motion.phase = phase
    motion.cfg.update(joint_velocity_rad_s=1.5, joint_acceleration_rad_s2=3.)
    planned_path(rig, waypoints=np.linspace(0., 1.2, 65))
    assert motion.state == 'VALIDATING'
    plan = motion.plan
    uniform = plan_grasp_trajectory(plan.positions, 1.2, 2.4, local_retiming=False)
    if phase == 'approach':
        assert plan.duration < uniform.duration
    else:
        np.testing.assert_allclose(plan.times, uniform.times, rtol=0., atol=1e-12)
    np.testing.assert_array_equal(motion.check_positions, plan.validation_positions(.02))
    assert not rig.preparation and not rig.feedback.motion.requests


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


def test_validation_refills_on_reply_and_waits_for_every_sample(rig):
    motion = rig.motion
    deadline = motion.deadline
    planned_path(rig, waypoints=np.linspace(0., .4, 80))
    samples = motion.plan.validation_positions(max_joint_step=.02)
    requests = motion.validity.requests
    assert len(requests) == motion.validation_window == 8
    # Delay the first response until all later samples have been checked.
    for index in range(1, len(samples)):
        assert len(motion.pending) == min(8, len(samples) - index + 1)
        requests[index][1].set_result(GetStateValidity.Response(valid=True))
    np.testing.assert_array_equal([req.robot_state.joint_state.position for req, _ in requests], samples)
    motion.tick()
    assert motion.state == 'VALIDATING' and motion.deadline == deadline
    requests[0][1].set_result(GetStateValidity.Response(valid=True))
    motion.tick()
    assert motion.state == 'READY_TO_PREPARE'
    assert not rig.preparation and not rig.feedback.motion.requests


@pytest.mark.parametrize('event', ['stop', 'timeout', 'invalid'])
def test_interrupted_validation_cancels_outstanding_checks(rig, event):
    motion = rig.motion
    planned_path(rig, waypoints=np.linspace(0., .4, 80))
    requests = motion.validity.requests
    if event == 'stop':
        motion.node.stopping = lambda: True
    elif event == 'timeout':
        motion.deadline = 0.
    requests[0][1].set_result(GetStateValidity.Response(valid=event != 'invalid'))
    assert len(requests) == motion.validation_window
    motion.tick()
    motion.tick()
    assert not motion.pending and all(f.cancelled() for _, f in requests[1:])
    assert len(rig.results) == 1 and rig.results[0][0] is False
    reason = rig.results[0][1]
    if event == 'timeout':
        assert 'Grasp timed out in VALIDATING' in reason
        assert f'passed=1/{len(motion.check_positions)}, sent=8, pending=7' in reason
    elif event == 'invalid':
        assert 'failed MoveIt state validity check at sample 1/' in reason
    else:
        assert reason == 'Stop requested'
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


@pytest.mark.parametrize('angle,expected', [
    (0, 0), (89, 89), (90, 90), (-90, -90), (91, -89), (-120, 60),
    (179, -1), (-179, 1), (180, 0),
])
def test_grasp_reverses_only_the_local_symmetric_axis(angle, expected):
    from sn_control.grasp_motion import nearest_grasp_rotation

    current = Rotation.from_euler('xyz', [178, 6, 156], degrees=True)
    target = current * Rotation.from_euler('z', angle, degrees=True)
    result = nearest_grasp_rotation(current, target)
    np.testing.assert_allclose(result.as_matrix()[:, 2], target.as_matrix()[:, 2], atol=1e-10)
    np.testing.assert_allclose((current.inv() * result).as_rotvec(),
                               [0., 0., np.deg2rad(expected)], atol=1e-10)


def test_large_wrist_motion_replans_same_xyz_before_gripper_preparation(rig):
    motion = rig.motion
    original = motion.cartesian.requests[-1][0]
    planned_path(rig, waypoints=np.linspace(0., np.deg2rad(169), 24))
    assert motion.state == 'PLANNING' and len(motion.cartesian.requests) == 2
    assert not motion.validity.requests and not rig.preparation and not rig.feedback.motion.requests
    alternate = motion.cartesian.requests[-1][0]
    assert original.start_state == alternate.start_state
    for first, second in zip(original.waypoints, alternate.waypoints):
        assert first.position == second.position
        assert abs(second.orientation.z) == pytest.approx(1.)
    planned_path(rig, waypoints=np.linspace(0., np.deg2rad(-11), 7))
    assert motion.state == 'VALIDATING'
    assert motion.target_rotation.magnitude() == pytest.approx(np.pi)


def test_neither_wrist_path_within_limit_fails_before_motion(rig):
    for direction in (1, -1):
        planned_path(rig, waypoints=np.linspace(0., direction*1.9, 12))
    rig.motion.tick()
    assert len(rig.motion.cartesian.requests) == 2
    assert not rig.results[0][0] and '90 deg' in rig.results[0][1]
    assert not rig.preparation and not rig.feedback.motion.requests


def complete_motion(rig, accepted, xyz, rotation):
    outcome = Future()
    accepted.set_result(SimpleNamespace(accepted=True, get_result_async=lambda: outcome))
    outcome.set_result(SimpleNamespace(status=GoalStatus.STATUS_SUCCEEDED, result=FollowJointTrajectory.Result()))
    motion = rig.motion
    rig.feedback.joints = motion.plan.positions[-1].copy()
    rig.feedback.reference = (rig.feedback.joints.copy(), np.zeros(6), np.zeros(6))
    motion.current_pose = lambda min_stamp=0: (xyz.copy(), rotation)
    motion.tick()


def validate_after_pick(rig):
    motion = rig.motion
    start = rig.feedback.joints[0]
    planned_path(rig, waypoints=np.linspace(start, start + .1, 5))
    for _, future in motion.validity.requests:
        if not future.done():
            future.set_result(GetStateValidity.Response(valid=True))
    motion.tick()
    assert motion.state == 'READY_TO_EXECUTE'
    motion.tick()
    assert motion.state == 'EXECUTING' and rig.preparation == ['done']
    return rig.feedback.motion.requests[-1][1]


def as_rotation(pose):
    q = pose.orientation
    return Rotation.from_quat([q.x, q.y, q.z, q.w])


@pytest.mark.parametrize('angle', [0., 55., -89., 350.])
def test_lift_recovers_world_orientation_in_one_continuous_goal(rig, angle):
    motion = rig.motion
    startup = Rotation.from_euler('xyz', [176., 1., -10.], degrees=True)
    grasp = startup * Rotation.from_euler('z', angle, degrees=True)
    motion.startup_rotation, motion.target_rotation = startup, grasp
    _, accepted = validated_goal(rig)
    pickup = motion.target.copy()
    complete_motion(rig, accepted, pickup, grasp)
    assert motion.start_lift()
    motion.set_state('READY_TO_PLAN')
    motion.tick()
    request = motion.cartesian.requests[-1][0]
    assert request.avoid_collisions and len(request.waypoints) > 1
    raised = pickup + [0., 0., .065]
    last = grasp
    for i, waypoint in enumerate(request.waypoints, 1):
        u = i / len(request.waypoints)
        p = waypoint.position
        np.testing.assert_allclose([p.x, p.y, p.z], pickup + u * (raised - pickup))
        step = as_rotation(waypoint)
        assert (last.inv() * step).magnitude() <= .1 + 1e-9
        expected = startup * Rotation.from_euler('z', (1-u) * ((angle+180.) % 360. - 180.), degrees=True)
        assert (step.inv() * expected).magnitude() < 1e-10
        last = step

    accepted = validate_after_pick(rig)
    points = rig.feedback.motion.requests[-1][0].trajectory.points
    assert all(np.linalg.norm(point.velocities) > 0. for point in points[1:-1])
    complete_motion(rig, accepted, pickup, startup)
    assert motion.phase == 'lift' and motion.state == 'CONFIRMING_ARRIVAL'
    # A one-degree error would pass the approach tolerance, but not the lift tolerance.
    motion.current_pose = lambda min_stamp=0: (raised, startup * Rotation.from_euler('z', 1., degrees=True))
    motion.tick()
    assert motion.state == 'CONFIRMING_ARRIVAL' and len(rig.results) == 1
    motion.current_pose = lambda min_stamp=0: (raised, startup)
    motion.tick()
    assert not motion.active and len(rig.results) == 2 and rig.results[-1][0]
    assert len(motion.cartesian.requests) == len(rig.feedback.motion.requests) == 2
    assert rig.preparation == ['done']


def test_stop_during_lift_planning_never_sends_another_goal(rig):
    motion = rig.motion
    _, accepted = validated_goal(rig)
    complete_motion(rig, accepted, motion.target, motion.target_rotation)
    assert motion.start_lift()
    motion.set_state('READY_TO_PLAN')
    motion.tick()
    planned_path(rig, waypoints=np.linspace(.04, .1, 5))
    motion.node.stopping = lambda: True
    motion.tick()
    assert not motion.active and rig.results[-1] == (False, 'Stop requested')
    assert len(rig.feedback.motion.requests) == 1
    assert rig.preparation == ['done']
