"""离线验证递送找手的预设移动与原 tracking 直接接替，不连接 ROS 或机械臂。"""

import ast  # 从真实主节点提取语音入口，避免加载硬件和其他业务依赖
from pathlib import Path  # 定位当前工作区源码
import time  # 与生产方法相同的单调时钟
from types import SimpleNamespace as NS  # 构造消息与无硬件主节点

import numpy as np  # 检查弧度目标和五次轨迹的初始导数
import pytest

from test_course_hand_tracking import (Message, accept, advance, feedback, hand, reference,
                                      rig, solve_ik, stamp, terminal, tracker_module_joints)


@pytest.fixture
def search(rig):
    rig.tracker.cfg['use_start_pose'] = True  # 为本组启用工程中的新准备阶段
    rig.tracker.start_joints = rig.tracker.joints + [.3, -.2, .1, 0., 0., 0.]  # 小范围合成预设目标
    rig.tracker.cfg['start_pose_deg'] = np.rad2deg(rig.tracker.start_joints).tolist()
    return rig


def start_without_hand(case):
    assert case.tracker.request_start()  # 新会话不复用空闲时的手部缓存
    case.tracker.tick()


def at_start(case, seconds=.1):
    case.now[0] += seconds  # 提供终态之后的新鲜反馈
    q = case.tracker.start_joints
    case.tracker.joint_callback(NS(header=NS(stamp=stamp(case.now[0])), name=list(tracker_module_joints()),
                                  position=q.tolist(), velocity=[0.]*6))
    reference(case.tracker, case.now, position=q)
    case.tracker.scaling_callback(Message(100.))
    case.tracker.tick()


def test_no_hand_moves_to_preset_using_finite_quintic_goal(search):
    hand(search.tracker, search.now)  # 空闲时曾经看到手，触发时应重新确认
    start_without_hand(search)
    assert search.tracker.state == 'MOVING_TO_START'
    assert not search.node.ik.calls and len(search.node.motion.calls) == 1  # 没有手时不运行 PBVS 或 IK
    goal = search.node.motion.requests[-1].trajectory
    assert goal.joint_names == list(tracker_module_joints())
    assert len(goal.points) == 1  # 与 tracking 相同的单个有限零速终点
    assert np.allclose(goal.points[0].positions, search.tracker.start_joints)
    assert goal.points[0].velocities == goal.points[0].accelerations == [0.]*6
    assert not search.node.release.calls


def test_hand_already_visible_skips_preset_and_uses_original_tracking(search):
    msg = hand(search.tracker, search.now)
    assert search.tracker.request_start(msg)
    search.tracker.tick()
    assert search.tracker.state == 'TRACKING' and not search.tracker.start_pose_sent
    assert len(search.node.ik.calls) == 1 and not search.node.motion.calls
    assert search.node.ik.requests[-1].ik_request.pose_stamped.pose.position.x == pytest.approx(.02)  # 原 PBVS 步进保持不变


def test_initial_move_is_not_cut_off_by_hand_wait_deadline(search):
    search.tracker.cfg['joint_velocity_rad_s'] = .05  # 使有限移动耗时明显超过五秒
    search.tracker.cfg['joint_acceleration_rad_s2'] = .1
    start_without_hand(search)
    accept(search)
    duration = next(iter(search.tracker.goals.values()))['duration']
    assert duration > search.tracker.cfg['start_hand_wait_sec']
    for _ in range(6):
        advance(search, 1., point=None)  # 初始移动仍允许没有手
    assert search.tracker.state == 'MOVING_TO_START' and search.tracker.hand_wait_started is None
    assert len(search.node.motion.calls) == 1  # 不能每个周期重复发送预设位置


def test_handoff_preserves_nonzero_reference_velocity_acceleration_and_does_not_cancel(search, monkeypatch):
    start_without_hand(search)
    initial = accept(search)
    observed = []
    planner = search.module.plan_quintic
    def capture(*args):
        curve = planner(*args)
        observed.append((args, curve))  # 检查生产调用的实际边界，而不是另写一套衔接算法
        return curve
    monkeypatch.setattr(search.module, 'plan_quintic', capture)
    search.now[0] += .1
    feedback(search.tracker, search.now, speed=.04)  # 手出现时机械臂仍在运动
    q = search.tracker.joints + .01
    reference(search.tracker, search.now, speed=.2, acceleration=.1, position=q)
    search.tracker.scaling_callback(Message(20.))
    search.now[0] += .05  # 留出可验证的反馈传输年龄
    hand(search.tracker, search.now)
    search.tracker.tick()
    assert search.tracker.state == 'TRACKING' and len(search.node.ik.calls) == 1
    solve_ik(search, delta=.1)
    assert len(search.node.motion.calls) == 2 and initial.cancel_calls == 0  # 直接接替，不能先停住
    args, curve = observed[0]
    dt = .05*.2  # 与原 tracking 一样，使用 UR 缩放后的虚拟时间预测参考
    expected = (q+.2*dt+.5*.1*dt*dt, np.full(6, .2+.1*dt), np.full(6, .1))
    for actual, value in zip(curve.sample(0.), expected):
        assert np.allclose(actual, value)  # 交接时 q/v/a 连续，不把起点速度强制清零
    assert np.allclose(args[3], search.tracker.joints+.1)
    assert search.tracker.goals[1]['superseded']  # 初始移动也使用已有的替代目标终态处理


def test_hand_before_initial_acceptance_waits_for_acceptance_then_redirects(search):
    start_without_hand(search)
    advance(search, .1)  # 手已看到，但初始目标接受响应尚未到达
    assert search.tracker.state == 'TRACKING' and not search.node.ik.calls
    initial = accept(search)
    assert initial.cancel_calls == 0  # 交接不是停止，也没有切换会话代际
    advance(search, .1, speed=.1)
    assert len(search.node.ik.calls) == 1
    solve_ik(search)
    assert len(search.node.motion.calls) == 2 and initial.cancel_calls == 0


def test_arrival_without_hand_holds_and_starts_a_new_hand_wait_budget(search):
    start_without_hand(search)
    initial = accept(search)
    terminal(initial)  # 控制器确认预设轨迹终止
    at_start(search, seconds=6.)  # 即使运动耗时超过启动等手期限，也不提前失败
    assert search.tracker.state == 'WAITING_HAND' and search.tracker.start_pose_sent
    assert search.tracker.hand_wait_started == search.now[0] and not search.node.release.calls
    for _ in range(4):
        at_start(search, seconds=1.)
    assert search.tracker.state == 'WAITING_HAND' and len(search.node.motion.calls) == 1
    at_start(search, seconds=1.1)  # 到位后的五秒等手期限才在此处到期
    search.tracker.tick()
    assert not search.tracker.active and search.node.published['/delivery/state'][-1].data == 'FAILED'
    assert not search.node.release.calls


def test_already_at_preset_waits_without_zero_distance_motion_then_tracks(search):
    search.tracker.start_joints = search.tracker.joints.copy()
    start_without_hand(search)
    assert search.tracker.state == 'WAITING_HAND' and search.tracker.start_pose_sent
    assert not search.node.motion.calls
    advance(search, .1)
    assert search.tracker.state == 'TRACKING' and len(search.node.ik.calls) == 1


def test_invalid_hand_frames_do_not_cancel_initial_move_or_reuse_a_stale_hand(search):
    start_without_hand(search)
    initial = accept(search)
    hand(search.tracker, search.now)  # 有一条新鲜但随后被无效检测否定的缓存
    for _ in range(6):
        search.tracker.visibility_callback(Message(False))
    advance(search, .1, point=None)
    assert search.tracker.state == 'MOVING_TO_START' and not search.node.ik.calls
    assert initial.cancel_calls == 0  # 无手是初始移动的正常情况
    search.tracker.visibility_callback(Message(True))
    advance(search, .1)
    assert search.tracker.state == 'TRACKING'


def test_stop_initial_move_waits_for_terminal_and_new_session_can_search_again(search):
    start_without_hand(search)
    initial = accept(search)
    search.tracker.stop('CANCELED', 'test')
    assert initial.cancel_calls == 1 and search.tracker.active
    terminal(initial, canceled=True)
    advance(search, .1, point=None)
    assert search.finished == [True] and not search.tracker.active
    start_without_hand(search)
    assert search.tracker.state == 'MOVING_TO_START' and len(search.node.motion.calls) == 2


def test_initial_goal_rejection_fails_without_tracking_or_release(search):
    start_without_hand(search)
    rejected = NS(accepted=False)
    search.node.motion.calls[-1].set_result(rejected)
    assert search.tracker.state == 'STOPPING'
    search.tracker.tick()
    assert not search.tracker.active and not search.node.ik.calls and not search.node.release.calls


def test_zero_scaling_prevents_initial_send_until_it_recovers(search):
    search.tracker.scaling_callback(Message(0.))
    start_without_hand(search)
    assert search.tracker.state == 'MOVING_TO_START' and not search.node.motion.calls
    advance(search, .1, point=None, scaling=20.)
    assert len(search.node.motion.calls) == 1


def test_request_while_previous_motion_is_settling_waits_before_any_initial_move(search):
    search.now[0] += .01
    feedback(search.tracker, search.now, speed=.1)  # 上一个工作流的机械臂还没有真正停稳
    reference(search.tracker, search.now, speed=.1)
    start_without_hand(search)
    assert search.tracker.state == 'WAITING_HAND' and not search.node.motion.calls  # 可以受理，但不能抢占未结束的实际运动
    advance(search, .1, point=None, speed=0.)
    assert search.tracker.state == 'MOVING_TO_START' and len(search.node.motion.calls) == 1


def test_missing_tcp_tf_does_not_leave_an_ended_initial_move_stuck_forever(search):
    start_without_hand(search)
    initial = accept(search)
    original = search.tracker.current_pose
    def unavailable():
        raise search.module.TransformException('TCP TF unavailable')
    search.tracker.current_pose = unavailable  # 看到了手但暂时无法计算实际 TCP，不能伪造交接位姿
    terminal(initial)
    hand(search.tracker, search.now)
    at_start(search)
    assert search.tracker.state == 'WAITING_HAND' and not search.node.ik.calls  # 有限预设移动已完成，应进入有期限的等待
    search.tracker.current_pose = original
    advance(search, .1)
    assert search.tracker.state == 'TRACKING' and len(search.node.ik.calls) == 1


def test_initial_move_stops_on_stale_controller_feedback(search):
    start_without_hand(search)
    initial = accept(search)
    search.now[0] += .3
    feedback(search.tracker, search.now)  # 实测关节更新，但控制器参考断流
    search.tracker.scaling_callback(Message(100.))
    search.tracker.tick()
    assert search.tracker.state == 'STOPPING' and initial.cancel_calls == 1
    assert 'feedback is stale' in search.tracker.stop_outcome[1]


@pytest.mark.parametrize('bad', [[0.]*5, [0., 0., 0., 0., 0., float('nan')], [361., 0., 0., 0., 0., 0.]])
def test_invalid_preset_is_rejected_before_interfaces_are_created(rig, bad):
    node = rig.node.__class__(rig.now)
    node.parameters['delivery_start_pose_deg'] = bad
    with pytest.raises(ValueError, match='delivery_start_pose_deg'):
        rig.module.CourseHandTracker(node, lambda: None)


def test_voice_delivery_with_preset_delegates_without_old_blocking_retraction():
    source = Path(__file__).resolve().parents[1]/'sn_control/sn_control_node_mag.py'
    tree = ast.parse(source.read_text())
    method = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'execute_delivery')
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'), namespace)  # 执行真实方法，不复制业务逻辑
    calls = []
    node = NS(delivery_tracker=NS(cfg={'use_start_pose': True}), get_logger=lambda: NS(info=lambda *a: None),
              request_tracking_delivery=lambda: calls.append('continuous delivery') or True)
    assert namespace['execute_delivery'](node, 35.) is True  # 没有 get_current_degrees/Move_EXECUTE 也应该直接触发新阶段
    assert calls == ['continuous delivery']


@pytest.mark.parametrize('action', ['deliver', 'move_to_startup_pose', 'grasp', 'grasp_and_deliver'])
def test_busy_voice_command_reports_fault_and_keeps_workflow_locked(action):
    source = Path(__file__).resolve().parents[1]/'sn_control/sn_control_node_mag.py'
    tree = ast.parse(source.read_text())
    names = {'workflow_busy_message', 'arm_command_callback', 'start_grasp'}
    methods = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = {'time': time}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), 'exec'), namespace)
    warnings = []
    node = NS(workflow_busy=True, delivery_requested=False, active_grasp_target=None,
              delivery_tracker=NS(active=True, state='FAULT',
                                  stop_details=lambda now: 'goals=[(176, 3, True)] actual_stopped=True'),
              parse_semantic_command=lambda words: {'action': action, 'target': 'tool'},
              get_logger=lambda: NS(info=lambda *args: None, warning=warnings.append))
    node.workflow_busy_message = lambda: namespace['workflow_busy_message'](node)
    node.start_grasp = lambda **kwargs: namespace['start_grasp'](node, **kwargs)
    namespace['arm_command_callback'](node, NS(voice_words='test', voice_origin_angle=0.))
    assert len(warnings) == 1
    assert 'delivery state=FAULT' in warnings[0] and '(176, 3, True)' in warnings[0]
    assert node.workflow_busy is True  # 详细日志不能绕过未确认运动或触发新的运动


def test_busy_message_identifies_another_grasp_workflow_without_claiming_a_delivery_fault():
    source = Path(__file__).resolve().parents[1]/'sn_control/sn_control_node_mag.py'
    method = next(n for n in ast.walk(ast.parse(source.read_text()))
                  if isinstance(n, ast.FunctionDef) and n.name == 'workflow_busy_message')
    namespace = {'time': time}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'), namespace)
    node = NS(delivery_tracker=NS(active=False, state='IDLE'), delivery_requested=False,
              active_grasp_target='scissors')
    message = namespace['workflow_busy_message'](node)
    assert 'delivery state=IDLE' in message and 'grasp_target=scissors' in message
