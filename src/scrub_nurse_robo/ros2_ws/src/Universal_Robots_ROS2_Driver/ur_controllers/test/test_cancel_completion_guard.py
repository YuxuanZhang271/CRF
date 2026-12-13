"""真实 Action/实时循环的模拟硬件回归；只启动独立命名空间的 GenericSystem。"""

import os
from pathlib import Path
import signal
import subprocess
import time

import pytest
import yaml

pytestmark = pytest.mark.skipif(os.environ.get('SN_RUN_CANCEL_GUARD_TEST') != '1',
                                reason='Explicit opt-in required for isolated ROS mock-controller test')
rclpy = pytest.importorskip('rclpy')
from action_msgs.msg import GoalStatus
from control_msgs.action import FollowJointTrajectory
from control_msgs.msg import JointTrajectoryControllerState
from controller_manager_msgs.srv import ConfigureController, LoadController, SwitchController
from rcl_interfaces.srv import GetParameters
from rclpy.action import ActionClient
from rclpy.context import Context
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from trajectory_msgs.msg import JointTrajectoryPoint


@pytest.fixture
def mock_controller(tmp_path):
    namespace = f'/cancel_guard_test_{os.getpid()}'  # 永远不使用实机的根命名空间接口
    env = dict(os.environ, ROS_DOMAIN_ID='219', ROS_LOCALHOST_ONLY='1', ROS_LOG_DIR=str(tmp_path/'ros_logs'))
    context = Context()
    rclpy.init(context=context, domain_id=219)  # 独立域；测试不会发现或控制实机
    node = Node('cancel_guard_probe', context=context, namespace=namespace,
                use_global_arguments=False, enable_rosout=False)
    executor = SingleThreadedExecutor(context=context)
    executor.add_node(node)
    names = [f'joint_{i}' for i in range(6)]  # 模拟机器人使用专属关节名，不具备真实驱动和 IP 配置
    links = '<link name="base"/>' + ''.join(
        f'<link name="link_{i}"/><joint name="{name}" type="revolute">'
        f'<parent link="base"/><child link="link_{i}"/><axis xyz="0 0 1"/>'
        '<limit lower="-6.28" upper="6.28" effort="100" velocity="6"/></joint>'
        for i, name in enumerate(names))
    interfaces = ''.join(f'<joint name="{name}"><command_interface name="position"/>'
                         '<state_interface name="position"><param name="initial_value">0</param></state_interface>'
                         '<state_interface name="velocity"><param name="initial_value">0</param></state_interface>'
                         '</joint>' for name in names)
    urdf = ('<robot name="cancel_guard_mock">'+links+'<ros2_control name="MockSystem" type="system">'
            '<hardware><plugin>mock_components/GenericSystem</plugin></hardware>'+interfaces+'</ros2_control></robot>')
    controller = 'scaled_joint_trajectory_controller'
    params = {
        f'{namespace}/controller_manager': {'ros__parameters': {
            'update_rate': 100, 'robot_description': urdf,
            controller: {'type': 'ur_controllers/ScaledJointTrajectoryController'}}},
        f'{namespace}/{controller}': {'ros__parameters': {
            'joints': names, 'command_interfaces': ['position'], 'state_interfaces': ['position', 'velocity'],
            'state_publish_rate': 100., 'action_monitor_rate': .5,  # 放大至两秒，确定性覆盖 RT 到位与结果发布之间的窗口
            'speed_scaling_interface_name': '', 'open_loop_control': True,
            'interpolation_method': 'splines', 'set_last_command_interface_value_as_state_on_activation': False,
            'allow_nonzero_velocity_at_trajectory_end': False}},
    }
    config = tmp_path/'mock.yaml'
    config.write_text(yaml.safe_dump(params))
    log = (tmp_path/'controller.log').open('w')
    command = ['/opt/ros/humble/lib/controller_manager/ros2_control_node', '--ros-args',
               '-r', f'__ns:={namespace}', '--params-file', str(config)]
    process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    action = ActionClient(node, FollowJointTrajectory, f'{namespace}/{controller}/follow_joint_trajectory')
    state = {'message': None}
    subscription = node.create_subscription(JointTrajectoryControllerState, f'{namespace}/{controller}/controller_state',
                                             lambda msg: state.update(message=msg), 10)

    def until(predicate, timeout=5.):
        deadline = time.monotonic()+timeout
        while not predicate() and time.monotonic() < deadline:
            assert process.poll() is None, (tmp_path/'controller.log').read_text()
            executor.spin_once(timeout_sec=.01)
        assert predicate(), f'Timed out; controller log: {tmp_path / "controller.log"}'

    def service(kind, name, request):
        client = node.create_client(kind, name)
        try:
            assert client.wait_for_service(timeout_sec=8.), (tmp_path/'controller.log').read_text()
            future = client.call_async(request)
            until(future.done)
            return future.result()
        finally:
            node.destroy_client(client)

    def send(target, duration=.15):
        goal = FollowJointTrajectory.Goal()
        goal.trajectory.joint_names = names
        point = JointTrajectoryPoint()
        point.positions, point.velocities, point.accelerations = [target]*6, [0.]*6, [0.]*6
        point.time_from_start.sec, point.time_from_start.nanosec = divmod(round(duration*1e9), 1_000_000_000)
        goal.trajectory.points = [point]
        future = action.send_goal_async(goal)
        until(future.done)
        handle = future.result()
        assert handle.accepted
        return handle, handle.get_result_async()

    def reached(target):
        msg = state['message']
        return (msg is not None and len(msg.reference.positions) == 6
                and max(abs(q-target) for q in msg.reference.positions) < 1e-7
                and max(abs(v) for v in msg.reference.velocities) < 1e-7)

    try:
        assert service(LoadController, f'{namespace}/controller_manager/load_controller',
                       LoadController.Request(name=controller)).ok
        assert service(ConfigureController, f'{namespace}/controller_manager/configure_controller',
                       ConfigureController.Request(name=controller)).ok
        switch = SwitchController.Request(activate_controllers=[controller], strictness=2)
        assert service(SwitchController, f'{namespace}/controller_manager/switch_controller', switch).ok
        assert action.wait_for_server(timeout_sec=5.)
        yield type('Rig', (), {'node': node, 'service': staticmethod(service), 'send': staticmethod(send),
                              'until': staticmethod(until), 'reached': staticmethod(reached),
                              'namespace': namespace, 'controller': controller})()
    finally:
        action.destroy()
        node.destroy_subscription(subscription)
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=5.)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=5.)
        log.close()
        executor.remove_node(node)
        executor.shutdown()
        node.destroy_node()
        context.try_shutdown()


def test_reached_then_canceled_before_result_monitor_returns_a_real_terminal(mock_controller):
    rig = mock_controller
    handle, result = rig.send(.02)
    rig.until(lambda: rig.reached(.02))  # RT 已到位，但两秒结果监视器还没有发布成功
    assert not result.done(), 'Race window was missed; the test did not exercise the target sequence'
    canceled = handle.cancel_goal_async()
    rig.until(canceled.done)
    assert canceled.result().return_code == 0
    rig.until(result.done, timeout=.6)  # 老控制器会一直 CANCELING，修复后必须收到真正的 CANCELED
    assert result.result().status == GoalStatus.STATUS_CANCELED


def test_cancel_during_motion_still_uses_original_hold_and_cancel_path(mock_controller):
    rig = mock_controller
    handle, result = rig.send(.4, duration=1.5)
    canceled = handle.cancel_goal_async()
    rig.until(canceled.done)
    rig.until(result.done, timeout=.6)
    assert result.result().status == GoalStatus.STATUS_CANCELED  # 不把正常停止改成成功或忽略取消


def test_cancel_completion_does_not_cancel_the_next_goal_or_its_result_timer(mock_controller):
    rig = mock_controller
    first, first_result = rig.send(.02)
    rig.until(lambda: rig.reached(.02))
    canceled = first.cancel_goal_async()  # 旧目标进入补全队列的同时接受新目标
    second, second_result = rig.send(.04, duration=.3)
    rig.until(canceled.done)
    rig.until(first_result.done, timeout=.6)
    assert first_result.result().status == GoalStatus.STATUS_CANCELED
    rig.until(second_result.done, timeout=3.)
    assert second_result.result().status == GoalStatus.STATUS_SUCCEEDED  # 旧目标补全不能重置新目标结果定时器


def test_runtime_plugin_exposes_guard_version(mock_controller):
    rig = mock_controller
    response = rig.service(GetParameters, f'{rig.namespace}/{rig.controller}/get_parameters',
                           GetParameters.Request(names=['cancel_completion_guard_version']))
    assert len(response.values) == 1 and response.values[0].string_value == '1'  # 可在实机启动后只读检查新插件是否加载
