"""按 image_capture 的关节视点逐点运行，复用标定包的停稳采集和数据格式。"""
import json
from pathlib import Path
import time
import uuid

import numpy as np
import rclpy
from action_msgs.msg import GoalStatus
from control_msgs.action import FollowJointTrajectory
from control_msgs.msg import JointTrajectoryControllerState
from rcl_interfaces.msg import ParameterDescriptor, SetParametersResult
from rcl_interfaces.srv import GetParameters
from rclpy.action import ActionClient
from rclpy.parameter import parameter_value_to_python
from rclpy.signals import SignalHandlerOptions
from rclpy.qos import qos_profile_sensor_data
from std_msgs.msg import String
from std_srvs.srv import Trigger
from trajectory_msgs.msg import JointTrajectoryPoint

from .capture_node import CaptureNode
from .dataset import GROUPS
from .geometry import JOINTS
from .viewpoints import load_viewpoints, motion_duration


class AutoCaptureNode(CaptureNode):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        defaults = dict(
            viewpoints_file='', capture_group='handeye',
            trajectory_action='/scaled_joint_trajectory_controller/follow_joint_trajectory',
            controller_state_topic='/scaled_joint_trajectory_controller/controller_state',
            controller_node='/scaled_joint_trajectory_controller',
            auto_joint_velocity_rad_s=.15, auto_joint_acceleration_rad_s2=.3,
            auto_target_tolerance_rad=.02, auto_input_timeout_sec=15.,
            auto_motion_timeout_sec=300., auto_settle_timeout_sec=30.,
            auto_goal_response_timeout_sec=3., auto_cancel_timeout_sec=5.)
        for name, value in defaults.items():
            self.declare_parameter(name, value, ParameterDescriptor(
                read_only=name not in ('viewpoints_file', 'capture_group')))
        self.auto_cfg = {name: self.get_parameter(name).value for name in defaults}
        for name, value in self.auto_cfg.items():
            if name.startswith('auto_') and (not np.isfinite(value) or value <= 0):
                raise ValueError(name + ' must be positive and finite')
        self.auto_state, self.auto_reason = 'IDLE', ''
        self.views, self.view_index = [], 0
        self.goal_future = self.goal_handle = self.result_future = None
        self.cancel_requested = self.io_unknown = self.motion_sent = False
        self.reference = None
        self.configuration_ready = False
        self.config_future = None
        self.run_id = self.run_log = None
        self.last_heartbeat = 0.
        self.auto_status = self.create_publisher(String, self.endpoint('auto_status'), 10)
        self.motion = ActionClient(self, FollowJointTrajectory, self.auto_cfg['trajectory_action'])
        self.config_client = self.create_client(GetParameters, self.auto_cfg['controller_node'] + '/get_parameters')
        self.create_subscription(JointTrajectoryControllerState, self.auto_cfg['controller_state_topic'],
                                 self.reference_callback, qos_profile_sensor_data)
        self.create_service(Trigger, self.endpoint('auto_start'), self.start_auto)
        self.create_service(Trigger, self.endpoint('auto_stop'), self.stop_auto)
        self.add_on_set_parameters_callback(self.validate_parameters)
        self.set_auto_state('IDLE', 'Call ' + self.endpoint('auto_start') + ' to move through the configured viewpoints')

    @property
    def auto_active(self):
        return self.auto_state not in ('IDLE', 'COMPLETED', 'FAILED', 'CANCELED')

    def validate_parameters(self, parameters):
        if self.auto_active and any(p.name in ('viewpoints_file', 'capture_group') for p in parameters):
            return SetParametersResult(successful=False, reason='Stop the automatic run before changing its plan')
        for p in parameters:
            if p.name == 'capture_group' and p.value not in GROUPS:
                return SetParametersResult(successful=False, reason='Invalid capture_group')
        return SetParametersResult(successful=True)

    def event(self, **data):
        if self.run_log is not None:
            with self.run_log.open('a', encoding='utf-8') as file:
                file.write(json.dumps(dict(monotonic_sec=time.monotonic(), **data), ensure_ascii=False) + '\n')

    def set_auto_state(self, state, reason):
        self.auto_state, self.auto_reason = state, reason
        self.phase_started = time.monotonic()
        self.event(state=state, reason=reason, view_index=self.view_index)
        self.publish_auto_status()
        self.get_logger().info('AUTO ' + state + ': ' + reason)

    def publish_auto_status(self):
        view = self.views[self.view_index] if self.view_index < len(self.views) else None
        payload = dict(state=self.auto_state, reason=self.auto_reason, run_id=self.run_id,
                       calibration_mode=self.cfg['calibration_mode'],
                       dataset=str(self.dataset.root), index=self.view_index, total=len(self.views),
                       viewpoint=view, counts=self.counts)
        self.auto_status.publish(String(data=json.dumps(payload, ensure_ascii=False)))

    def reference_callback(self, msg):
        try:
            indices = [msg.joint_names.index(self.cfg['tf_prefix'] + j) for j in JOINTS]
            p = msg.reference
            q = np.array([p.positions[i] for i in indices])
            v = np.array([p.velocities[i] for i in indices])
            a = np.array([p.accelerations[i] for i in indices]) if p.accelerations else np.zeros(6)
            stamp = self.ns(msg.header.stamp)
            if self.fresh(stamp) and np.isfinite([q, v, a]).all():
                self.reference = (stamp, q, v, a)
        except (ValueError, IndexError):
            return

    def stationary(self, require_reference=True):
        if not self.states or not self.fresh(self.states[-1].stamp_ns):
            return False
        if np.max(np.abs(self.states[-1].velocities)) > self.cfg['max_joint_velocity_rad_s']:
            return False
        if require_reference:
            if self.reference is None or not self.fresh(self.reference[0]):
                return False
            _, q, v, a = self.reference
            if (np.max(np.abs(q-self.states[-1].joints)) > self.auto_cfg['auto_target_tolerance_rad']
                    or np.max(np.abs(v)) > 1e-5 or np.max(np.abs(a)) > 1e-5):
                return False
        return True

    def at_target(self):
        return (self.stationary() and np.max(np.abs(
            self.states[-1].joints - self.views[self.view_index]['joints'])) <= self.auto_cfg['auto_target_tolerance_rad'])

    def request_capture(self, group, response):
        if getattr(self, 'auto_active', False):
            response.success, response.message = False, 'Automatic run owns capture; use auto_stop first'
            return response
        return super().request_capture(group, response)

    def cancel_capture(self, request, response):
        if self.auto_active:
            return self.stop_auto(request, response)
        return super().cancel_capture(request, response)

    def start_auto(self, request, response):
        if self.auto_active or self.pending is not None:
            response.success, response.message = False, 'Another capture/run is active'
            return response
        try:
            group = self.get_parameter('capture_group').value
            path = self.get_parameter('viewpoints_file').value
            self.joint_names, self.views = load_viewpoints(path, self.cfg['tf_prefix'], group)
            for view in self.views:
                self.require_board_mount(view['group'])
            if not np.isfinite(self.cfg['square_size_m']) or self.cfg['square_size_m'] <= 0:
                raise ValueError('Set the measured square_size_m before starting')
            if any(v['group'] in ('handeye', 'validation') for v in self.views):
                if not self.cfg['tcp_definition_confirmed'] or not self.cfg['tcp_config_id']:
                    raise ValueError('Confirm the active TCP and tcp_config_id first')
            self.view_index, self.configuration_ready = 0, False
            self.config_future = None  # 上一轮迟到的只读配置响应不用于新一轮
            self.motion_sent = False
            self.run_id = uuid.uuid4().hex
            folder = self.dataset.root / 'auto_runs'
            folder.mkdir(exist_ok=True)
            self.run_log = folder / (self.run_id + '.jsonl')
            self.event(plan=self.views, source_file=str(Path(path).expanduser().resolve()),
                       velocity_rad_s=self.auto_cfg['auto_joint_velocity_rad_s'],
                       acceleration_rad_s2=self.auto_cfg['auto_joint_acceleration_rad_s2'])
            self.set_auto_state('WAITING_INPUTS', 'Waiting for camera, stationary robot and controller configuration')
            response.success, response.message = True, 'Queued automatic capture; monitor ' + self.endpoint('auto_status')
        except (ValueError, OSError, TypeError) as error:
            response.success, response.message = False, str(error)
        return response

    def check_configuration(self):
        if self.configuration_ready or self.config_future is not None or not self.config_client.service_is_ready():
            return
        request = GetParameters.Request()
        request.names = ['open_loop_control', 'interpolation_method', 'set_last_command_interface_value_as_state_on_activation']
        self.config_future = self.config_client.call_async(request)
        self.config_future.add_done_callback(self.configuration_done)

    def configuration_done(self, future):
        if future is not self.config_future:
            return
        self.config_future = None
        if self.auto_state != 'WAITING_INPUTS':
            return
        try:
            values = [parameter_value_to_python(v) for v in future.result().values]
            if values != [True, 'splines', False]:
                raise ValueError('Controller needs open_loop_control=true, interpolation_method=splines, activation state=false')
            self.configuration_ready = True
        except Exception as error:
            self.stop_sequence('FAILED', str(error))

    def send_motion(self):
        view = self.views[self.view_index]
        duration = motion_duration(self.reference[1], view['joints'], view['move_seconds'],
                                   self.auto_cfg['auto_joint_velocity_rad_s'],
                                   self.auto_cfg['auto_joint_acceleration_rad_s2'])
        if duration >= self.auto_cfg['auto_motion_timeout_sec']:
            self.stop_sequence('FAILED', 'Planned motion exceeds auto_motion_timeout_sec')
            return
        goal = FollowJointTrajectory.Goal()
        goal.trajectory.joint_names = self.joint_names
        point = JointTrajectoryPoint()
        point.positions, point.velocities, point.accelerations = view['joints'], [0.]*6, [0.]*6
        point.time_from_start.sec, point.time_from_start.nanosec = divmod(round(duration*1e9), 1_000_000_000)
        goal.trajectory.points = [point]  # 不发送 t=0 旧位置，控制器从当前静止指令插值
        self.cancel_requested = False
        self.motion_sent = True
        self.set_auto_state('MOVING', 'Moving to ' + view['name'])
        self.event(viewpoint=view, planned_duration_sec=duration)
        try:
            self.goal_future = self.motion.send_goal_async(goal)
            self.goal_future.add_done_callback(self.goal_response)
        except Exception as error:
            self.io_unknown = True
            self.stop_sequence('FAILED', 'Goal send result unknown: ' + str(error))

    def goal_response(self, future):
        if future is not self.goal_future:
            return
        self.goal_future = None
        try:
            handle = future.result()
            if not handle.accepted:
                self.stop_sequence('FAILED', 'Motion goal rejected')
                return
            self.goal_handle = handle
            self.result_future = handle.get_result_async()
            self.result_future.add_done_callback(self.motion_done)
            if self.auto_state in ('STOPPING', 'FAULT'):
                self.cancel_motion()  # 处理停止请求之后才到达的接受响应
        except Exception as error:
            self.io_unknown = True
            self.stop_sequence('FAILED', 'Goal acceptance result unknown: ' + str(error))

    def motion_done(self, future):
        if future is not self.result_future:
            return
        self.result_future = self.goal_handle = None
        try:
            outcome = future.result()
            if self.auto_state in ('STOPPING', 'FAULT'):
                return
            if outcome.status != GoalStatus.STATUS_SUCCEEDED or outcome.result.error_code != 0:
                self.stop_sequence('FAILED', 'Motion failed: ' + outcome.result.error_string)
                return
            self.set_auto_state('DWELL', 'Waiting for actual arrival/standstill at ' + self.views[self.view_index]['name'])
        except Exception as error:
            self.io_unknown = True
            self.stop_sequence('FAILED', 'Motion terminal result unknown: ' + str(error))

    def cancel_motion(self):
        if self.goal_handle is not None and not self.cancel_requested:
            self.cancel_requested = True
            try:
                self.goal_handle.cancel_goal_async()
            except Exception as error:
                self.get_logger().error('Cancel request failed: ' + str(error))

    def stop_sequence(self, outcome, reason):
        if self.auto_state in ('STOPPING', 'FAULT'):
            return
        self.pending = self.candidate = None
        self.stop_outcome = outcome
        self.set_auto_state('STOPPING', reason)
        self.cancel_motion()

    def stop_auto(self, request, response):
        if self.auto_active:
            self.stop_sequence('CANCELED', 'User requested stop')
        response.success, response.message = True, 'Stop requested; wait for CANCELED/FAILED or inspect FAULT'
        return response

    def tick(self):
        if not hasattr(self, 'auto_state'):
            return
        now = time.monotonic()
        if now-self.last_heartbeat > 1.:
            self.publish_auto_status()
            self.last_heartbeat = now
        if not self.auto_active:
            return super().tick()  # 同一会话仍允许手动采集或下一轮自动采集
        age = now-self.phase_started
        if self.auto_state in ('STOPPING', 'FAULT'):
            self.cancel_motion()
            if self.goal_future is None and self.goal_handle is None and not self.io_unknown and (not self.motion_sent or self.stationary()):
                self.set_auto_state(self.stop_outcome, self.auto_reason)
            elif self.auto_state == 'STOPPING' and age > self.auto_cfg['auto_cancel_timeout_sec']:
                self.set_auto_state('FAULT', 'Motion stop/result not confirmed; new runs remain blocked')
            return
        if self.frozen_info is not None and self.info != self.frozen_info:
            self.stop_sequence('FAILED', 'Frozen CameraInfo changed')
            return
        if self.configuration_fault:
            self.stop_sequence('FAILED', self.configuration_fault)
            return
        if self.auto_state == 'WAITING_INPUTS':
            self.check_configuration()
            if age > self.auto_cfg['auto_input_timeout_sec']:
                self.stop_sequence('FAILED', 'Inputs/controller configuration did not become ready')
            elif (self.configuration_ready and self.motion.server_is_ready() and self.stationary()
                  and self.image is not None and self.fresh(self.ns(self.image.header.stamp))
                  and self.info is not None and self.device is not None and self.camera_parameters):
                if self.cfg['expected_serial'] and self.device['serial_number'] != self.cfg['expected_serial']:
                    self.stop_sequence('FAILED', 'Camera serial mismatch')
                else:
                    self.send_motion()
            return
        if not self.states or not self.fresh(self.states[-1].stamp_ns):
            self.stop_sequence('FAILED', 'Actual robot feedback expired')
            return
        if self.auto_state == 'MOVING':
            if self.goal_future is not None and age > self.auto_cfg['auto_goal_response_timeout_sec']:
                self.stop_sequence('FAILED', 'Motion acceptance response timeout')
            elif age > self.auto_cfg['auto_motion_timeout_sec']:
                self.stop_sequence('FAILED', 'Motion execution timeout')
        elif self.auto_state == 'DWELL':
            view = self.views[self.view_index]
            if age > self.auto_cfg['auto_settle_timeout_sec']:
                self.stop_sequence('FAILED', 'Actual arrival/standstill timeout')
            elif age >= view['dwell_seconds'] and self.at_target():
                self.capture_count_before = self.counts[view['group']]
                response = super().request_capture(view['group'], Trigger.Response())
                if not response.success:
                    self.stop_sequence('FAILED', response.message)
                    return
                self.pending['automation'] = dict(run_id=self.run_id, view_index=self.view_index, viewpoint=view)
                self.set_auto_state('CAPTURING', 'Capturing ' + view['name'])
        elif self.auto_state == 'CAPTURING':
            if not self.at_target():
                self.stop_sequence('FAILED', 'Robot moved or target/reference changed during capture')
                return
            super().tick()
            if self.pending is None:
                view = self.views[self.view_index]
                if self.counts[view['group']] != self.capture_count_before + 1:
                    self.stop_sequence('FAILED', 'Capture failed: ' + self.last_status)
                    return
                self.event(sample_id=self.last_sample_id, viewpoint=view, state='SAVED')
                self.view_index += 1
                if self.view_index == len(self.views):
                    self.set_auto_state('COMPLETED', 'All configured viewpoints saved; robot stays at the last viewpoint')
                else:
                    self.set_auto_state('WAITING_INPUTS', 'Refreshing inputs before the next viewpoint')


def main(args=None, **node_defaults):
    # 保留上下文到取消确认完成，避免 SIGINT 提前关闭 ROS 而发不出 cancel。
    rclpy.init(args=args, signal_handler_options=SignalHandlerOptions.NO)
    node = None
    try:
        node = AutoCaptureNode(**node_defaults)
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            if node.auto_active:
                node.stop_sequence('CANCELED', 'Node shutdown requested')
                deadline = time.monotonic() + node.auto_cfg['auto_cancel_timeout_sec']
                while rclpy.ok() and node.auto_active and time.monotonic() < deadline:
                    rclpy.spin_once(node, timeout_sec=.05)
                if node.auto_active:
                    node.get_logger().error('Shutdown without confirmed motion stop; check the robot/controller')
            node.destroy_node()
        import cv2
        cv2.destroyAllWindows()
        rclpy.try_shutdown()
