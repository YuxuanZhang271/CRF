"""课程 PBVS 的连续位置执行：运动中重定向，控制器负责五次衔接。"""

import math
from contextlib import nullcontext
import time

import numpy as np
import rclpy
from action_msgs.msg import GoalStatus
from action_msgs.srv import CancelGoal  # 区分取消已接受和目标已经终止，不能丢弃取消响应
from control_msgs.action import FollowJointTrajectory
from control_msgs.msg import JointTrajectoryControllerState
from geometry_msgs.msg import Pose, PoseStamped
from moveit_msgs.srv import GetCartesianPath, GetPositionFK, GetPositionIK
from rclpy.action import ActionClient
from rclpy.clock import Clock, ClockType
from rclpy.qos import DurabilityPolicy, QoSProfile
from rcl_interfaces.msg import ParameterType, SetParametersResult
from rcl_interfaces.srv import GetParameters
from scipy.spatial.transform import Rotation
from sensor_msgs.msg import JointState
from std_msgs.msg import Bool, Float64, String
from std_srvs.srv import Trigger
from tf2_ros import Buffer, TransformException, TransformListener
from trajectory_msgs.msg import JointTrajectoryPoint

from sn_control.course_pbvs import PBVSController, vertical_down_rotation  # 课程 PBVS 与项目可选垂直朝向目标
from sn_control.continuous_trajectory import plan_braking, plan_quintic
from sn_control.grasp_trajectory import plan_grasp_trajectory


JOINTS = ('shoulder_pan_joint', 'shoulder_lift_joint', 'elbow_joint',
          'wrist_1_joint', 'wrist_2_joint', 'wrist_3_joint')


class CourseHandTracker:
    def __init__(self, node, on_finished):
        self.node, self.on_finished = node, on_finished
        defaults = {
            'frame': 'world', 'tcp_frame': 'tcp', 'offset': [0., 0., .2],
            'keep_vertical_down': False,  # 默认保留实测 TCP 朝向；开启后将 TCP +Z 固定朝向参考系 -Z
            'control_rate_hz': 50., 'pbvs_kp': .5, 'max_translation_step_m': .02,
            'max_rotation_step_rad': math.pi/36, 'position_tolerance_m': .025,
            'rotation_tolerance_rad': math.pi/360, 'workspace_enabled': True,
            'workspace_half_extent_m': [.5, .5, .35], 'joint_velocity_rad_s': 1.,
            'joint_acceleration_rad_s2': 2.5, 'trajectory_rate_hz': 50.,
            'pose_timeout_sec': 1.5, 'hand_missing_frames': 5,
            'hand_lost_timeout_sec': 3., 'start_hand_wait_sec': 5.,
            'hand_stable_hold_sec': 3., 'hand_stable_radius_m': .02,
            'release_min_samples': 3, 'stopped_velocity_rad_s': .02,
            'cancel_timeout_sec': 3., 'release_service_timeout_sec': 10.,
            'replan_rate_hz': 20., 'trajectory_min_duration_sec': .4,
            'brake_min_duration_sec': .3,
            'final_position_tolerance_m': .005, 'final_max_distance_m': .15,
            'final_speed_m_s': .06, 'final_timeout_sec': 5.,
            'feedback_timeout_sec': .25, 'response_timeout_sec': .5,
            'execution_margin_sec': 3., 'ik_max_joint_step_rad': .5,
            'stop_settle_sec': .2,  # 最新目标已终止后，连续确认真实与参考停稳，再回收已被接替的旧句柄
            'use_start_pose': False,  # 兼容旧启动方式；工程 YAML 默认开启无手时的起始位姿移动
            'first_hand_wait_sec': .2, 'start_pose_speed_scale': .65, 'tracking_ramp_sec': .8,
            'resume_ramp_sec': .3, 'slowdown_frames': 2, 'slowdown_timeout_sec': .2,
            'resume_samples': 2, 'hand_filter_tau_sec': .1, 'hand_filter_scale_m': .03,
            'start_pose_deg': [-180., -95., 96., -95., -90., 0.],  # 六轴顺序与 JOINTS 一致，单位度
            'start_pose_tolerance_rad': .02,  # 没有手时判断预设关节位置到位的误差
        }
        self.cfg = {}
        for name, value in defaults.items():
            node.declare_parameter('delivery_' + name, value)  # 课程参数、连续位置执行参数及既有任务参数
            self.cfg[name] = node.get_parameter('delivery_' + name).value
        # Older profiles with a different camera/tool geometry keep their own offset.
        node.declare_parameter('delivery_final_offset', self.cfg['offset'])
        self.cfg['final_offset'] = node.get_parameter('delivery_final_offset').value
        if any(not math.isfinite(v) or v <= 0 for k, v in self.cfg.items()
               if type(v) in (int, float) and k != 'first_hand_wait_sec'):
            raise ValueError('Delivery numeric parameters must be finite and positive')
        if not 0 <= self.cfg['first_hand_wait_sec'] < self.cfg['start_hand_wait_sec']:
            raise ValueError('delivery_first_hand_wait_sec must be nonnegative and shorter than start_hand_wait_sec')
        if self.cfg['start_pose_speed_scale'] > 1.:
            raise ValueError('delivery_start_pose_speed_scale must be in (0, 1]')
        for name in ('offset', 'final_offset', 'workspace_half_extent_m'):
            if np.asarray(self.cfg[name]).shape != (3,) or not np.isfinite(self.cfg[name]).all():
                raise ValueError('Delivery vectors must contain three finite values')
        if any(v <= 0 for v in self.cfg['workspace_half_extent_m']):
            raise ValueError('Workspace half extents must be positive')
        if not self.valid_final_offset(self.cfg['final_offset']):
            raise ValueError('Invalid final TCP height or displacement from tracking offset')
        node.add_on_set_parameters_callback(self.validate_parameters)
        for name in ('hand_missing_frames', 'release_min_samples', 'slowdown_frames', 'resume_samples'):
            if type(self.cfg[name]) is not int or self.cfg[name] < 1:
                raise ValueError(name + ' must be a positive integer')
        for name in ('keep_vertical_down', 'use_start_pose'):  # 避免字符串 false 被当作真值
            if type(self.cfg[name]) is not bool:
                raise ValueError('delivery_' + name + ' must be a boolean')
        start_pose = np.asarray(self.cfg['start_pose_deg'], dtype=float)  # 固定关节目标不使用手部坐标或 IK 迭代
        if start_pose.shape != (6,) or not np.isfinite(start_pose).all() or np.any(np.abs(start_pose) > 360.):
            raise ValueError('delivery_start_pose_deg requires six finite joint angles within +/-360 degrees')
        self.start_joints = np.deg2rad(start_pose)  # 发给控制器的关节位置统一使用弧度
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, node)
        self.fk_client = node.create_client(GetPositionFK, '/compute_fk')
        self.ik_client = node.create_client(GetPositionIK, '/compute_ik')
        self.cartesian_client = node.create_client(GetCartesianPath, '/compute_cartesian_path')
        self.motion = ActionClient(node, FollowJointTrajectory,
                                   '/scaled_joint_trajectory_controller/follow_joint_trajectory')
        self.release_client = node.create_client(Trigger, '/gripper/release')
        self.controller_parameters = node.create_client(GetParameters, '/scaled_joint_trajectory_controller/get_parameters')  # 启动前确认五次插值和参考状态衔接配置
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.state_pub = node.create_publisher(String, '/delivery/state', latched)
        self.hand_sub = node.create_subscription(PoseStamped, '/delivery/hand_pose', self.hand_callback, 1)
        self.visible_sub = node.create_subscription(Bool, '/hand_pose/right_visible', self.visibility_callback, 1)
        self.joint_sub = node.create_subscription(JointState, '/joint_states', self.joint_callback, 1)
        self.reference_sub = node.create_subscription(JointTrajectoryControllerState,
            '/scaled_joint_trajectory_controller/controller_state', self.reference_callback, 1)  # 不订阅已弃用的 state 话题
        self.scaling_sub = node.create_subscription(Float64,
            '/speed_scaling_state_broadcaster/speed_scaling', self.scaling_callback, 1)  # UR 2.x 此话题发布百分数
        self.stop_service = node.create_service(Trigger, '/delivery/stop', self.stop_callback)
        self.state, self.generation = 'IDLE', 0
        self.hand = self.joints = self.joint_velocities = None
        self.hand_stamp = self.hand_received = self.joint_stamp = self.joint_received = None
        self.ik_future = self.send_future = self.release_future = None
        self.release_tool = True
        self.reference = self.reference_stamp = self.reference_received = None
        self.scaling = self.scaling_received = None
        self.configuration_future = None
        self.configuration_ready = False
        self.goals, self.goal_sequence = {}, 0  # 保留所有尚未确认终态的目标
        self.last_replan = -math.inf
        self.last_tick = time.monotonic()
        self.cancel_since = self.stop_outcome = self.loss_since = self.loss_stamp = None
        self.missing_frames = self.stable_samples = 0
        self.stable_anchor = self.stable_since = None
        self.ever_sent = False
        self.unconfirmed_io = False  # 接受结果未知的运动或释放服务不能按“已停止”清理
        self.terminal_proof = self.settled_since = None  # 旧句柄回收必须有更新目标的真实终态证据
        self.prepared = self.start_pose_sent = False  # 一轮递送最多尝试一次预设起始位置
        self.hand_wait_started = None  # 起始位姿到位后才开始计算该阶段等手的时间
        self.handover_pending = self.handover_braking = False
        self.reset_tracking()
        self.brake_started = None
        self.search_future = None
        self.final_future = None
        self.timer = node.create_timer(1. / self.cfg['control_rate_hz'], self.tick,
                                       clock=Clock(clock_type=ClockType.STEADY_TIME))  # I/O 停止期限不依赖 ROS 时间继续前进
        self.set_state('IDLE')

    @property
    def active(self):
        return self.state != 'IDLE'

    def valid_final_offset(self, value):
        offset = np.asarray(value, dtype=float)
        return (offset.shape == (3,) and np.isfinite(offset).all()
                and offset[2] > self.cfg['final_position_tolerance_m']
                and np.linalg.norm(offset-self.cfg['offset']) <= self.cfg['final_max_distance_m'])

    def validate_parameters(self, parameters):
        for param in parameters:
            if param.name == 'delivery_final_offset' and (
                    param.type_.value != ParameterType.PARAMETER_DOUBLE_ARRAY or not self.valid_final_offset(param.value)):
                return SetParametersResult(successful=False, reason='Expected [x,y,z] in metres within final bounds')
        return SetParametersResult(successful=True)

    def set_state(self, state):
        self.state = state
        self.state_pub.publish(String(data=state))
        self.node.get_logger().info('Delivery state: ' + state)

    @staticmethod
    def stamp_ns(stamp):
        return stamp.sec * 1_000_000_000 + stamp.nanosec

    def source_fresh(self, stamp, timeout=None):
        age = (self.node.get_clock().now().nanoseconds - stamp) / 1e9
        return 0 <= age <= (self.cfg['pose_timeout_sec'] if timeout is None else timeout)

    def fresh_hand(self, now):
        return (self.hand is not None and self.hand_stamp is not None and self.source_fresh(self.hand_stamp)
                and now - self.hand_received <= self.cfg['pose_timeout_sec'])

    def fresh_joints(self, now):
        return (self.joints is not None and self.source_fresh(self.joint_stamp, self.cfg['feedback_timeout_sec'])
                and now - self.joint_received <= self.cfg['feedback_timeout_sec'])

    def fresh_reference(self, now):
        return (self.reference is not None and self.source_fresh(self.reference_stamp, self.cfg['feedback_timeout_sec'])
                and now-self.reference_received <= self.cfg['feedback_timeout_sec'])

    def fresh_scaling(self, now):
        return self.scaling is not None and now-self.scaling_received <= self.cfg['feedback_timeout_sec']

    def reference_callback(self, msg):
        try:
            indices = [msg.joint_names.index(name) for name in JOINTS]
            point = msg.reference  # 使用上一指令的导数，不能把运动中的起始速度强制置零
            q = np.array([point.positions[i] for i in indices])
            v = np.array([point.velocities[i] for i in indices])
            if not point.accelerations and self.ever_sent and np.max(np.abs(v)) > self.cfg['stopped_velocity_rad_s']:
                return  # 运动中不能把缺失的参考加速度伪装成零来规划衔接
            a = np.array([point.accelerations[i] for i in indices]) if point.accelerations else np.zeros(6)
            stamp = self.stamp_ns(msg.header.stamp)
            if not np.isfinite([q, v, a]).all() or not self.source_fresh(stamp, self.cfg['feedback_timeout_sec']):
                return
            if self.reference_stamp is not None and stamp <= self.reference_stamp:
                return
            self.reference, self.reference_stamp, self.reference_received = (q, v, a), stamp, time.monotonic()
        except (ValueError, IndexError):
            return  # 不完整的指令状态不能作为连续衔接依据

    def scaling_callback(self, msg):
        if math.isfinite(msg.data) and 0 <= msg.data <= 100:
            self.scaling, self.scaling_received = float(msg.data)/100., time.monotonic()  # 官方 UR 2.x 驱动发布百分数

    def check_controller_configuration(self):
        if self.configuration_future is not None:
            if time.monotonic()-self.configuration_started > self.cfg['response_timeout_sec']:
                self.stop('FAILED', 'Controller parameter response timeout')
            return
        if self.configuration_ready or not self.controller_parameters.service_is_ready():
            return
        request = GetParameters.Request()
        request.names = ['open_loop_control', 'interpolation_method', 'set_last_command_interface_value_as_state_on_activation']
        self.configuration_started = time.monotonic()
        try:
            self.configuration_future = self.controller_parameters.call_async(request)
            self.configuration_future.add_done_callback(self.configuration_done)
        except Exception as error:
            self.stop('FAILED', 'Controller parameter query failed: ' + str(error))

    def configuration_done(self, future):
        if future is not self.configuration_future:
            return  # 超时、停止或上一会话的配置响应不得改变新会话
        try:
            values = future.result().values
            self.configuration_ready = (len(values) == 3
                and values[0].type == ParameterType.PARAMETER_BOOL and values[0].bool_value
                and values[1].type == ParameterType.PARAMETER_STRING and values[1].string_value == 'splines'
                and values[2].type == ParameterType.PARAMETER_BOOL and not values[2].bool_value)  # 缺失参数不能按默认 false 误判通过
            if not self.configuration_ready:
                self.stop('FAILED', 'Restart controller with open_loop_control=true, interpolation_method=splines and activation state=false')
        except Exception as error:
            self.stop('FAILED', 'Controller parameter query failed: ' + str(error))
        finally:
            self.configuration_future = None

    def actual_stopped(self, now):
        return self.fresh_joints(now) and max(abs(v) for v in self.joint_velocities) <= self.cfg['stopped_velocity_rad_s']

    def joint_callback(self, msg):
        try:
            indices = [msg.name.index(name) for name in JOINTS]  # 消息数组顺序可与课程模型顺序不同
            q, dq = np.array([msg.position[i] for i in indices]), np.array([msg.velocity[i] for i in indices])
            stamp = self.stamp_ns(msg.header.stamp)
            if not np.isfinite(q).all() or not np.isfinite(dq).all() or not self.source_fresh(stamp):
                return
            if self.joint_stamp is not None and stamp <= self.joint_stamp:
                return  # 重发旧关节状态不能刷新实际停止依据
            self.joints, self.joint_velocities = q, dq
            self.joint_stamp, self.joint_received = stamp, time.monotonic()
            if (getattr(self.node, 'ingress', None) and self.node.stopping()
                    and max(abs(v) for v in dq) > self.cfg['stopped_velocity_rad_s']):
                self.node.ingress.observe_motion()
        except (ValueError, IndexError):
            return  # 缺失实际位置或速度时不把未知状态当作已停稳

    def reset_stability(self):
        self.stable_anchor = self.stable_since = None
        self.stable_samples = 0

    def reset_tracking(self):
        self.filtered_hand = None
        self.valid_samples = 0
        self.slowdown_since = None
        self.brake_planned = False
        self.ramp_duration = self.cfg['tracking_ramp_sec']
        self.tracking_elapsed = None

    def update_hand_filter(self, point, stamp):
        """只平滑跟随目标。按采集间隔调节增益，大幅移动时快速接近实测值。"""
        dt = (stamp-self.hand_stamp)/1e9 if self.hand_stamp is not None else math.inf
        if self.filtered_hand is None or dt > self.cfg['slowdown_timeout_sec']:
            self.filtered_hand = point.copy()
            self.valid_samples = 1
            return
        delta = point-self.filtered_hand
        ratio = np.linalg.norm(delta)/self.cfg['hand_filter_scale_m']
        alpha = -math.expm1(-dt*(1. + ratio*ratio)/self.cfg['hand_filter_tau_sec'])
        self.filtered_hand += alpha*delta
        self.valid_samples += 1

    def hand_callback(self, msg):
        if self.state in ('BRAKING', 'FINAL_APPROACH'):
            return
        stamp = self.stamp_ns(msg.header.stamp)
        point = np.array([msg.pose.position.x, msg.pose.position.y, msg.pose.position.z])
        if msg.header.frame_id != self.cfg['frame'] or not np.isfinite(point).all() or not self.source_fresh(stamp):
            if self.state in ('TRACKING', 'PAUSED'):
                self.pause('Invalid or stale hand pose')
            return
        if ((self.hand_stamp is not None and stamp <= self.hand_stamp)
                or (self.loss_stamp is not None and stamp <= self.loss_stamp)):
            return  # 停止前采集的迟到图像不能恢复旧会话
        if ((self.state == 'PAUSED' or self.slowdown_since is not None)
                and not self.source_fresh(stamp, self.cfg['slowdown_timeout_sec'])):
            return  # 迟到的手部测量不计入连续恢复帧
        now = time.monotonic()
        gap = self.hand_stamp is not None and (stamp-self.hand_stamp)/1e9 > self.cfg['pose_timeout_sec']
        self.update_hand_filter(point, stamp)
        self.hand, self.hand_stamp, self.hand_received = point, stamp, now
        if self.active:
            if gap or self.stable_anchor is None or np.linalg.norm(point-self.stable_anchor) > self.cfg['hand_stable_radius_m']:
                self.stable_anchor, self.stable_since, self.stable_samples = point.copy(), now, 1
            else:
                self.stable_samples += 1

    def visibility_callback(self, msg):
        if msg.data:
            self.missing_frames = 0
            return
        if self.state in ('TRACKING', 'PAUSED'):
            self.missing_frames += 1
            self.ik_future = None  # 丢弃漏检前在途的逆解，不能继续向旧手心追加目标
            self.valid_samples = 0
            self.loss_stamp = self.node.get_clock().now().nanoseconds
            self.reset_stability()  # 漏检容错期间不能累计稳定接手时间
            if self.missing_frames >= self.cfg['hand_missing_frames']:
                self.pause('Consecutive invalid hand detections')
            elif self.state == 'TRACKING' and self.missing_frames >= self.cfg['slowdown_frames']:
                self.begin_slowdown(time.monotonic())
        elif self.state == 'MOVING_TO_START' or (self.state == 'WAITING_HAND' and self.cfg['use_start_pose']):
            self.missing_frames += 1  # 初始移动本来就允许没有手，仅用于禁止用旧手部缓存切换
            self.reset_stability()  # 没看到手时不累计接手稳定时间，不取消预设移动

    def current_pose(self):
        transform = self.tf_buffer.lookup_transform(self.cfg['frame'], self.cfg['tcp_frame'], rclpy.time.Time())
        if not self.source_fresh(self.stamp_ns(transform.header.stamp)):
            raise ValueError('TCP transform is stale')
        self.tcp_stamp = self.stamp_ns(transform.header.stamp)
        t, q = transform.transform.translation, transform.transform.rotation
        pose = np.eye(4)
        pose[:3, :3] = Rotation.from_quat([q.x, q.y, q.z, q.w]).as_matrix()
        pose[:3, 3] = [t.x, t.y, t.z]
        return pose  # 使用实机标定模型的 TF，不照搬课程的 MuJoCo 连杆尺寸

    def request_start(self, msg=None, *, release_tool=True, world_rotation=None):
        now = time.monotonic()
        if (self.active or not self.motion.server_is_ready() or not self.ik_client.service_is_ready()
                or (not self.cfg['use_start_pose'] and not self.actual_stopped(now))):  # 新准备阶段可先受理请求，再限时等待真实停稳
            return False
        if world_rotation is not None and self.cfg['frame'] != 'world':
            self.node.get_logger().error('Held tool orientation requires delivery_frame=world')
            return False
        self.held_orientation = world_rotation.as_matrix() if world_rotation is not None else None
        # Read once per task. Runtime tuning must not redirect a handover already in progress.
        self.cfg['final_offset'] = list(self.node.get_parameter('delivery_final_offset').value)
        self.generation += 1
        self.release_tool = release_tool
        self.stop_outcome = self.cancel_since = self.loss_since = self.loss_stamp = None
        self.missing_frames, self.ever_sent, self.unconfirmed_io = 0, False, False
        self.configuration_ready = False
        self.configuration_future = None
        self.last_replan, self.last_tick = -math.inf, now
        self.goals.clear()
        self.terminal_proof = self.settled_since = None  # 不把上一轮的停稳证据用于本轮
        self.prepared = self.start_pose_sent = False  # 第二轮要根据新的手部测量重新选择启动路径
        self.hand_wait_started = None
        self.handover_pending = self.handover_braking = False
        self.reset_tracking()
        self.hand = self.hand_stamp = self.hand_received = None  # 空触发须等新观测，不复用空闲时可能已丢手的缓存
        self.reset_stability()
        self.started = now
        self.set_state('WAITING_HAND')
        if msg is not None and msg.header.frame_id:
            self.hand_callback(msg)  # 兼容原 placing_command 携带首帧位姿的接口
        return True

    def begin_tracking(self):
        """在实际开始追踪处初始化原 PBVS，运动中的切换不要求停下来。"""
        try:
            initial_pose = self.current_pose()  # 使用交接瞬间的实际 TCP，保留原算法的起点定义
        except (TransformException, ValueError):
            return False  # 等待可用 TF，不伪造 TCP 位姿
        center, extent = initial_pose[:3, 3], np.asarray(self.cfg['workspace_half_extent_m'])
        # Held tools retain the full startup TCP basis, including its calibrated tilt.
        self.downward_orientation = self.held_orientation
        if self.downward_orientation is None and self.cfg['keep_vertical_down']:
            self.downward_orientation = vertical_down_rotation(initial_pose[:3, :3])
        self.controller = PBVSController(kp=self.cfg['pbvs_kp'], max_translation_step=self.cfg['max_translation_step_m'],
            max_rotation_step=self.cfg['max_rotation_step_rad'], position_error_threshold=self.cfg['position_tolerance_m'],
            rotation_error_threshold=self.cfg['rotation_tolerance_rad'], workspace_min=center-extent if self.cfg['workspace_enabled'] else None,
            workspace_max=center+extent if self.cfg['workspace_enabled'] else None)  # 与原 tracking 完全相同的 PBVS 参数和工作区计算
        self.cancel_search_plan()
        self.handover_pending = self.state == 'MOVING_TO_START' and self.start_pose_sent
        self.set_state('TRACKING')
        return True

    def pause(self, reason):
        if self.state not in ('TRACKING', 'PAUSED'):
            return
        self.hand = None
        self.filtered_hand = None
        self.valid_samples = 0
        self.reset_stability()
        if self.state != 'PAUSED':
            now = time.monotonic()
            self.ik_future = None
            self.tracking_elapsed = None
            self.brake_planned = self.handover_braking or self.brake_planned
            self.slowdown_since = None
            self.handover_pending = self.handover_braking = False
            self.node.get_logger().warning('Delivery paused: ' + reason)
            # Keep ownership of a pending acceptance. A late IK result is
            # discarded by identity, but a pending action must still be tracked.
            if self.send_future is not None or not self.stationary(now):
                self.brake_started = now
                self.set_state('BRAKING')
                return
            self.wait_after_loss(now)
        self.cancel_motion()

    def stationary(self, now):
        return (self.actual_stopped(now) and self.fresh_reference(now)
                and np.max(np.abs(self.reference[1])) <= 1e-4
                and np.max(np.abs(self.reference[2])) <= 1e-3)

    def wait_after_loss(self, now):
        self.generation += 1
        self.loss_since = now
        self.loss_stamp = self.node.get_clock().now().nanoseconds
        self.hand = None
        self.reset_stability()
        self.set_state('PAUSED')

    def begin_slowdown(self, now):
        if self.slowdown_since is not None:
            return
        self.slowdown_since = now
        self.loss_stamp = self.node.get_clock().now().nanoseconds
        self.valid_samples = 0
        self.filtered_hand = None
        self.reset_stability()
        self.ik_future = None
        self.brake_planned = self.handover_braking

    def recent_hand(self, now):
        return (self.fresh_hand(now) and self.source_fresh(self.hand_stamp, self.cfg['slowdown_timeout_sec'])
                and now-self.hand_received <= self.cfg['slowdown_timeout_sec'])

    def resume_ready(self, now):
        return (self.missing_frames == 0 and self.valid_samples >= self.cfg['resume_samples']
                and self.recent_hand(now))

    def resume_tracking(self):
        self.loss_since = self.loss_stamp = self.cancel_since = self.slowdown_since = None
        self.ramp_duration = self.cfg['resume_ramp_sec']
        self.tracking_elapsed = None
        self.brake_planned = False
        if self.state == 'PAUSED':
            self.set_state('TRACKING')

    def follow_ready(self, now):
        if not self.recent_hand(now):
            self.begin_slowdown(now)  # 包括检测节点断流、无可用世界坐标定位
        if self.slowdown_since is None:
            return self.missing_frames == 0 and self.valid_samples > 0
        if now-self.slowdown_since >= self.cfg['pose_timeout_sec']:
            self.pause('Hand observations did not recover')
        elif self.resume_ready(now) and self.send_future is None and not self.unconfirmed_io and self.scaling > 0:
            self.resume_tracking()
            return True
        elif self.send_future is None and not self.unconfirmed_io and self.scaling > 0:
            self.brake_once()
        return False

    def advance_braking(self, now):
        # Give a slowed controller the full virtual stop duration. The ordinary
        # goal watchdog still checks acceptance and execution failures.
        if self.scaling == 0 and self.actual_stopped(now):
            self.wait_after_loss(now)
            self.cancel_motion()
            return
        if self.send_future is not None or self.unconfirmed_io:
            return
        if not self.goals:
            proof = self.terminal_proof
            if self.stationary(now) and (not proof or min(self.reference_stamp, self.joint_stamp) > proof[2]):
                self.wait_after_loss(now)
            elif now - max(self.brake_started, proof[1] if proof else 0.) > self.cfg['cancel_timeout_sec']:
                self.stop('FAILED', 'Delivery deceleration timeout')
            return
        self.brake_once()

    def brake_once(self):
        record = self.goals.get(self.goal_sequence)
        if self.brake_planned or record is None or self.scaling == 0:
            return
        self.brake_planned = True
        if self.handover_pending:
            self.handover_braking = True
        try:
            self.shorten_motion(record, self.cfg['brake_min_duration_sec'])
        except ValueError as error:
            self.stop('FAILED', 'Invalid braking reference: ' + str(error))

    def shorten_motion(self, record, minimum):
        """可行时缩短当前轨迹，保持运动方向。已接近终点时沿用原轨迹减速。"""
        curve = plan_braking(*self.predicted_reference(), record['target'],
                             record['duration'] - record['progress'],
                             .8*self.cfg['joint_velocity_rad_s'],
                             .8*self.cfg['joint_acceleration_rad_s2'],
                             minimum)
        if curve is not None:
            self.send_curve(curve)

    def handover_ready(self, now):
        """找手段较快时先减速，进入低速区后允许第一条 IK 在减速结束前接替。"""
        if not self.handover_pending:
            return True
        if self.send_future is not None or self.scaling == 0:
            return False
        record = self.goals.get(self.goal_sequence)
        _, velocity, acceleration = self.predicted_reference()
        # 同时检查实测速度和控制器的名义速度，避免低倍率时误判。
        speed = max(np.max(np.abs(velocity)), np.max(np.abs(self.joint_velocities)))
        if (speed <= .15 * .8 * self.cfg['joint_velocity_rad_s']
                and np.max(np.abs(acceleration)) <= .25 * .8 * self.cfg['joint_acceleration_rad_s2']):
            return True
        if record is not None and not self.handover_braking:
            self.handover_braking = True
            try:
                self.shorten_motion(record, max(self.cfg['brake_min_duration_sec'],
                                                self.cfg['trajectory_min_duration_sec']))
            except ValueError as error:
                self.stop('FAILED', 'Invalid handover reference: ' + str(error))
        elif record is None and self.terminal_proof and now-self.terminal_proof[1] > self.cfg['execution_margin_sec']:
            self.stop('FAILED', 'Start pose handover did not settle')
        return False

    def cancel_motion(self):
        if self.goals and self.cancel_since is None:
            self.cancel_since = time.monotonic()
        now = time.monotonic()  # 停止检查始终使用单调时钟
        for goal_id, record in list(self.goals.items()):
            if record['handle'] is None or record['cancel_requested']:
                continue
            if self.endpoint_settled(record, now):  # 避免 RT 刚设置成功、非 RT 尚未发布结果时再发取消
                continue  # 仍保留目标记录，必须等待实际 Action 终态，绝不直接视为完成
            if now-record.get('cancel_attempt', -math.inf) < self.cfg['response_timeout_sec']:
                continue  # 拒绝或通信异常后有界重试，不在每个控制周期刷取消请求
            try:
                record['cancel_attempt'] = now  # 记录本次取消的起点
                record['cancel_requested'] = True
                future = record['handle'].cancel_goal_async()  # 迟到接受的目标同样走此路径
                future.add_done_callback(lambda response, gid=goal_id: self.cancel_done(response, gid))  # 取消接受不等于运动已停止
            except Exception as error:
                record['cancel_requested'] = False
                self.node.get_logger().error('Cancel request failed: ' + str(error))

    def endpoint_settled(self, record, now):
        """只有参考已精确到本目标终点、实测停稳时，才等待正常结果而不再取消。"""
        target = record.get('target')  # 旧目标与新目标不能共用同一个到位判据
        return (target is not None and self.fresh_reference(now) and self.actual_stopped(now)
                and np.max(np.abs(self.reference[0]-target)) <= 1e-6  # 参考必须确实走到了该终点
                and np.max(np.abs(self.reference[1])) <= 1e-4  # 参考速度不能仅因 UR 缩放为零而假停
                and np.max(np.abs(self.reference[2])) <= 1e-3  # 参考加速度也必须归零
                and np.max(np.abs(self.joints-target)) <= .01)  # 实测必须接近目标，不能只靠参考状态

    def cancel_done(self, future, goal_id):
        record = self.goals.get(goal_id)  # 上一轮已清理的响应不能影响新一轮
        if record is None:
            return
        try:
            code = future.result().return_code  # 明确检查服务端的取消结果
            if code == CancelGoal.Response.ERROR_GOAL_TERMINATED:
                self.goals.pop(goal_id, None)  # 服务端已确认终态；仍由 tick 检查实测停稳后释放工作流
                self.record_terminal(goal_id)  # 仅最新请求的终态可以证明旧目标已被接替
                self.node.get_logger().info(f'Delivery goal {goal_id} was already terminal')
            elif code != CancelGoal.Response.ERROR_NONE:
                record['cancel_requested'] = False  # 拒绝或未知 ID 都不能伪装成已终止
                self.node.get_logger().warning(f'Delivery cancel rejected for goal {goal_id}: code={code}')
        except Exception as error:
            record['cancel_requested'] = False  # 允许稍后重试取消，目标占用仍保留
            self.node.get_logger().warning('Delivery cancel response failed: ' + str(error))

    def stop_details(self, now):
        """输出未能完成停止的具体条件，避免只看到 FAULT 却不知原因。"""
        goals = [(gid, getattr(r['handle'], 'status', 'unknown'), r['cancel_requested']) for gid, r in self.goals.items()]
        return (f'goals(id,status,cancel)={goals}, send_pending={self.send_future is not None}, '
                f'release_pending={self.release_future is not None}, unknown_io={self.unconfirmed_io}, '
                f'actual_stopped={self.actual_stopped(now)}, reference_fresh={self.fresh_reference(now)}, '
                f'latest_terminal={None if self.terminal_proof is None else self.terminal_proof[0]}')  # 方便核对是否只有历史句柄尚未回收

    def record_terminal(self, goal_id):
        if goal_id == self.goal_sequence:  # 旧目标的迟到结果不能证明新的请求已经完成
            self.terminal_proof = (goal_id, time.monotonic(), self.node.get_clock().now().nanoseconds)
            self.settled_since = None  # 每次新的终态都重新收集停稳证据

    def retire_superseded(self, now):
        """最新有限目标终止且后续反馈持续停稳后，回收控制器遗留的旧 Action 句柄。"""
        proof = self.terminal_proof  # 不按等待时长猜测最新目标是否已结束
        if (proof is None or proof[0] != self.goal_sequence or self.send_future is not None
                or self.ik_future is not None or self.unconfirmed_io or not self.goals
                or any(gid >= proof[0] or not r['superseded'] or r['handle'] is None for gid, r in self.goals.items())):
            self.settled_since = None  # 有未知接受结果或仍可能活动的目标时，不能解除占用
            return
        if (not self.actual_stopped(now) or not self.fresh_reference(now)
                or self.joint_stamp <= proof[2] or self.reference_stamp <= proof[2]
                or np.max(np.abs(self.reference[1])) > 1e-4 or np.max(np.abs(self.reference[2])) > 1e-3
                or np.max(np.abs(self.reference[0]-self.joints)) > .01):
            self.settled_since = None  # 必须收到最新终态之后的实测与参考反馈，瞬间看似静止不算完成
            return
        if self.settled_since is None:
            self.settled_since = now  # 连续停稳计时由新反馈启动
        if now-self.settled_since >= self.cfg['stop_settle_sec']:
            retired = list(self.goals)  # 仅剩的全是已被最新终止目标接替的历史句柄
            self.goals.clear()  # 不包含最新活动目标或接受结果未知的目标
            self.node.get_logger().info(f'Delivery retired superseded goals {retired} after goal {proof[0]} terminated and feedback settled')

    def stop_callback(self, request, response):
        self.stop('CANCELED', 'Stop requested')
        response.success, response.message = True, 'Stop requested; inspect /delivery/state'
        return response

    def stop(self, outcome, message):
        if not self.active:
            return
        if self.stop_outcome is None:
            self.cancel_search_plan()
            if self.final_future is not None:
                self.final_future.cancel()
                self.final_future = None
            self.stop_outcome = (outcome, message)
            self.node.get_logger().info('Delivery stopping: ' + message)  # 在进入 FAULT 前也能看到原始停止原因
            if self.cancel_since is None:
                self.cancel_since = time.monotonic()  # 已发取消的期限不能被最终停止重新延长
            self.generation += 1
            self.ik_future = None
            self.configuration_future = None  # 只读查询无需继续等，迟到响应通过 identity 检查丢弃
            self.set_state('STOPPING')
        self.cancel_motion()

    def finish(self):
        outcome, message = self.stop_outcome
        self.set_state(outcome)
        self.node.get_logger().info('Delivery finished: ' + outcome + ': ' + message)
        self.state = 'IDLE'  # 外部保留终态，内部允许新会话
        self.on_finished()

    def tick(self):
        if getattr(self.node, "stopping", lambda: False)():
            self.stop("CANCELED", "Stop requested")
        if not self.active:
            return
        now = time.monotonic()
        elapsed, self.last_tick = max(0., now-self.last_tick), now
        if elapsed > self.cfg['feedback_timeout_sec']:
            self.settled_since = None  # 执行器长时间卡顿后不能把无采样的时间也算作连续停稳
        self.retire_superseded(now)  # 停止和正常到位都允许回收失去结果通知的历史句柄
        pending = bool(self.goals or self.send_future is not None or self.release_future is not None or self.unconfirmed_io)  # 接受结果未知的发送同样占用会话
        if self.state in ('STOPPING', 'FAULT'):
            self.cancel_motion()
            pending = bool(self.goals or self.send_future is not None or self.release_future is not None or self.unconfirmed_io)  # 取消回调可能已确认目标终态，重新计算
            if not pending and (not self.ever_sent or self.actual_stopped(now)):
                self.finish()
            elif now-self.cancel_since > self.cfg['cancel_timeout_sec'] and self.state != 'FAULT':
                self.node.get_logger().error('Delivery stop confirmation timeout: ' + self.stop_details(now))  # 明确记录缺失的是终态还是实测停稳
                self.set_state('FAULT')  # 未知服务结果或未确认停止时不让出工作流
            return
        if self.state == 'RELEASING':
            if now-self.release_started > self.cfg['release_service_timeout_sec']:
                self.stop('FAILED', 'Gripper release response timeout')
            return
        if self.state == 'WAITING_HAND':
            self.check_controller_configuration()
            if self.state != 'WAITING_HAND':
                return
            wait_origin = self.hand_wait_started if self.hand_wait_started is not None else self.started  # 移动结束后单独计算等手时间
            if now-wait_origin > self.cfg['start_hand_wait_sec']:
                self.stop('FAILED', 'Timed out waiting for hand, joint/reference/scaling feedback, controller configuration or TF')
                return
            has_hand = self.recent_hand(now) and self.missing_frames == 0
            if (not self.configuration_ready or not self.fresh_joints(now)
                    or not self.fresh_reference(now) or not self.fresh_scaling(now)):
                return
            if not has_hand and not self.cfg['use_start_pose']:
                return
            if not has_hand and not self.start_pose_sent and now-self.started < self.cfg['first_hand_wait_sec']:
                return  # 给本次递送的新手部测量留出时间，避免刚起步就反向
            if not self.prepared:
                if not self.stationary(now):
                    return  # 只有接管前需要实际和参考停稳，初始移动到 tracking 的交接不再停一次
                if np.max(np.abs(self.reference[0]-self.joints)) > .05:
                    self.stop('FAILED', 'Controller reference differs from actual joints at startup')
                    return  # 防止全零或旧参考成为第一条运动的起点
                self.prepared = True  # 接管确认在本轮只做一次
            if has_hand:
                if not self.begin_tracking():
                    return  # 等待交接所需的 TCP TF
            elif not self.start_pose_sent:
                self.set_state('MOVING_TO_START')  # 无手时先去预设关节位置，不进入丢手暂停
            else:
                return  # 已经到达预设位置，保持静止等手，不来回重复移动
        if self.state == 'PAUSED':
            self.cancel_motion()  # 取消被拒绝或通信异常时，暂停期间也要继续有界重试
            pending = bool(self.goals or self.send_future is not None or self.release_future is not None or self.unconfirmed_io)  # 使用本轮取消处理后的状态
            if now-self.loss_since >= self.cfg['hand_lost_timeout_sec']:
                self.stop('FAILED', 'Hand or controller feedback recovery timeout')
            elif (self.resume_ready(now) and not pending and self.actual_stopped(now)
                  and self.fresh_reference(now) and self.fresh_scaling(now)
                  and np.max(np.abs(self.reference[1])) <= self.cfg['stopped_velocity_rad_s']):
                self.resume_tracking()
            return
        if self.state == 'TRACKING' and not self.fresh_hand(now):
            self.pause('Hand pose expired')
            return
        if not self.fresh_joints(now):
            self.stop('FAILED', 'Joint feedback is stale')  # 未知实际状态时不能继续执行或一直假装在追踪
            return
        if not self.fresh_reference(now) or not self.fresh_scaling(now):
            self.stop('FAILED', 'Controller reference or UR speed-scaling feedback is stale')
            return
        for record in list(self.goals.values()):
            if record['handle'] is None and now-record['sent'] > self.cfg['response_timeout_sec']:
                self.stop('FAILED', 'Joint trajectory goal response timeout')
                return
            if record['handle'] is not None:
                record['progress'] += elapsed*self.scaling  # 按 UR 缩放后的虚拟时间检查执行，不再用原始墙钟误判低速
                duration = record['retirement_duration'] if record['superseded'] else record['duration']
                if record['progress'] > duration + self.cfg['execution_margin_sec']:
                    reason = 'Superseded trajectory result timeout' if record['superseded'] else 'Joint trajectory execution timeout'
                    self.stop('FAILED', reason)
                    return
        if self.state == 'BRAKING':
            self.advance_braking(now)
            return
        if self.state == 'FINAL_APPROACH':
            try:
                self.advance_final(now)
            except Exception as error:
                self.stop('FAILED', 'Final approach failed: ' + str(error))
            return
        if self.state == 'MOVING_TO_START':
            if not (self.recent_hand(now) and self.missing_frames == 0 and self.begin_tracking()):
                self.advance_start_pose(now)  # 同一反馈与执行超时检查，同一轨迹发送接口
                return
        if not self.follow_ready(now):
            return
        if not self.handover_ready(now):
            self.ik_future = None  # 加速过程中发出的旧逆解不能在减速结束后接替
            return
        if self.tracking_elapsed is not None:
            self.tracking_elapsed += elapsed*self.scaling
        if self.ik_future is not None:
            if now-self.ik_started > self.cfg['response_timeout_sec']:
                self.stop('FAILED', 'IK response timeout')
            return
        # JTC 的 RT/非 RT 双缓冲可保留一个旧句柄，须容纳旧缓存、当前目标和一个新请求，不能卡在两个。
        if (self.send_future is not None or now-self.last_replan < 1./self.cfg['replan_rate_hz']
                or len(self.goals) >= 3 or self.scaling == 0):
            return
        try:
            current = self.current_pose()
            target = current.copy()
            target[:3, 3] = self.filtered_hand + self.cfg['offset']
            if self.downward_orientation is not None:  # 关闭时沿用每次实测姿态，不锁定任何 wrist 关节
                target[:3, :3] = self.downward_orientation  # 开启时通过原 PBVS 转角限步逐步调整至垂直朝下
            status, next_pose = self.controller.step(current, target)
            if status == self.controller.RESULT_ERROR_INVALID_INPUT:
                self.stop('FAILED', 'Invalid PBVS pose')
            elif status == self.controller.RESULT_FINISHED:
                stable = (self.missing_frames == 0 and self.stable_since is not None
                          and now-self.stable_since >= self.cfg['hand_stable_hold_sec']
                          and self.stable_samples >= self.cfg['release_min_samples'])
                raw_error = np.linalg.norm(self.hand + self.cfg['offset'] - current[:3, 3])
                if (stable and raw_error < self.cfg['position_tolerance_m']
                        and not self.goals and self.stationary(now)):
                    self.begin_final(current, target, now)
            else:
                self.request_ik(next_pose)
        except (TransformException, ValueError) as error:
            self.stop('FAILED', str(error))

    def begin_final(self, current, target, now):
        """Freeze one world-frame goal. Subsequent observations cannot redirect this move."""
        if (not self.source_fresh(self.hand_stamp, self.cfg['feedback_timeout_sec'])
                or not self.source_fresh(self.tcp_stamp, self.cfg['feedback_timeout_sec'])):
            return
        self.final_pose = target.copy()
        xyz = self.hand + self.cfg['final_offset']
        self.final_pose[:3, 3] = xyz
        distance = np.linalg.norm(xyz-current[:3, 3])
        if (not np.isfinite(distance) or distance > self.cfg['final_max_distance_m']
                or np.any(xyz < self.controller.workspace_min) or np.any(xyz > self.controller.workspace_max)):
            raise ValueError('Final handover target outside delivery bounds')
        if distance <= self.cfg['final_position_tolerance_m']:
            self.begin_release(now)
            return
        if not self.cartesian_client.service_is_ready():
            raise ValueError('Final Cartesian path service unavailable')
        self.final_start = self.reference[0].copy()
        self.final_started = now
        self.final_distance = distance
        request = self.cartesian_request(self.final_start, xyz, self.final_pose[:3, :3])
        self.set_state('FINAL_APPROACH')
        try:
            self.final_future = self.cartesian_client.call_async(request)
        except Exception as error:
            self.stop('FAILED', 'Final Cartesian path request failed: ' + str(error))

    def cartesian_request(self, start, xyz, rotation):
        request = GetCartesianPath.Request()
        request.header.frame_id = self.cfg['frame']
        request.group_name, request.link_name = 'ur5e_arm', self.cfg['tcp_frame']
        request.start_state.is_diff = True
        request.start_state.joint_state.name = list(JOINTS)
        request.start_state.joint_state.position = start.tolist()
        request.max_step, request.revolute_jump_threshold = .005, .25
        request.avoid_collisions = True
        waypoint = Pose()
        waypoint.position.x, waypoint.position.y, waypoint.position.z = map(float, xyz)
        q = Rotation.from_matrix(rotation).as_quat()
        waypoint.orientation.x, waypoint.orientation.y, waypoint.orientation.z, waypoint.orientation.w = map(float, q)
        request.waypoints.append(waypoint)
        return request

    def advance_final(self, now):
        # Wall-clock bound on using a frozen observation, even under speed scaling.
        elapsed = now-self.final_started
        if elapsed > self.cfg['final_timeout_sec']:
            raise ValueError('Locked handover target expired')
        if self.final_future is not None:
            if elapsed > self.cfg['response_timeout_sec']:
                raise ValueError('Cartesian path response timeout')
            if not self.final_future.done():
                return
            response = self.final_future.result()
            self.final_future = None
            if (not self.stationary(now) or self.scaling == 0
                    or np.max(np.abs(self.reference[0]-self.final_start)) > 1e-4
                    or np.max(np.abs(self.joints-self.final_start)) > .01):
                raise ValueError('Start state changed during final planning')
            self.send_final_path(response)
            return
        if self.goals or self.send_future is not None or not self.stationary(now):
            return
        proof = self.terminal_proof
        if (proof is None or proof[0] != self.goal_sequence or self.joint_stamp <= proof[2]
                or self.reference_stamp <= proof[2] or self.scaling == 0):
            return
        current = self.current_pose()
        orientation = Rotation.from_matrix(current[:3, :3].T @ self.final_pose[:3, :3]).magnitude()
        if (self.tcp_stamp > proof[2] and self.source_fresh(self.tcp_stamp, self.cfg['feedback_timeout_sec'])
                and self.endpoint_settled({'target': self.final_joints}, now)
                and np.linalg.norm(current[:3, 3]-self.final_pose[:3, 3]) <= self.cfg['final_position_tolerance_m']
                and orientation < self.cfg['rotation_tolerance_rad']):
            self.begin_release(now)

    def cartesian_positions(self, response, start):
        if response.error_code.val != 1 or not math.isclose(response.fraction, 1., abs_tol=1e-6):
            raise ValueError('Incomplete Cartesian path')
        trajectory = response.solution.joint_trajectory
        indices = [trajectory.joint_names.index(name) for name in JOINTS]
        positions = np.array([[point.positions[i] for i in indices] for point in trajectory.points])
        if (len(positions) < 2 or not np.allclose(positions[0], start, atol=1e-5, rtol=0.)
                or np.max(np.abs(np.diff(positions, axis=0))) > .25 or not np.isfinite(positions).all()):
            raise ValueError('Invalid Cartesian path start or joint jump')
        return positions

    def send_final_path(self, response):
        positions = self.cartesian_positions(response, self.final_start)
        if np.max(np.abs(positions-self.final_start)) > self.cfg['ik_max_joint_step_rad']:
            raise ValueError('Invalid final path start or joint jump')
        plan = plan_grasp_trajectory(positions, .8*self.cfg['joint_velocity_rad_s'],
                                     .8*self.cfg['joint_acceleration_rad_s2'], local_retiming=False)
        # Uniform time stretching preserves the Cartesian samples and C2 continuity.
        duration = max(plan.duration, self.cfg['trajectory_min_duration_sec'],
                       self.final_distance/self.cfg['final_speed_m_s'])
        if time.monotonic()-self.final_started + duration/self.scaling >= self.cfg['final_timeout_sec']:
            raise ValueError('Final path exceeds remaining handover time at current speed scaling')
        self.final_joints = positions[-1].copy()
        self.submit_cartesian_plan(plan, duration)

    def submit_cartesian_plan(self, plan, duration):
        stretch = duration/plan.duration
        goal = FollowJointTrajectory.Goal()
        goal.trajectory.joint_names = list(JOINTS)
        for t, q, v, a in zip(plan.times, plan.positions, plan.velocities, plan.accelerations):
            point = JointTrajectoryPoint()
            point.positions = q.tolist()
            point.velocities = (v/stretch).tolist()
            point.accelerations = (a/stretch**2).tolist()
            point.time_from_start.sec, point.time_from_start.nanosec = divmod(round(t*stretch*1e9), 10**9)
            goal.trajectory.points.append(point)
        self.submit_goal(goal, plan.positions[-1].copy(), duration)

    def cancel_search_plan(self):
        if self.search_future is not None:
            self.search_future.cancel()
            self.search_future = None

    def plan_held_search(self, now):
        """Reach the preset TCP position without rotating the instrument on the way."""
        if self.search_future is None:
            if not self.fk_client.service_is_ready() or not self.cartesian_client.service_is_ready():
                raise ValueError('MoveIt FK or Cartesian path service unavailable')
            request = GetPositionFK.Request()
            request.header.frame_id = self.cfg['frame']
            request.fk_link_names = [self.cfg['tcp_frame']]
            request.robot_state.is_diff = True
            request.robot_state.joint_state.name = list(JOINTS)
            request.robot_state.joint_state.position = self.start_joints.tolist()
            self.search_start = None
            self.search_requested = now
            self.search_future = self.fk_client.call_async(request)
            return
        if now - self.search_requested > self.cfg['response_timeout_sec']:
            raise ValueError('Start pose planning timeout')
        if not self.search_future.done():
            return
        response = self.search_future.result()
        self.search_future = None
        if self.search_start is None:
            if (response.error_code.val != 1 or len(response.pose_stamped) != 1
                    or response.pose_stamped[0].header.frame_id != self.cfg['frame']):
                raise ValueError('Start pose forward kinematics failed')
            p = response.pose_stamped[0].pose.position
            xyz = [p.x, p.y, p.z]
            if not np.isfinite(xyz).all():
                raise ValueError('Invalid start pose position')
            self.search_start = self.reference[0].copy()
            request = self.cartesian_request(self.search_start, xyz, self.held_orientation)
            request.max_velocity_scaling_factor = .2
            request.max_acceleration_scaling_factor = .2
            self.search_requested = now
            self.search_future = self.cartesian_client.call_async(request)
            return
        if (not self.stationary(now) or np.max(np.abs(self.reference[0]-self.search_start)) > 1e-4
                or np.max(np.abs(self.joints-self.search_start)) > .01):
            raise ValueError('Robot moved while planning start pose')
        positions = self.cartesian_positions(response, self.search_start)
        if np.max(np.abs(positions[-1]-self.start_joints)) > self.cfg['start_pose_tolerance_rad']:
            raise ValueError('Preset joints incompatible with held TCP orientation or IK branch')
        scale = self.cfg['start_pose_speed_scale']
        plan = plan_grasp_trajectory(positions, .8*self.cfg['joint_velocity_rad_s']*scale,
                                     .8*self.cfg['joint_acceleration_rad_s2']*scale**2, local_retiming=False)
        self.submit_cartesian_plan(plan, max(plan.duration, self.cfg['trajectory_min_duration_sec']/scale))
        self.start_pose_sent = True

    def advance_start_pose(self, now):
        """没有手时只发送一次有限的五次关节轨迹，到位后静止等手。"""
        close = np.max(np.abs(self.joints-self.start_joints)) <= self.cfg['start_pose_tolerance_rad']
        settled = self.actual_stopped(now) and np.max(np.abs(self.reference[1])) <= self.cfg['stopped_velocity_rad_s']
        pending = bool(self.goals or self.send_future is not None or self.unconfirmed_io)  # 未知目标响应不能当作起始位置已经到达
        if close and settled and not pending:
            self.cancel_search_plan()
            self.start_pose_sent = True  # 本来就在预设位置时，不发送零距离动作
            self.hand_wait_started = now  # 到位之后才开启现有的等手期限
            self.set_state('WAITING_HAND')
        elif not self.start_pose_sent and self.send_future is None and not self.goals and self.scaling > 0.:
            try:
                if self.held_orientation is not None:
                    self.plan_held_search(now)
                else:
                    self.send_joint_target(self.start_joints)
                    self.start_pose_sent = True
            except Exception as error:
                self.stop('FAILED', 'Cannot plan delivery start pose: ' + str(error))
        elif (self.start_pose_sent and not pending and self.terminal_proof is not None
              and now-self.terminal_proof[1] > self.cfg['execution_margin_sec']):
            self.stop('FAILED', 'Start pose trajectory ended but actual joints did not settle at the configured pose')

    def request_ik(self, next_pose):
        request = GetPositionIK.Request()
        ik = request.ik_request
        ik.group_name, ik.ik_link_name, ik.avoid_collisions = 'ur5e_arm', self.cfg['tcp_frame'], True
        ik.timeout.sec, ik.timeout.nanosec = 0, 50_000_000  # 小步逆解不占用整段运动，客户端另有响应期限
        ik.robot_state.joint_state.name, ik.robot_state.joint_state.position = list(JOINTS), self.joints.tolist()
        ik.pose_stamped.header.frame_id = self.cfg['frame']
        ik.pose_stamped.header.stamp = self.node.get_clock().now().to_msg()
        ik.pose_stamped.pose.position.x, ik.pose_stamped.pose.position.y, ik.pose_stamped.pose.position.z = map(float, next_pose[:3, 3])
        q = Rotation.from_matrix(next_pose[:3, :3]).as_quat()
        ik.pose_stamped.pose.orientation.x, ik.pose_stamped.pose.orientation.y, ik.pose_stamped.pose.orientation.z, ik.pose_stamped.pose.orientation.w = map(float, q)
        generation = self.generation
        self.ik_started = time.monotonic()
        self.last_replan = self.ik_started
        try:
            self.ik_future = self.ik_client.call_async(request)
            self.ik_future.add_done_callback(lambda future: self.ik_done(future, generation))
        except Exception as error:
            self.stop('FAILED', 'IK request error: ' + str(error))

    def ik_done(self, future, generation):
        if generation != self.generation or future is not self.ik_future:
            return
        self.ik_future = None
        now = time.monotonic()
        if (self.state != 'TRACKING' or not self.recent_hand(now) or not self.fresh_joints(now)
                or self.slowdown_since is not None or self.missing_frames or not self.valid_samples
                or not self.fresh_reference(now) or not self.fresh_scaling(now) or self.scaling == 0):
            return
        try:
            response = future.result()
            if response.error_code.val != 1:
                self.node.get_logger().warning('Course PBVS IK failed; waiting for next observation', throttle_duration_sec=2.)
                return
            joints = response.solution.joint_state
            q_target = np.array([joints.position[joints.name.index(name)] for name in JOINTS])
            if not np.isfinite(q_target).all() or np.max(np.abs(q_target-self.joints)) > self.cfg['ik_max_joint_step_rad']:
                raise ValueError('IK branch jump or invalid joint target')  # 不执行跨圈或突然换支的逆解
            # 异步求解期间预设轨迹可能已从低速起步进入加速段。
            if self.handover_ready(now):
                self.send_joint_target(q_target)
        except Exception as error:
            self.node.get_logger().warning('Course PBVS IK/trajectory skipped: ' + str(error), throttle_duration_sec=2.)  # 不可行目标不能每个重规划周期刷屏

    def predicted_reference(self):
        q0, v0, a0 = self.reference
        age = (self.node.get_clock().now().nanoseconds-self.reference_stamp)/1e9
        dt = age*self.scaling  # 与原 tracking 相同的虚拟时间参考预测
        predicted_q = q0 + v0*dt + .5*a0*dt*dt
        predicted_v = v0 + a0*dt
        return predicted_q, predicted_v, a0

    def send_joint_target(self, q_target):
        minimum = self.cfg['trajectory_min_duration_sec']
        scale = 1.
        if self.state == 'MOVING_TO_START':
            scale = self.cfg['start_pose_speed_scale']
            minimum /= scale
        elif self.state == 'TRACKING':
            # 五次平滑阶跃，两端的一阶、二阶导数均为零。延长起步段，保持原 IK 目标。
            u = min(1., (self.tracking_elapsed or 0.) / self.ramp_duration)
            minimum *= 2. - u**3 * (10. - 15.*u + 6.*u**2)
        curve = plan_quintic(*self.predicted_reference(), q_target,
            .8*self.cfg['joint_velocity_rad_s']*scale, .8*self.cfg['joint_acceleration_rad_s2']*scale**2,
            minimum)
        if self.state == 'TRACKING':
            self.handover_pending = self.handover_braking = False
        self.send_curve(curve)

    def send_curve(self, curve):
        q_target = curve.q_goal
        goal = FollowJointTrajectory.Goal()
        goal.trajectory.joint_names = list(JOINTS)
        point = JointTrajectoryPoint()
        point.positions, point.velocities, point.accelerations = q_target.tolist(), [0.]*6, [0.]*6
        point.time_from_start.sec, point.time_from_start.nanosec = divmod(round(curve.duration*1e9), 1_000_000_000)
        goal.trajectory.points.append(point)  # 同一控制器从当前参考状态做五次插值，不发送 t=0 的旧位置
        self.submit_goal(goal, q_target, curve.duration)

    def submit_goal(self, goal, q_target, duration):
        if getattr(self.node, "stopping", lambda: False)():
            self.stop("CANCELED", "Stop requested")
            return
        now, generation = time.monotonic(), self.generation
        self.goal_sequence += 1
        goal_id = self.goal_sequence
        for old in self.goals.values():
            if not old['superseded']:
                old['superseded'], old['superseded_at'] = True, now  # 直接接替预设移动或上一条 tracking 目标，不先取消
                old['retirement_duration'], old['progress'] = duration, 0.
        self.goals[goal_id] = dict(handle=None, cancel_requested=False, superseded=False, superseded_at=None,
                                  duration=duration, progress=0., sent=now, target=q_target.copy())
        self.ever_sent = True
        try:
            ingress = getattr(self.node, 'ingress', None)
            with ingress.lock if ingress else nullcontext():
                if ingress and ingress.blocked.is_set():
                    self.goals.pop(goal_id)
                    self.stop('CANCELED', 'Stop requested')
                    return
                self.send_future = self.motion.send_goal_async(goal)
            self.send_future.add_done_callback(lambda result: self.goal_response(result, generation, goal_id))
        except Exception as error:
            self.unconfirmed_io = True  # 发送失败仍可能已被服务端接受，不能冒充已停止
            self.stop('FAILED', 'Joint trajectory request error: ' + str(error))

    def goal_response(self, future, generation, goal_id):
        if future is not self.send_future:
            return
        self.send_future = None
        try:
            handle = future.result()
            if not handle.accepted:
                self.goals.pop(goal_id, None)
                if self.state in ('TRACKING', 'MOVING_TO_START', 'BRAKING', 'FINAL_APPROACH'):
                    self.stop('FAILED', 'Joint trajectory goal rejected')
                return
            self.goals[goal_id]['handle'] = handle
            if (self.state == 'TRACKING' and self.slowdown_since is None
                    and not self.handover_pending and self.tracking_elapsed is None):
                self.tracking_elapsed = 0.  # 第一条跟随目标受理后才开始按 UR 虚拟时间提速
            handle.get_result_async().add_done_callback(lambda result: self.motion_result(result, goal_id))
            if generation != self.generation or self.state in ('PAUSED', 'STOPPING', 'FAULT'):
                self.cancel_motion()  # 停止期间迟到的接受结果也必须取消并等待终态
        except Exception as error:
            self.unconfirmed_io = True  # 无法取得接受响应时，不能假设服务端没有开始执行
            self.stop('FAILED', 'Goal response error: ' + str(error))

    def motion_result(self, future, goal_id):
        record = self.goals.pop(goal_id, None)
        if record is None:
            return
        try:
            result = future.result()
            expected_cancel = record.get('cancel_attempt') is not None and result.status == GoalStatus.STATUS_CANCELED  # 一次取消响应异常不否定稍后收到的真实取消终态
            expected_replacement = (record['superseded'] and result.status == GoalStatus.STATUS_CANCELED
                                    and result.result.error_code in (-1, 0))  # JTC 显式接替为 -1；旧句柄析构取消会返回默认零结果
            if not expected_cancel and not expected_replacement and (result.status != GoalStatus.STATUS_SUCCEEDED or result.result.error_code != 0):
                self.stop('FAILED', 'Joint trajectory failed: ' + str(result.result.error_string))
            else:
                self.record_terminal(goal_id)  # 保留最新有限轨迹真正结束的证据，不用肉眼停住代替终态
        except Exception as error:
            self.unconfirmed_io = True  # 运动终态读取失败不能等同于成功停止
            self.stop('FAILED', 'Motion result error: ' + str(error))

    def begin_release(self, now):
        if getattr(self.node, "stopping", lambda: False)():
            self.stop("CANCELED", "Stop requested")
            return
        if not self.release_tool:
            self.stop('ARRIVED', '测试递送已到位，夹爪保持原状')
            return
        if not bool(self.node.get_parameter('release_after_delivery').value):
            self.stop('ARRIVED', 'Automatic release disabled')
            return
        if not self.release_client.service_is_ready():
            self.stop('FAILED', 'Gripper release service unavailable')
            return
        self.release_started = now
        self.set_state('RELEASING')
        try:
            ingress = getattr(self.node, 'ingress', None)
            with ingress.lock if ingress else nullcontext():
                if ingress and ingress.blocked.is_set():
                    self.stop('CANCELED', 'Stop requested')
                    return
                self.release_future = self.release_client.call_async(Trigger.Request())
            self.release_future.add_done_callback(self.release_done)
        except Exception as error:
            self.unconfirmed_io = True
            self.stop('FAILED', 'Gripper release request error: ' + str(error))

    def release_done(self, future):
        if future is not self.release_future:
            return
        self.release_future = None
        try:
            response = future.result()
            if response.success and self.stop_outcome is not None:
                self.node.held_tool = None  # Already submitted release completed during STOP.
            self.stop('SUCCEEDED' if response.success else 'FAILED', 'Gripper release: ' + response.message)
        except Exception as error:
            self.unconfirmed_io = True  # 释放执行结果未知时保留占用
            self.stop('FAILED', 'Gripper release error: ' + str(error))
