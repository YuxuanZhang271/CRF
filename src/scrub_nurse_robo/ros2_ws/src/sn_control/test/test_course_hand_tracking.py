"""独立离线测试课程 PBVS 适配器；不连接 ROS 图或机器人。"""

from concurrent.futures import Future
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch

import numpy as np
import pytest


def stamp(seconds=0.):
    seconds, nanos = divmod(round(seconds*1e9), 1_000_000_000)
    return NS(sec=seconds, nanosec=nanos)


class Pose:
    def __init__(self):
        self.header = NS(stamp=stamp(), frame_id='')
        self.pose = NS(position=NS(x=0., y=0., z=0.), orientation=NS(x=0., y=0., z=0., w=1.))


class Message:
    def __init__(self, data=None):
        self.data = data


class Point:
    def __init__(self):
        self.positions, self.velocities, self.accelerations, self.time_from_start = [], [], [], stamp()


class IKRequest:
    def __init__(self):
        self.ik_request = NS(group_name='', ik_link_name='', avoid_collisions=False, timeout=stamp(),
            robot_state=NS(joint_state=NS(name=[], position=[])), pose_stamped=Pose())


class CartesianRequest:
    def __init__(self):
        self.header = NS()
        self.start_state = NS(joint_state=NS())
        self.waypoints = []


class Client:
    def __init__(self):
        self.ready, self.calls, self.requests, self.error = True, [], [], None

    def service_is_ready(self):
        return self.ready

    def call_async(self, request):
        if self.error:
            raise self.error
        future = Future()
        self.calls.append(future)
        self.requests.append(request)
        return future


class Motion(Client):
    server_is_ready = Client.service_is_ready
    send_goal_async = Client.call_async


class Configuration(Client):
    def __init__(self):
        super().__init__()
        self.values = [NS(type=1, bool_value=True), NS(type=4, string_value='splines'), NS(type=1, bool_value=False)]

    def call_async(self, request):
        future = super().call_async(request)
        future.set_result(NS(values=self.values))
        return future


class Handle:
    def __init__(self):
        self.accepted, self.cancel_calls = True, 0
        self.result, self.cancel = Future(), Future()

    def get_result_async(self):
        return self.result

    def cancel_goal_async(self):
        self.cancel_calls += 1
        return self.cancel


class Node:
    def __init__(self, now):
        self.now = now
        self.parameters = {'release_after_delivery': True}
        self.ik, self.release, self.motion = Client(), Client(), Motion()
        self.fk, self.cartesian = Client(), Client()
        self.configuration = Configuration()
        self.published, self.logs = {}, []

    def declare_parameter(self, name, default):
        self.parameters.setdefault(name, default)

    def add_on_set_parameters_callback(self, callback):
        self.validate_parameters = callback

    def get_parameter(self, name):
        return NS(value=self.parameters[name])

    def get_clock(self):
        return NS(now=lambda: NS(nanoseconds=round(self.now[0]*1e9), to_msg=lambda: stamp(self.now[0])))

    def get_logger(self):
        return NS(info=self.logs.append, warning=lambda message, **kwargs: self.logs.append(message), error=self.logs.append)

    def create_client(self, kind, topic):
        if topic == '/compute_fk':
            return self.fk
        if topic == '/compute_ik':
            return self.ik
        if topic == '/compute_cartesian_path':
            return self.cartesian
        return self.configuration if topic.endswith('/get_parameters') else self.release

    def create_publisher(self, kind, topic, qos):
        return NS(publish=self.published.setdefault(topic, []).append)

    def create_subscription(self, *args):
        return None

    def create_service(self, *args):
        return None

    def create_timer(self, *args, **kwargs):
        return None


def load_tracker():
    modules = {}
    def module(name, **values):
        result = ModuleType(name)
        result.__dict__.update(values)
        modules[name] = result
        return result
    module('rclpy', time=NS(Time=lambda: None))
    module('rclpy.action', ActionClient=lambda node, *args: node.motion)
    module('rclpy.clock', Clock=lambda **kw: None, ClockType=NS(STEADY_TIME=1))
    module('rclpy.qos', QoSProfile=lambda **kw: None, DurabilityPolicy=NS(TRANSIENT_LOCAL=1))
    module('action_msgs.msg', GoalStatus=NS(STATUS_SUCCEEDED=4, STATUS_CANCELED=5))
    module('action_msgs.srv', CancelGoal=NS(Response=NS(ERROR_NONE=0, ERROR_GOAL_TERMINATED=3)))  # 保留真实取消响应码语义
    module('control_msgs.action', FollowJointTrajectory=NS(Goal=lambda: NS(trajectory=NS(joint_names=[], points=[]))))
    module('control_msgs.msg', JointTrajectoryControllerState=object)
    module('geometry_msgs.msg', PoseStamped=Pose, Pose=lambda: Pose().pose)
    module('moveit_msgs.srv', GetPositionFK=NS(Request=lambda: NS(header=NS(), robot_state=NS(joint_state=NS()))),
           GetPositionIK=NS(Request=IKRequest), GetCartesianPath=NS(Request=CartesianRequest))
    module('sensor_msgs.msg', JointState=object)
    module('std_msgs.msg', Bool=Message, String=Message, Float64=Message)
    module('rcl_interfaces.srv', GetParameters=NS(Request=lambda: NS(names=[])))
    module('rcl_interfaces.msg', ParameterType=NS(PARAMETER_BOOL=1, PARAMETER_STRING=4, PARAMETER_DOUBLE_ARRAY=8),
           SetParametersResult=NS)
    module('std_srvs.srv', Trigger=NS(Request=NS))
    module('tf2_ros', Buffer=NS, TransformListener=lambda *a: None, TransformException=type('TransformException', (Exception,), {}))
    module('trajectory_msgs.msg', JointTrajectoryPoint=Point)
    path = Path(__file__).resolve().parents[1] / 'sn_control'
    math_spec = importlib.util.spec_from_file_location('sn_control.course_pbvs', path/'course_pbvs.py')
    math_module = importlib.util.module_from_spec(math_spec)
    math_spec.loader.exec_module(math_module)
    modules['sn_control.course_pbvs'] = math_module
    continuous_spec = importlib.util.spec_from_file_location('sn_control.continuous_trajectory', path/'continuous_trajectory.py')
    continuous_module = importlib.util.module_from_spec(continuous_spec)
    continuous_spec.loader.exec_module(continuous_module)
    modules['sn_control.continuous_trajectory'] = continuous_module
    grasp_spec = importlib.util.spec_from_file_location('sn_control.grasp_trajectory', path/'grasp_trajectory.py')
    grasp_module = importlib.util.module_from_spec(grasp_spec)
    grasp_spec.loader.exec_module(grasp_module)
    modules['sn_control.grasp_trajectory'] = grasp_module
    spec = importlib.util.spec_from_file_location('course_hand_tracker_under_test', path/'course_hand_tracking.py')
    result = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(result)
    return result


@pytest.fixture
def rig(monkeypatch):
    module = load_tracker()
    now = [100.]
    monkeypatch.setattr(module, 'time', NS(monotonic=lambda: now[0]))
    node, finished = Node(now), []
    tracker = module.CourseHandTracker(node, lambda: finished.append(True))
    pose = np.eye(4)
    pose[2, 3] = .2
    def measured_pose():
        tracker.tcp_stamp = round(now[0]*1e9)
        return pose.copy()
    tracker.current_pose = measured_pose
    feedback(tracker, now)
    reference(tracker, now)
    tracker.scaling_callback(Message(100.))
    return NS(module=module, now=now, node=node, tracker=tracker, finished=finished)


def feedback(tracker, now, speed=0.):
    tracker.joint_callback(NS(header=NS(stamp=stamp(now[0])), name=list(tracker_module_joints()),
        position=[-1., -1.5, 1., -1., .2, .3], velocity=[speed]*6))


def reference(tracker, now, speed=0., acceleration=0., position=None):
    names = list(reversed(tracker_module_joints()))
    q = tracker.joints if position is None else np.asarray(position)
    values = dict(zip(tracker_module_joints(), q))
    tracker.reference_callback(NS(header=NS(stamp=stamp(now[0])), joint_names=names,
        reference=NS(positions=[values[name] for name in names], velocities=[speed]*6,
                     accelerations=[acceleration]*6)))


def tracker_module_joints():
    return ('shoulder_pan_joint', 'shoulder_lift_joint', 'elbow_joint', 'wrist_1_joint', 'wrist_2_joint', 'wrist_3_joint')


def hand(tracker, now, point=(.1, 0., 0.)):
    msg = Pose()
    msg.header.frame_id, msg.header.stamp = 'world', stamp(now[0])
    msg.pose.position.x, msg.pose.position.y, msg.pose.position.z = point
    tracker.hand_callback(msg)
    return msg


def start(rig, point=(.1, 0., 0.)):
    msg = hand(rig.tracker, rig.now, point)
    assert rig.tracker.request_start(msg)
    rig.tracker.tick()


def solve_ik(rig, delta=.01):
    names = list(reversed(tracker_module_joints()))
    q = dict(zip(tracker_module_joints(), rig.tracker.joints+delta))
    rig.node.ik.calls[-1].set_result(NS(error_code=NS(val=1),
        solution=NS(joint_state=NS(name=names, position=[q[name] for name in names]))))


def accept(rig, index=-1):
    handle = Handle()
    rig.node.motion.calls[index].set_result(handle)
    return handle


def terminal(handle, canceled=False, code=0, status=None):
    handle.result.set_result(NS(status=status if status is not None else (5 if canceled else 4),
                               result=NS(error_code=code, error_string='test result')))


def advance(rig, seconds, point=(.1, 0., 0.), speed=0., scaling=100.):
    rig.now[0] += seconds
    feedback(rig.tracker, rig.now, speed)
    reference(rig.tracker, rig.now, speed)
    rig.tracker.scaling_callback(Message(scaling))
    if point is not None:
        hand(rig.tracker, rig.now, point)
    rig.tracker.tick()


def test_waits_for_new_hand_instead_of_reusing_idle_cache(rig):
    hand(rig.tracker, rig.now)
    assert rig.tracker.request_start()
    rig.tracker.tick()
    assert rig.tracker.state == 'WAITING_HAND'
    assert not rig.node.ik.calls
    advance(rig, .1)
    assert rig.tracker.state == 'TRACKING'
    assert len(rig.node.ik.calls) == 1


def test_initial_hand_wait_times_out_without_motion(rig):
    assert rig.tracker.request_start()
    advance(rig, 5.1, point=None)
    rig.tracker.tick()
    assert rig.finished == [True]
    assert rig.node.published['/delivery/state'][-1].data == 'FAILED'
    assert not rig.node.motion.calls


def test_course_step_ik_seed_and_finite_single_endpoint_goal(rig):
    start(rig)
    request = rig.node.ik.requests[-1].ik_request
    assert request.avoid_collisions
    assert request.group_name == 'ur5e_arm' and request.ik_link_name == 'tcp'
    assert request.pose_stamped.pose.position.x == pytest.approx(.02)
    assert request.pose_stamped.pose.position.z == pytest.approx(.2)
    assert request.pose_stamped.pose.orientation.w == pytest.approx(1.)
    assert request.robot_state.joint_state.position == rig.tracker.joints.tolist()
    solve_ik(rig)
    goal = rig.node.motion.requests[-1].trajectory
    assert goal.joint_names == list(tracker_module_joints())
    assert len(goal.points) == 1
    assert np.allclose(goal.points[-1].positions, rig.tracker.joints+.01)
    assert goal.points[0].velocities == [0.]*6
    assert goal.points[0].accelerations == [0.]*6
    times = [p.time_from_start.sec+p.time_from_start.nanosec/1e9 for p in goal.points]
    assert times[0] >= rig.tracker.cfg['trajectory_min_duration_sec']


def test_vertical_down_disabled_preserves_measured_tcp_orientation(rig):
    current = rig.tracker.current_pose()  # 构造倾斜的实测 TCP
    current[:3, :3] = rig.module.Rotation.from_euler('xyz', [.4, -.7, 1.2]).as_matrix()  # 验证关闭选项不强制朝下
    rig.tracker.current_pose = lambda: current.copy()  # 使用独立离线反馈
    start(rig)  # 默认关闭，沿用旧行为
    q = rig.node.ik.requests[-1].ik_request.pose_stamped.pose.orientation  # 读取实际请求给 IK 的姿态
    result = rig.module.Rotation.from_quat([q.x, q.y, q.z, q.w]).as_matrix()  # 转为矩阵以避开四元数符号等价
    assert np.allclose(result, current[:3, :3])  # 不能因新选项改变原有朝向


def test_vertical_down_rotates_in_limited_steps_and_requires_orientation_before_release(rig):
    rig.tracker.cfg['keep_vertical_down'] = True  # 开启可选垂直目标
    start(rig, point=(0., 0., 0.))  # 位置已经到位，但实测 TCP +Z 朝上
    q = rig.node.ik.requests[-1].ik_request.pose_stamped.pose.orientation  # 应先请求旋转，不能直接释放
    step = rig.module.Rotation.from_quat([q.x, q.y, q.z, q.w])  # PBVS 已限步的姿态
    assert step.magnitude() == pytest.approx(rig.tracker.cfg['max_rotation_step_rad'])  # 单步最多五度
    assert not rig.node.release.calls  # 姿态未到位不能释放
    rig.node.ik.calls[-1].set_result(NS(error_code=NS(val=-31)))  # 结束模拟 IK 请求，不向实际硬件发运动
    current = rig.tracker.current_pose()  # 模拟后来已经到达朝下姿态
    current[:3, :3] = rig.tracker.downward_orientation  # 使用本轮确定的完整目标旋转
    def measured_pose():
        rig.tracker.tcp_stamp = round(rig.now[0]*1e9)
        return current.copy()
    rig.tracker.current_pose = measured_pose
    for _ in range(4):
        advance(rig, 1., point=(0., 0., 0.))  # 满足原有手部稳定与停稳条件
    assert rig.tracker.state == 'RELEASING' and len(rig.node.release.calls) == 1  # 姿态满足后才释放


def test_vertical_down_target_survives_pause_and_is_recaptured_next_session(rig):
    rig.tracker.cfg['keep_vertical_down'] = True  # 为本轮固定一份朝下姿态
    start(rig)  # 第一次初始化
    original = rig.tracker.downward_orientation.copy()  # 保存本轮目标
    rig.tracker.pause('test')  # 模拟丢手，当前没有实际运动请求
    current = rig.tracker.current_pose()  # 模拟恢复时的朝向已改变
    current[:3, :3] = rig.module.Rotation.from_euler('xyz', [np.pi, 0., .7]).as_matrix()  # 已朝下但水平朝向不同
    rig.tracker.current_pose = lambda: current.copy()  # 提供新的实测姿态
    advance(rig, .05)
    advance(rig, .05)
    assert rig.tracker.state == 'TRACKING'
    assert np.array_equal(rig.tracker.downward_orientation, original)  # 同一轮不能重新选目标造成跳变
    rig.tracker.stop('CANCELED', 'test')  # 结束本轮，不执行运动
    rig.tracker.tick()  # 完成取消收尾
    start(rig)  # 新一轮重新从实测朝向计算
    assert np.allclose(rig.tracker.downward_orientation, current[:3, :3])  # 不复用上一轮的水平朝向


def test_pending_acceptance_blocks_new_send_but_active_goal_allows_replanning(rig):
    start(rig)
    solve_ik(rig)
    advance(rig, .1, point=(.2, 0., 0.))
    assert len(rig.node.ik.calls) == len(rig.node.motion.calls) == 1
    handle = accept(rig)
    advance(rig, .1, point=(-.2, 0., 0.), speed=.1)
    assert len(rig.node.ik.calls) == 2
    assert rig.node.ik.requests[-1].ik_request.pose_stamped.pose.position.x == pytest.approx(-.02)
    assert not rig.tracker.actual_stopped(rig.now[0])
    solve_ik(rig)
    assert len(rig.node.motion.calls) == 2
    assert handle.cancel_calls == 0  # 正常重定向不能先取消旧目标使机械臂停住


def test_stale_ik_cannot_send_after_stop_or_new_session(rig):
    start(rig)
    old = rig.node.ik.calls[-1]
    rig.tracker.stop('CANCELED', 'test')
    rig.tracker.tick()
    assert rig.finished == [True]
    start(rig)
    old.set_result(NS(error_code=NS(val=1), solution=NS(joint_state=NS(name=[], position=[]))))
    assert not rig.node.motion.calls
    assert rig.tracker.ik_future is rig.node.ik.calls[-1]


def test_late_action_accept_after_stop_is_canceled_and_owned_until_result(rig):
    start(rig)
    solve_ik(rig)
    rig.tracker.stop('CANCELED', 'test')
    advance(rig, 3.1)
    assert rig.tracker.state == 'FAULT' and not rig.finished
    handle = accept(rig)
    assert handle.cancel_calls == 1
    rig.tracker.tick()
    assert not rig.finished
    terminal(handle, canceled=True)
    rig.tracker.tick()
    assert rig.finished == [True]
    assert rig.node.published['/delivery/state'][-1].data == 'CANCELED'


def test_missing_frame_debounce_cancel_and_resume_after_actual_stop(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    for _ in range(4):
        rig.tracker.visibility_callback(Message(False))
    assert rig.tracker.state == 'TRACKING'
    rig.tracker.visibility_callback(Message(False))
    # Both actual and commanded states are already stationary here.
    assert rig.tracker.state == 'PAUSED' and handle.cancel_calls == 1
    advance(rig, .1, speed=.1)
    assert rig.tracker.state == 'PAUSED'
    terminal(handle, canceled=True)
    rig.tracker.visibility_callback(Message(True))
    advance(rig, .1, speed=.1)
    assert rig.tracker.state == 'PAUSED'
    advance(rig, .1)
    assert rig.tracker.state == 'TRACKING'


def test_one_miss_discards_inflight_ik_and_visibility_alone_cannot_restart(rig):
    start(rig)
    t = rig.tracker
    t.visibility_callback(Message(False))
    solve_ik(rig)
    t.visibility_callback(Message(True))
    advance(rig, .06, point=None)
    assert len(rig.node.ik.calls) == 1 and not rig.node.motion.calls
    assert t.slowdown_since is None and t.stable_samples == 0
    advance(rig, .03)
    assert len(rig.node.ik.calls) == 2 and t.ramp_duration == .8


def start_slowdown(rig):
    start(rig)
    solve_ik(rig, delta=.2)
    old = accept(rig)
    t = rig.tracker
    t.cfg['hand_missing_frames'] = 8
    for _ in range(2):
        t.visibility_callback(Message(False))
        advance(rig, .035, point=None, speed=.2)
    assert t.state == 'TRACKING' and t.slowdown_since is not None
    assert len(rig.node.ik.calls) == 1 and len(rig.node.motion.calls) == 2
    assert not old.cancel_calls
    np.testing.assert_allclose(t.goals[2]['target'], t.joints+.03)
    brake = accept(rig)
    terminal(old, canceled=True, code=-1)
    return brake


def test_short_loss_splices_from_moving_reference_after_two_fresh_poses(rig, monkeypatch):
    brake = start_slowdown(rig)
    t = rig.tracker
    t.visibility_callback(Message(True))
    advance(rig, .04, point=(-.1, 0., 0.), speed=.18)
    hand(t, rig.now, (-.1, 0., 0.))  # 重复的采集时间不能充当第二帧
    t.tick()
    assert t.valid_samples == 1 and len(rig.node.ik.calls) == 1
    assert t.filtered_hand[0] == pytest.approx(-.1)
    advance(rig, .04, point=(-.1, 0., 0.), speed=.15)
    assert len(rig.node.ik.calls) == 2 and t.slowdown_since is None
    assert rig.node.ik.requests[-1].ik_request.pose_stamped.pose.position.x < 0.
    planner, curves = rig.module.plan_quintic, []
    def capture(*args):
        curves.append(planner(*args))
        return curves[-1]
    monkeypatch.setattr(rig.module, 'plan_quintic', capture)
    rig.now[0] += .01
    reference(t, rig.now, speed=.14, acceleration=-.8)
    solve_ik(rig, delta=-.04)
    np.testing.assert_allclose(curves[0].sample(0.), t.reference)
    assert t.ramp_duration == .3 and not brake.cancel_calls
    assert not rig.node.release.calls and t.goals[2]['superseded']


def test_intermittent_loss_does_not_replan_brake_or_resume_on_isolated_samples(rig):
    brake = start_slowdown(rig)
    t = rig.tracker
    for _ in range(2):
        t.visibility_callback(Message(True))
        advance(rig, .03, speed=.15)
        t.visibility_callback(Message(False))
        advance(rig, .03, point=None, speed=.1)
    assert t.stable_samples == 0 and len(rig.node.ik.calls) == 1
    for _ in range(7):
        t.visibility_callback(Message(False))
    t.tick()
    assert t.state == 'BRAKING' and len(rig.node.motion.calls) == 2
    assert not brake.cancel_calls
    terminal(brake)
    advance(rig, .05, point=None)
    assert t.state == 'PAUSED' and not rig.node.release.calls


def test_no_new_pose_triggers_early_slowdown_and_stop_remains_immediate(rig):
    start(rig)
    solve_ik(rig, delta=.2)
    old = accept(rig)
    advance(rig, .21, point=None, speed=.2)
    t = rig.tracker
    assert t.slowdown_since is not None and t.stable_samples == 0
    assert len(rig.node.ik.calls) == 1 and len(rig.node.motion.calls) == 2
    t.stop('CANCELED', 'Stop requested')
    brake = accept(rig)
    assert t.state == 'STOPPING' and old.cancel_calls == brake.cancel_calls == 1
    assert not rig.node.release.calls


def test_adaptive_filter_attenuates_jitter_but_stability_uses_measurements(rig):
    t = rig.tracker
    start(rig, point=(0., 0., 0.))
    advance(rig, .033, point=(.004, 0., 0.))
    assert 0 < t.filtered_hand[0] < .002
    assert t.hand[0] == pytest.approx(.004)
    advance(rig, .033, point=(.021, 0., 0.))
    assert t.filtered_hand[0] < t.cfg['hand_stable_radius_m']
    assert t.stable_samples == 1 and t.stable_anchor[0] == pytest.approx(.021)
    advance(rig, .033, point=(.12, 0., 0.))
    assert t.filtered_hand[0] > .115


def test_final_lock_uses_raw_palm_and_not_filtered_estimate(rig):
    t = rig.tracker
    t.cfg['hand_stable_hold_sec'] = .09
    t.cfg['offset'] = [.1, 0., .1]
    rig.node.parameters['delivery_final_offset'] = [0., 0., .1]
    start(rig, point=(-.1, 0., .1))
    for x in (-.1, -.1, -.096):
        advance(rig, .033, point=(x, 0., .1))
    assert t.state == 'FINAL_APPROACH' and t.filtered_hand[0] < -.096
    assert t.final_pose[0, 3] == pytest.approx(-.096)


def lose_while_moving(rig, pending=False):
    start(rig)
    solve_ik(rig, delta=.2)
    handle = None if pending else accept(rig)
    rig.now[0] += .06
    feedback(rig.tracker, rig.now, speed=.2)
    reference(rig.tracker, rig.now, speed=.2, acceleration=.1)
    for _ in range(5):
        rig.tracker.visibility_callback(Message(False))
    assert rig.tracker.state == 'BRAKING'
    rig.tracker.tick()
    return handle


@pytest.mark.parametrize('pending', [False, True])
def test_moving_hand_loss_replaces_once_and_waits_for_new_observation(rig, pending):
    old = lose_while_moving(rig, pending)
    if pending:
        assert len(rig.node.motion.calls) == 1
        old = accept(rig)
        rig.tracker.tick()
    assert len(rig.node.motion.calls) == 2 and not old.cancel_calls
    point = rig.node.motion.requests[-1].trajectory.points[0]
    assert point.time_from_start.nanosec == 300000000
    np.testing.assert_allclose(point.positions, rig.tracker.joints + .2*.3/2 + .1*.3**2/12)
    assert point.velocities == point.accelerations == [0.]*6
    braking = accept(rig)
    terminal(old, canceled=True, code=-1)
    rig.tracker.visibility_callback(Message(True))
    advance(rig, .1, speed=.1)
    assert rig.tracker.state == 'BRAKING' and rig.tracker.hand is None
    terminal(braking)
    advance(rig, .1, speed=.05)
    assert rig.tracker.state == 'BRAKING'
    advance(rig, .1, point=None)
    assert rig.tracker.state == 'PAUSED' and not braking.cancel_calls
    advance(rig, .05, point=None)
    assert rig.tracker.state == 'PAUSED'
    advance(rig, .05)
    assert rig.tracker.state == 'PAUSED'  # 单帧恢复不能触发反复起停
    advance(rig, .05)
    assert rig.tracker.state == 'TRACKING' and len(rig.node.motion.calls) == 2


def test_braking_does_not_delay_explicit_stop(rig):
    old = lose_while_moving(rig)
    braking = accept(rig)
    rig.tracker.stop('CANCELED', 'Stop requested')
    assert rig.tracker.state == 'STOPPING'
    assert old.cancel_calls == braking.cancel_calls == 1
    assert not rig.node.release.calls


def test_slow_brake_starts_hand_wait_only_after_terminal_and_fresh_standstill(rig):
    old = lose_while_moving(rig)
    braking = accept(rig)
    terminal(old, canceled=True, code=-1)
    advance(rig, 3.2, point=None, speed=.05, scaling=8.)
    assert rig.tracker.state == 'BRAKING' and not braking.cancel_calls
    terminal(braking)
    rig.tracker.tick()
    assert rig.tracker.state == 'BRAKING'
    advance(rig, .1, point=None, scaling=8.)
    assert rig.tracker.state == 'PAUSED' and rig.tracker.loss_since == rig.now[0]
    advance(rig, 2.9, point=None)
    assert rig.tracker.state == 'PAUSED'
    advance(rig, .2, point=None)
    assert rig.tracker.state == 'STOPPING'


def test_braking_near_endpoint_keeps_finite_goal(rig):
    start(rig)
    solve_ik(rig, delta=.01)
    old = accept(rig)
    advance(rig, rig.tracker.goals[1]['duration'] - .25, point=None, speed=.06)
    rig.tracker.pause('lost')
    rig.tracker.tick()
    assert rig.tracker.state == 'BRAKING' and not old.cancel_calls and len(rig.node.motion.calls) == 1
    terminal(old)
    advance(rig, .2, point=None)
    assert rig.tracker.state == 'PAUSED'


def test_pause_after_endpoint_success_waits_for_result_without_racing_cancel(rig):
    start(rig)  # 模拟日志中的“控制器已经到位，结果尚未发布”窗口
    solve_ik(rig)
    handle = accept(rig)
    record = next(iter(rig.tracker.goals.values()))  # 保存该目标实际终点
    target = record['target'].copy()
    rig.now[0] += .1  # 提供更新的终点反馈
    rig.tracker.joint_callback(NS(header=NS(stamp=stamp(rig.now[0])), name=list(tracker_module_joints()), position=target.tolist(), velocity=[0.]*6))
    reference(rig.tracker, rig.now, position=target)  # 参考位置、速度、加速度都已到终点
    rig.tracker.pause('lost hand after success')
    assert handle.cancel_calls == 0 and len(rig.tracker.goals) == 1  # 不再把等待中的成功目标改成 CANCELING，也不假定已经完成
    terminal(handle)  # 控制器正常发布成功结果
    advance(rig, .1, point=None)  # 暂停保留，等待重新见手
    assert not rig.tracker.goals and rig.tracker.state == 'PAUSED'


def test_cancel_already_terminal_response_releases_only_after_actual_stop(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    rig.tracker.stop('CANCELED', 'test')
    handle.cancel.set_result(NS(return_code=3))  # 服务端确认该目标已终止，不是普通取消接受
    advance(rig, .1, speed=.1, point=None)  # 实际还在运动时必须继续占用
    assert not rig.tracker.goals and not rig.finished
    advance(rig, .1, point=None)  # 真实停稳后才完成
    assert rig.finished == [True]


def test_cancel_acceptance_alone_is_not_terminal_proof(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    rig.tracker.stop('CANCELED', 'test')
    handle.cancel.set_result(NS(return_code=0))  # 只接受取消，控制器尚未确认终态
    advance(rig, 3.1, point=None)
    assert rig.tracker.state == 'FAULT' and not rig.finished and rig.tracker.goals  # 不因肉眼停住或等待超时强制放行


def test_cancel_transport_error_is_retried_while_paused(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    rig.tracker.pause('lost')
    failed = handle.cancel
    handle.cancel = Future()  # 下一次取消可以获得新的响应
    failed.set_exception(RuntimeError('temporary transport error'))
    advance(rig, .1, point=None)
    assert handle.cancel_calls == 1  # 有重试间隔，不刷请求
    advance(rig, .5, point=None)
    assert handle.cancel_calls == 2 and rig.tracker.goals  # 重试不意味着已经停止
    terminal(handle, canceled=True)
    advance(rig, .05)
    advance(rig, .1)
    assert rig.tracker.state == 'TRACKING'  # 恢复新观测后可以继续


def test_hand_loss_expires_and_cancel_deadline_is_not_extended(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    rig.tracker.pause('lost')
    canceled_at = rig.tracker.cancel_since
    advance(rig, 3.1, point=None)
    assert rig.tracker.state == 'STOPPING'
    assert rig.tracker.cancel_since == canceled_at
    rig.tracker.tick()
    assert rig.tracker.state == 'FAULT' and not rig.finished
    terminal(handle, canceled=True)
    rig.tracker.tick()
    assert rig.finished == [True]


def test_ik_network_timeout_does_not_wait_forever(rig):
    start(rig)
    advance(rig, .6)
    assert rig.tracker.state == 'STOPPING'
    assert 'IK response timeout' in rig.tracker.stop_outcome[1]
    rig.tracker.tick()
    assert rig.finished == [True]


def test_goal_response_exception_keeps_workflow_owned(rig):
    start(rig)
    solve_ik(rig)
    rig.node.motion.calls[-1].set_exception(RuntimeError('unknown acceptance'))
    advance(rig, 3.1)
    assert rig.tracker.state == 'FAULT'
    assert rig.tracker.active and not rig.finished


def test_execution_timeout_cancels_and_waits_for_terminal_result(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    advance(rig, rig.tracker.goals[1]['duration'] + rig.tracker.cfg['execution_margin_sec'] + .1)
    assert rig.tracker.state == 'STOPPING' and handle.cancel_calls == 1
    assert not rig.finished
    terminal(handle, canceled=True)
    rig.tracker.tick()
    assert rig.finished == [True]


def arrive_and_release(rig):
    start(rig, point=(0., 0., 0.))
    for _ in range(4):
        advance(rig, 1., point=(0., 0., 0.))
    assert rig.tracker.state == 'RELEASING'


def lock_handover(rig, offset=(0., 0., .1)):
    # Observed palm is (-.1, 0, .1), TCP begins at (0, 0, .2).
    rig.tracker.cfg['offset'] = [.1, 0., .1]
    rig.node.parameters['delivery_final_offset'] = list(offset)
    palm = (-.1, 0., .1)
    start(rig, palm)
    for _ in range(3):
        assert not rig.node.cartesian.calls and not rig.node.release.calls
        advance(rig, 1., point=palm)
    assert rig.tracker.state == 'FINAL_APPROACH'
    assert len(rig.node.cartesian.calls) == 1
    return rig.node.cartesian.requests[0]


def cartesian_reply(rig, fraction=1., delta=.1):
    q = rig.tracker.joints
    path = NS(joint_names=list(tracker_module_joints()),
              points=[NS(positions=row) for row in np.linspace(q, q+delta, 6)])
    rig.node.cartesian.calls[0].set_result(NS(error_code=NS(val=1), fraction=fraction,
                                             solution=NS(joint_trajectory=path)))
    advance(rig, .05, point=None)


def final_feedback(rig, error=0., speed=0., stale=False):
    t = rig.tracker
    rig.now[0] += .05
    t.joint_callback(NS(header=NS(stamp=stamp(rig.now[0])), name=list(tracker_module_joints()),
                        position=t.final_joints.tolist(), velocity=[speed]*6))
    reference(t, rig.now)
    t.scaling_callback(Message(100.))
    current = t.final_pose.copy()
    current[0, 3] += error
    t.tcp_stamp = t.terminal_proof[2] if stale else round(rig.now[0]*1e9)
    t.current_pose = lambda: current
    t.tick()


@pytest.mark.parametrize('height', [.1, .12])
def test_final_approach_locks_offset_and_verifies_tcp_without_vision(rig, height):
    request = lock_handover(rig, (0., 0., height))
    assert request.avoid_collisions and request.header.frame_id == 'world'
    assert request.link_name == 'tcp' and request.max_step == .005
    point = request.waypoints[0].position
    np.testing.assert_allclose([point.x, point.y, point.z], [-.1, 0., .1+height])
    rig.node.parameters['delivery_final_offset'] = [0., 0., .13]
    for _ in range(10):
        rig.tracker.visibility_callback(Message(False))
    hand(rig.tracker, [rig.now[0]+.01], (.4, .2, .6))
    cartesian_reply(rig)
    assert not rig.node.ik.calls and not rig.node.release.calls
    assert rig.tracker.state == 'FINAL_APPROACH'
    np.testing.assert_allclose(rig.tracker.final_pose[:3, 3], [-.1, 0., .1+height])
    points = rig.node.motion.requests[-1].trajectory.points
    assert len(points) == 6 and points[-1].velocities == points[-1].accelerations == [0.]*6
    times = [p.time_from_start.sec+p.time_from_start.nanosec*1e-9 for p in points]
    assert min(np.diff(times)) > 0 and times[-1] >= .1/.06 - 1e-8
    handle = accept(rig)
    advance(rig, 2., point=None, speed=.05)
    assert rig.tracker.state == 'FINAL_APPROACH' and not handle.cancel_calls
    terminal(handle)
    final_feedback(rig, speed=.05)
    final_feedback(rig, stale=True)
    final_feedback(rig, error=.01)
    assert not rig.node.release.calls
    final_feedback(rig)
    assert rig.tracker.state == 'RELEASING' and len(rig.node.release.calls) == 1


@pytest.mark.parametrize('case', ['partial', 'jump', 'response_timeout', 'stop', 'drift', 'rejected', 'expired'])
def test_final_approach_requires_valid_path_and_completion(rig, case):
    lock_handover(rig)
    if case == 'stop':
        rig.tracker.stop('CANCELED', 'Stop requested')
        assert rig.node.cartesian.calls[0].cancelled()
    elif case == 'response_timeout':
        advance(rig, .6, point=None)
    else:
        if case == 'drift':
            rig.tracker.final_start += .05
        cartesian_reply(rig, fraction=.85 if case == 'partial' else 1., delta=1. if case == 'jump' else .1)
        if case == 'rejected':
            rig.node.motion.calls[-1].set_result(NS(accepted=False))
        elif case == 'expired':
            handle = accept(rig)
            terminal(handle)
            advance(rig, 5., point=None)
    assert rig.tracker.state == 'STOPPING' and not rig.node.release.calls
    assert len(rig.node.motion.calls) == int(case in ('rejected', 'expired'))


def test_unachievable_final_deadline_keeps_grip_without_starting_motion(rig):
    lock_handover(rig)
    rig.tracker.cfg['final_speed_m_s'] = .01
    cartesian_reply(rig)
    assert rig.tracker.state == 'STOPPING'
    assert not rig.node.motion.calls and not rig.node.release.calls


def test_final_motion_stop_is_immediate(rig):
    lock_handover(rig)
    cartesian_reply(rig)
    handle = accept(rig)
    rig.node.stopping = lambda: True
    rig.tracker.tick()
    assert handle.cancel_calls == 1 and rig.tracker.state == 'STOPPING'
    assert not rig.node.release.calls


def test_offset_update_is_validated_and_applies_next_session(rig):
    def valid(xyz):
        return rig.node.validate_parameters([NS(name='delivery_final_offset', type_=NS(value=8), value=xyz)]).successful
    assert valid([0., 0., .12])
    for xyz in ([0., 0.], [0., 0., -.1], [1., 0., .1], [0., np.nan, .1]):
        assert not valid(xyz)
    start(rig)
    old = rig.tracker.cfg['final_offset'].copy()
    rig.node.parameters['delivery_final_offset'] = [0., 0., .12]
    assert rig.tracker.cfg['final_offset'] == old
    rig.tracker.stop('CANCELED', 'test')
    rig.tracker.tick()
    start(rig)
    assert rig.tracker.cfg['final_offset'] == [0., 0., .12]


def test_stable_hand_arrival_releases_once_after_actual_stop(rig):
    arrive_and_release(rig)
    assert not rig.node.motion.calls and len(rig.node.release.calls) == 1
    rig.node.release.calls[0].set_result(NS(success=True, message='released'))
    rig.tracker.tick()
    rig.tracker.tick()
    assert rig.finished == [True]
    assert rig.node.published['/delivery/state'][-1].data == 'SUCCEEDED'


def test_delivery_without_release_preserves_release_for_next_request(rig):
    msg = hand(rig.tracker, rig.now, (0., 0., 0.))
    assert rig.tracker.request_start(msg, release_tool=False)
    rig.tracker.tick()
    for _ in range(4):
        advance(rig, 1., point=(0., 0., 0.))
    assert rig.finished == [True]
    assert rig.node.published['/delivery/state'][-1].data == 'ARRIVED'
    assert not rig.node.release.calls

    arrive_and_release(rig)
    assert len(rig.node.release.calls) == 1


def test_unknown_release_response_keeps_ownership_until_late_reply(rig):
    arrive_and_release(rig)
    advance(rig, 10.1, point=None)
    assert rig.tracker.state == 'STOPPING' and not rig.finished
    advance(rig, 3.1, point=None)
    assert rig.tracker.state == 'FAULT'
    rig.node.release.calls[0].set_result(NS(success=True, message='late'))
    rig.tracker.tick()
    assert rig.finished == [True]
    assert rig.node.published['/delivery/state'][-1].data == 'FAILED'


def test_stability_cannot_bridge_missing_observation_gap(rig):
    start(rig, point=(0., 0., 0.))
    hand(rig.tracker, rig.now, (0., 0., 0.))
    rig.now[0] += 4.
    feedback(rig.tracker, rig.now)
    hand(rig.tracker, rig.now, (0., 0., 0.))
    assert rig.tracker.stable_samples == 1
    rig.tracker.tick()
    assert not rig.node.release.calls


def test_readiness_and_invalid_hand_cannot_start_motion(rig):
    rig.node.motion.ready = False
    assert not rig.tracker.request_start()
    rig.node.motion.ready = True
    start(rig)
    msg = Pose()
    msg.header.frame_id, msg.header.stamp = 'world', stamp(rig.now[0])
    msg.pose.position.x = float('nan')
    rig.tracker.hand_callback(msg)
    assert rig.tracker.state == 'PAUSED'
    solve_ik(rig)
    assert not rig.node.motion.calls


def test_joint_feedback_loss_stops_instead_of_silently_waiting(rig):
    start(rig)
    rig.now[0] += 1.6
    hand(rig.tracker, rig.now)
    rig.tracker.tick()
    assert rig.tracker.state == 'STOPPING'
    assert rig.tracker.stop_outcome == ('FAILED', 'Joint feedback is stale')
    rig.tracker.tick()
    assert rig.finished == [True]


def replacement(rig):
    start(rig)
    solve_ik(rig)
    old = accept(rig)
    advance(rig, .1, speed=.1)
    solve_ik(rig)
    return old


def test_latest_terminal_and_settled_feedback_retire_orphaned_old_goal_then_allow_restart(rig):
    old = replacement(rig)  # 第一个被接替目标的结果通知始终缺失
    latest = accept(rig)
    rig.tracker.stop('CANCELED', 'test')
    terminal(latest, canceled=True)  # 最新目标确实终止，区别于取消请求已接受
    advance(rig, .1, point=None)  # 收集终态之后的新鲜实测和参考反馈
    assert len(rig.tracker.goals) == 1 and not rig.finished  # 连续停稳时间未满足
    advance(rig, .21, point=None)
    assert not rig.tracker.goals and rig.finished == [True]  # 已被接替的旧句柄不再永久锁住会话
    start(rig)  # 新一轮可以正常重新请求 IK
    assert rig.tracker.state == 'TRACKING' and len(rig.node.ik.calls) == 3
    terminal(old, status=6, code=-4)  # 上一轮历史结果迟到也不能停止新一轮
    assert rig.tracker.state == 'TRACKING' and rig.tracker.stop_outcome is None


def test_fault_recovers_when_latest_terminal_and_stop_evidence_arrive_late(rig):
    replacement(rig)
    latest = accept(rig)
    rig.tracker.stop('CANCELED', 'test')
    advance(rig, 3.1, point=None)  # 终态迟到，先按原要求进入 FAULT
    assert rig.tracker.state == 'FAULT' and not rig.finished
    terminal(latest, canceled=True)  # 最新请求的终态最终返回
    advance(rig, .1, point=None)
    advance(rig, .21, point=None)  # 之后持续收到停稳反馈
    assert rig.finished == [True] and not rig.tracker.active  # 自动完成旧会话清理，不需强制清空占用
    start(rig)
    assert rig.tracker.state == 'TRACKING'  # 再次触发可以开始新一轮


def test_feedback_gap_is_not_counted_as_continuous_settle(rig):
    replacement(rig)
    latest = accept(rig)
    rig.tracker.stop('CANCELED', 'test')
    terminal(latest, canceled=True)
    advance(rig, .1, point=None)  # 刚开始连续确认
    advance(rig, .4, point=None)  # 模拟执行器或反馈中间停顿
    assert rig.tracker.goals and not rig.finished  # 不能把中间没有检查的时间算作可靠停稳
    advance(rig, .21, point=None)
    assert rig.finished == [True]


def test_previous_terminal_proof_cannot_retire_a_new_pending_send(rig):
    replacement(rig)
    latest = accept(rig)
    terminal(latest)  # 第二个目标结束，但第一个历史句柄仍存在
    advance(rig, .1, speed=.1)
    solve_ik(rig)  # 又发出了第三个目标，接受响应尚未返回
    rig.tracker.stop('CANCELED', 'test')
    advance(rig, .1, point=None)
    advance(rig, .21, point=None)
    assert len(rig.tracker.goals) == 2 and not rig.finished  # 第二个目标的终态不能为第三个请求作担保


def test_normal_arrival_cleans_session_and_allows_another_tracking_request(rig):
    rig.node.parameters['release_after_delivery'] = False  # 只测状态清理，不调用夹爪服务
    start(rig, point=(0., 0., 0.))  # 第一轮已经在位置与姿态容差内
    for _ in range(4):
        advance(rig, 1., point=(0., 0., 0.))  # 收集原有的稳定接手样本
    assert rig.finished == [True] and not rig.tracker.active
    assert rig.node.published['/delivery/state'][-1].data == 'ARRIVED'
    start(rig, point=(.1, 0., 0.))  # 新的一轮使用新的位置
    assert rig.tracker.state == 'TRACKING' and len(rig.node.ik.calls) == 1


@pytest.mark.parametrize('blocker', ['no_terminal', 'moving_actual', 'moving_reference', 'stale_reference', 'unknown_io'])
def test_orphan_retirement_requires_latest_terminal_and_fresh_continuous_stop(rig, blocker):
    old = replacement(rig)
    latest = accept(rig)
    rig.tracker.stop('CANCELED', 'test')
    if blocker != 'no_terminal':
        terminal(latest, canceled=True)  # 单有终态仍不够，需要之后的连续反馈
    if blocker == 'unknown_io':
        rig.tracker.unconfirmed_io = True  # 其他未知运动不能被旧目标回收掩盖
    for _ in range(4):
        rig.now[0] += .1
        feedback(rig.tracker, rig.now, speed=.1 if blocker == 'moving_actual' else 0.)
        if blocker != 'stale_reference':
            reference(rig.tracker, rig.now, speed=.1 if blocker == 'moving_reference' else 0.)
        rig.tracker.tick()
    assert rig.tracker.goals and not rig.finished  # 任一条件不满足都不能强制解除工作流
    assert old.result.done() is False  # 没有伪造 Action 终态


@pytest.mark.parametrize('code', [-1, 0])
def test_expected_action_preemption_is_not_a_delivery_failure(rig, code):
    old = replacement(rig)
    terminal(old, canceled=True, code=code)  # 显式 INVALID_GOAL 或 rclcpp 旧句柄析构后的默认结果
    latest = accept(rig)
    assert rig.tracker.state == 'TRACKING'
    assert rig.tracker.stop_outcome is None and len(rig.tracker.goals) == 1
    assert old.cancel_calls == latest.cancel_calls == 0


@pytest.mark.parametrize('status,code', [(6, -4), (6, -5)])
def test_replacement_does_not_mask_path_goal_or_unexpected_cancel_errors(rig, status, code):
    old = replacement(rig)
    terminal(old, status=status, code=code)
    assert rig.tracker.state == 'STOPPING'
    assert rig.tracker.stop_outcome[0] == 'FAILED'
    late = accept(rig)
    assert late.cancel_calls == 1
    terminal(late, canceled=True)
    advance(rig, .01, point=None)  # Action 终态后仍须用零速度实测确认停稳
    assert rig.finished == [True]


def test_unexpected_cancel_of_non_superseded_goal_is_a_failure(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    terminal(handle, canceled=True, code=0)  # 没有新目标接替时，取消不能被当作正常连续更新
    assert rig.tracker.state == 'STOPPING'
    assert rig.tracker.stop_outcome[0] == 'FAILED'


def test_stop_cancels_active_and_late_accepted_replacement_and_waits_for_both(rig):
    old = replacement(rig)
    rig.tracker.stop('CANCELED', 'test')
    assert old.cancel_calls == 1
    late = accept(rig)
    assert late.cancel_calls == 1
    terminal(old, canceled=True)
    rig.tracker.tick()
    assert not rig.finished and rig.tracker.active
    terminal(late, canceled=True)
    advance(rig, .01, point=None)
    assert rig.finished == [True] and not rig.tracker.active


def test_rejected_replacement_cancels_previous_active_goal(rig):
    old = replacement(rig)
    rejected = Handle()
    rejected.accepted = False
    rig.node.motion.calls[-1].set_result(rejected)
    assert rig.tracker.state == 'STOPPING'
    assert old.cancel_calls == 1
    terminal(old, canceled=True)
    advance(rig, .01, point=None)
    assert rig.finished == [True]


def test_goal_acceptance_timeout_keeps_unknown_motion_owned_until_late_result(rig):
    start(rig)
    solve_ik(rig)
    advance(rig, .6)
    assert rig.tracker.state == 'STOPPING'
    assert 'goal response timeout' in rig.tracker.stop_outcome[1]
    late = accept(rig)
    assert late.cancel_calls == 1 and not rig.finished
    terminal(late, canceled=True)
    rig.tracker.tick()
    assert rig.finished == [True]


def test_missing_superseded_result_cannot_accumulate_unbounded_goal_handles(rig):
    old = replacement(rig)
    latest = accept(rig)
    advance(rig, .1)
    assert len(rig.node.ik.calls) == 3  # JTC 双缓冲可能等第三次更新才释放第一个句柄
    solve_ik(rig)
    third = accept(rig)
    advance(rig, .1)
    assert len(rig.node.ik.calls) == 3  # 三个未确认终态的目标时仍禁止无界累积
    advance(rig, rig.tracker.goals[1]['retirement_duration'] + rig.tracker.cfg['execution_margin_sec'] + .1)
    assert rig.tracker.state == 'STOPPING'
    assert 'Superseded trajectory result timeout' in rig.tracker.stop_outcome[1]
    assert old.cancel_calls == latest.cancel_calls == third.cancel_calls == 1


def test_third_update_unblocks_delayed_jtc_buffer_retirement(rig):
    old = replacement(rig)
    accept(rig)
    advance(rig, .1, speed=.1)
    solve_ik(rig)
    accept(rig)
    terminal(old, canceled=True, code=0)  # 模拟原生双缓冲被第三次更新覆盖后才释放旧句柄
    advance(rig, .1, speed=.1)
    assert rig.tracker.state == 'TRACKING'
    assert len(rig.node.ik.calls) == 4 and len(rig.tracker.goals) == 2


def test_rolling_updates_tolerate_jtc_retirement_one_replacement_late(rig):
    start(rig)
    solve_ik(rig)
    handles = [accept(rig)]
    for _ in range(12):
        advance(rig, .06, speed=.1)
        solve_ik(rig)
        handles.append(accept(rig))
        if len(handles) >= 3:
            terminal(handles[-3], canceled=True, code=0)  # 每次 RT/非 RT 缓冲交换延后一次旧终态
        assert rig.tracker.state == 'TRACKING'
        assert len(rig.tracker.goals) <= 2
    assert len(rig.node.motion.calls) == 13
    assert all(handle.cancel_calls == 0 for handle in handles)


def test_superseded_result_can_wait_for_slow_replacement_to_finish(rig):
    old = replacement(rig)
    latest = accept(rig)
    for _ in range(3):
        advance(rig, .6, point=(0., 0., 0.), scaling=20.)  # 已到位不再发新目标，有限轨迹按百分之二十速度结束
        assert rig.tracker.state == 'TRACKING'
    assert len(rig.node.motion.calls) == 2  # 墙钟已超过零点五秒，旧结果仍可合法留在控制器缓冲
    terminal(old, canceled=True, code=0)
    terminal(latest)
    advance(rig, .1, point=(0., 0., 0.), scaling=20.)
    assert rig.tracker.state == 'TRACKING' and not rig.tracker.goals


def test_unknown_motion_result_does_not_release_workflow(rig):
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    handle.result.set_exception(RuntimeError('result transport lost'))
    advance(rig, 3.1)
    assert rig.tracker.state == 'FAULT'
    assert rig.tracker.unconfirmed_io and not rig.finished


@pytest.mark.parametrize('missing', ['reference', 'scaling'])
def test_missing_controller_feedback_stops_even_with_fresh_hand_and_joints(rig, missing):
    start(rig)
    rig.now[0] += .3
    feedback(rig.tracker, rig.now)
    hand(rig.tracker, rig.now)
    if missing != 'reference':
        reference(rig.tracker, rig.now)
    if missing != 'scaling':
        rig.tracker.scaling_callback(Message(100.))
    rig.tracker.tick()
    assert rig.tracker.state == 'STOPPING'
    assert 'feedback is stale' in rig.tracker.stop_outcome[1]
    assert not rig.node.motion.calls


@pytest.mark.parametrize('missing', ['reference', 'scaling'])
def test_pause_waits_for_controller_feedback_before_resuming(rig, missing):
    start(rig)
    rig.tracker.pause('test lost hand')
    rig.now[0] += .22
    hand(rig.tracker, rig.now)
    rig.now[0] += .08
    feedback(rig.tracker, rig.now)
    hand(rig.tracker, rig.now)
    if missing != 'reference':
        reference(rig.tracker, rig.now)
    if missing != 'scaling':
        rig.tracker.scaling_callback(Message(100.))
    rig.tracker.tick()
    assert rig.tracker.state == 'PAUSED'  # 不能假恢复后下一拍才因反馈断更失败
    reference(rig.tracker, rig.now)
    rig.tracker.scaling_callback(Message(100.))
    rig.tracker.tick()
    assert rig.tracker.state == 'TRACKING'


@pytest.mark.parametrize('parameter,value', [(0, False), (1, 'linear'), (2, True)])
def test_incompatible_controller_configuration_prevents_motion(rig, parameter, value):
    if parameter == 1:
        rig.node.configuration.values[parameter].string_value = value
    else:
        rig.node.configuration.values[parameter].bool_value = value
    start(rig)
    assert rig.tracker.state == 'STOPPING'
    assert not rig.node.ik.calls and not rig.node.motion.calls
    assert not rig.tracker.configuration_ready


def test_unsafe_initial_controller_reference_is_rejected(rig):
    rig.tracker.reference = (rig.tracker.joints+.1, np.zeros(6), np.zeros(6))
    start(rig)
    assert rig.tracker.state == 'STOPPING'
    assert 'differs from actual joints' in rig.tracker.stop_outcome[1]
    assert not rig.node.motion.calls


def test_missing_activation_parameter_is_not_treated_as_false(rig):
    rig.node.configuration.values[2] = NS(type=0, bool_value=False)  # ROS 对未声明参数返回 NOT_SET
    start(rig)
    assert rig.tracker.state == 'STOPPING'
    assert not rig.node.motion.calls


def test_configuration_timeout_can_retry_and_ignores_late_previous_response(rig):
    configuration = rig.node.configuration
    original_call = configuration.call_async
    configuration.call_async = lambda request: Client.call_async(configuration, request)
    start(rig)
    stale = configuration.calls[-1]
    assert rig.tracker.state == 'WAITING_HAND'
    advance(rig, .6)
    assert rig.tracker.state == 'STOPPING'
    assert 'Controller parameter response timeout' in rig.tracker.stop_outcome[1]
    rig.tracker.tick()
    assert rig.finished == [True]
    configuration.call_async = original_call
    start(rig)
    assert rig.tracker.state == 'TRACKING'
    stale.set_exception(RuntimeError('late previous-session response'))
    assert rig.tracker.state == 'TRACKING' and rig.tracker.configuration_ready


def test_configuration_transport_error_stops_without_sending_motion(rig):
    rig.node.configuration.error = RuntimeError('parameter transport failed')
    start(rig)
    assert rig.tracker.state == 'STOPPING'
    assert 'Controller parameter query failed' in rig.tracker.stop_outcome[1]
    assert not rig.node.motion.calls


def test_ur_percentage_is_converted_and_invalid_values_do_not_refresh_it(rig):
    rig.tracker.scaling_callback(Message(20.))
    assert rig.tracker.scaling == pytest.approx(.2)
    received = rig.tracker.scaling_received
    rig.now[0] += 1.
    for value in (-1., 101., float('nan'), float('inf')):
        rig.tracker.scaling_callback(Message(value))
    assert rig.tracker.scaling == pytest.approx(.2)
    assert rig.tracker.scaling_received == received
    assert not rig.tracker.fresh_scaling(rig.now[0])


def test_execution_timeout_integrates_scaled_time_instead_of_wall_time(rig):
    rig.tracker.cfg['execution_margin_sec'] = .1
    start(rig)
    solve_ik(rig)
    handle = accept(rig)
    record = next(iter(rig.tracker.goals.values()))
    for _ in range(2):
        advance(rig, .5, point=(0., 0., 0.), scaling=20.)
    assert record['progress'] == pytest.approx(.2)
    assert rig.tracker.state == 'TRACKING'  # 墙钟一秒已超过名义期限，但虚拟时间尚未超过
    advance(rig, record['duration']/.2, point=(0., 0., 0.), scaling=20.)
    assert record['progress'] == pytest.approx(record['duration'] + .2)
    assert rig.tracker.state == 'STOPPING'
    assert handle.cancel_calls == 1


def test_tracking_ramp_follows_scaled_time_and_restarts_after_loss(rig):
    t = rig.tracker
    start(rig)
    solve_ik(rig)
    assert t.goals[1]['duration'] == pytest.approx(.8)
    handle = accept(rig)
    advance(rig, .2, scaling=0.)
    assert t.tracking_elapsed == 0.
    for goal, expected in [(2, .6), (3, .4)]:
        advance(rig, .8, scaling=50.)
        solve_ik(rig)
        assert t.goals[goal]['duration'] == pytest.approx(expected)
        terminal(handle, canceled=True, code=-1)
        handle = accept(rig)
    terminal(handle)
    t.pause('lost')
    advance(rig, .1)
    advance(rig, .1)
    assert t.state == 'TRACKING' and t.ramp_duration == pytest.approx(.3)
    advance(rig, .06)
    solve_ik(rig)
    assert t.goals[4]['duration'] == pytest.approx(.8)
    handle = accept(rig)
    for goal, expected in [(5, .6), (6, .4)]:
        advance(rig, .15)
        solve_ik(rig)
        assert t.goals[goal]['duration'] == pytest.approx(expected)
        terminal(handle, canceled=True, code=-1)
        handle = accept(rig)


def test_zero_scaling_holds_progress_and_prevents_new_motion_goals(rig):
    start(rig)
    solve_ik(rig)
    accept(rig)
    record = next(iter(rig.tracker.goals.values()))
    for _ in range(6):
        advance(rig, 1., scaling=0.)
    assert record['progress'] == 0.
    assert rig.tracker.state == 'TRACKING'
    assert len(rig.node.ik.calls) == len(rig.node.motion.calls) == 1


def test_trajectory_timing_predicts_reference_using_nominal_scaled_derivatives(rig, monkeypatch):
    start(rig)
    q0 = rig.tracker.joints.copy()
    rig.tracker.reference = (q0, np.full(6, .2), np.full(6, .1))
    rig.now[0] += .1
    feedback(rig.tracker, rig.now, speed=.04)  # 实际速度为 nominal 的百分之二十
    rig.tracker.scaling_callback(Message(20.))
    hand(rig.tracker, rig.now)
    original, observed = rig.module.plan_quintic, []
    def capture(*args):
        observed.append(args)
        return original(*args)
    monkeypatch.setattr(rig.module, 'plan_quintic', capture)
    solve_ik(rig, delta=.1)
    assert len(observed) == 1 and len(rig.node.motion.calls) == 1
    dt = .1*.2
    assert np.allclose(observed[0][0], q0+.2*dt+.5*.1*dt**2)
    assert np.allclose(observed[0][1], .2+.1*dt)
    assert np.allclose(observed[0][2], .1)


def test_arrival_waits_for_actual_stop_before_releasing(rig):
    start(rig, point=(0., 0., 0.))
    for _ in range(4):
        advance(rig, 1., point=(0., 0., 0.), speed=.1)
    assert rig.tracker.state == 'TRACKING' and not rig.node.release.calls
    advance(rig, .1, point=(0., 0., 0.))
    assert rig.tracker.state == 'RELEASING' and len(rig.node.release.calls) == 1


def test_ik_branch_jump_is_not_executed(rig):
    start(rig)
    solve_ik(rig, delta=1.)
    assert rig.tracker.state == 'TRACKING' and not rig.node.motion.calls
    assert any('branch jump' in message for message in rig.node.logs)


def test_startup_waits_for_nominal_reference_stop_even_if_actual_joints_are_still(rig):
    rig.now[0] += .01
    feedback(rig.tracker, rig.now)
    reference(rig.tracker, rig.now, speed=.1)
    rig.tracker.scaling_callback(Message(0.))
    start(rig)
    assert rig.tracker.state == 'WAITING_HAND'
    assert not rig.node.ik.calls and not rig.node.motion.calls
    advance(rig, .1)
    assert rig.tracker.state == 'TRACKING' and len(rig.node.ik.calls) == 1


def test_moving_reference_without_acceleration_cannot_fake_a_zero_acceleration(rig):
    start(rig)
    solve_ik(rig)
    old_stamp = rig.tracker.reference_stamp
    rig.now[0] += .1
    rig.tracker.reference_callback(NS(header=NS(stamp=stamp(rig.now[0])),
        joint_names=list(tracker_module_joints()), reference=NS(positions=rig.tracker.joints.tolist(),
            velocities=[.1]*6, accelerations=[])))
    assert rig.tracker.reference_stamp == old_stamp


def test_held_tool_preserves_full_world_orientation_through_tracking_and_final(rig):
    tracker = rig.tracker
    tracker.cfg.update(keep_vertical_down=True, offset=[.1, 0., .1])
    rig.node.parameters['delivery_final_offset'] = [0., 0., .1]
    startup = rig.module.Rotation.from_euler('xyz', [176., 2., -18.], degrees=True)
    current = tracker.current_pose()
    current[:3, :3] = startup.as_matrix()

    def measured():
        tracker.tcp_stamp = round(rig.now[0]*1e9)
        return current.copy()

    tracker.current_pose = measured
    palm = (-.1, 0., .1)
    assert tracker.request_start(hand(tracker, rig.now, palm), world_rotation=startup)
    tracker.tick()
    for _ in range(3):
        advance(rig, 1., point=palm)
    assert tracker.state == 'FINAL_APPROACH'
    orientation = rig.node.cartesian.requests[0].waypoints[0].orientation
    final = rig.module.Rotation.from_quat([orientation.x, orientation.y, orientation.z, orientation.w])
    assert (startup.inv() * final).magnitude() < 1e-10


def test_tracking_does_not_recapture_yaw_on_handover_or_resume(rig):
    tracker = rig.tracker
    startup = rig.module.Rotation.from_euler('z', .6)
    assert tracker.request_start(world_rotation=startup)
    tracker.set_state('MOVING_TO_START')
    assert tracker.begin_tracking()
    np.testing.assert_allclose(tracker.downward_orientation, startup.as_matrix())
    tracker.pause('test')
    advance(rig, .05)
    advance(rig, .05)
    assert tracker.state == 'TRACKING'
    np.testing.assert_allclose(tracker.downward_orientation, startup.as_matrix())
