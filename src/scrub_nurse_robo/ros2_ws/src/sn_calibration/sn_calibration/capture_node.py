"""使用现有 ROS 相机和 UR 实际反馈，手动停稳后按请求采集。"""
from collections import deque
from datetime import datetime, timezone
import json
from importlib.metadata import version, PackageNotFoundError
import os
from pathlib import Path
import re
import time
import uuid

import cv2
import numpy as np
import rclpy
from cv_bridge import CvBridge
from rcl_interfaces.msg import ParameterDescriptor
from rclpy.node import Node
from rclpy.parameter import parameter_value_to_python
from rcl_interfaces.srv import GetParameters
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Image, CameraInfo
from control_msgs.msg import DynamicJointState
from std_msgs.msg import String
from std_srvs.srv import Trigger
from realsense2_camera_msgs.msg import Metadata, Extrinsics
from realsense2_camera_msgs.srv import DeviceInfo
from scipy.spatial.transform import Rotation
from tf2_ros import Buffer, TransformListener, TransformException

from .dataset import Dataset, GROUPS
from .geometry import decode_state, stationary_bracket, from_pose6


class CaptureNode(Node):
    def __init__(self, *, default_calibration_mode='eye_in_hand',
                 default_service_namespace='/sn_calibration', **kwargs):
        super().__init__('sn_calibration_capture', **kwargs)
        defaults = dict(
            calibration_mode=default_calibration_mode,
            service_namespace=default_service_namespace, board_mount_confirmed=False,
            output_root='calibration_data_eye_to_hand' if default_calibration_mode == 'eye_to_hand' else 'calibration_data',
            color_topic='/camera/camera1/color/image_raw',
            camera_info_topic='/camera/camera1/color/camera_info',
            metadata_topic='/camera/camera1/color/metadata', camera_node='/camera/camera1',
            expected_serial='254622071983', optical_frame='camera1_color_optical_frame',
            camera_link_frame='camera1_link', robot_state_topic='/dynamic_joint_states',
            tf_prefix='', base_frame='base', tcp_frame_label='ur_active_tcp', tcp_config_id='',
            tcp_offset_m_rotvec_rad=[0., 0., 0., 0., 0., 0.], tcp_definition_confirmed=False,
            board_id='board_01', board_rows=7, board_cols=10, square_size_m=0.,
            show_preview=False, settle_sec=.7, verify_after_sec=.15, max_state_gap_sec=.1,
            max_joint_velocity_rad_s=.01, max_tcp_translation_m=.0005,
            max_tcp_rotation_rad=.002, max_message_age_sec=.5, request_timeout_sec=20.)
        for key, value in defaults.items():
            self.declare_parameter(key, value, ParameterDescriptor(read_only=True))
        self.cfg = {key: self.get_parameter(key).value for key in defaults}
        if self.cfg['calibration_mode'] not in ('eye_in_hand', 'eye_to_hand'):
            raise ValueError('calibration_mode must be eye_in_hand or eye_to_hand')
        if default_calibration_mode == 'eye_to_hand' and self.cfg['calibration_mode'] != 'eye_to_hand':
            raise ValueError('The eye-to-hand entry point requires calibration_mode=eye_to_hand')
        if not re.fullmatch(r'/[A-Za-z_][A-Za-z0-9_]*(/[A-Za-z_][A-Za-z0-9_]*)*',
                            self.cfg['service_namespace']):
            raise ValueError('service_namespace must be an absolute ROS namespace without a trailing slash')
        if self.get_parameter('use_sim_time').value:
            raise ValueError('Calibration requires real hardware time, use_sim_time=false')
        for key in ('settle_sec', 'verify_after_sec', 'max_state_gap_sec', 'max_message_age_sec',
                    'max_joint_velocity_rad_s', 'max_tcp_translation_m', 'max_tcp_rotation_rad', 'request_timeout_sec'):
            if not np.isfinite(self.cfg[key]) or self.cfg[key] <= 0:
                raise ValueError(key + ' must be positive and finite')
        if self.cfg['board_rows'] < 3 or self.cfg['board_cols'] < 3:
            raise ValueError('Board rows/cols count SQUARES and must be >=3')
        if self.cfg['base_frame'] != self.cfg['tf_prefix'] + 'base':
            raise ValueError('Actual UR TCP feedback is in native base, not world/base_link')
        from_pose6(self.cfg['tcp_offset_m_rotvec_rad'])
        self.session_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ_') + uuid.uuid4().hex[:8]
        self.dataset = Dataset(Path(self.cfg['output_root']).expanduser() / self.session_id)
        self.bridge = CvBridge()
        self.image = self.info = self.frozen_info = self.device = self.pending = self.candidate = None
        self.states = deque(maxlen=12000)
        self.metadata = {}
        self.optional_metadata = {}
        self.device_future = self.parameters_future = None
        self.camera_parameters = {}
        self.configuration_fault = None
        self.counts = dict.fromkeys(GROUPS, 0)
        self.last_status = ''
        self.last_bad_image_ns = 0
        self.last_sample_id = None
        self.status_pub = self.create_publisher(String, self.endpoint('status'), 10)
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        self.create_subscription(Image, self.cfg['color_topic'], self.image_callback, qos_profile_sensor_data)
        self.create_subscription(CameraInfo, self.cfg['camera_info_topic'], self.info_callback, qos_profile_sensor_data)
        self.create_subscription(DynamicJointState, self.cfg['robot_state_topic'], self.state_callback, qos_profile_sensor_data)
        self.create_subscription(Metadata, self.cfg['metadata_topic'], self.metadata_callback, qos_profile_sensor_data)
        camera = self.cfg['camera_node']
        self.create_subscription(CameraInfo, camera + '/depth/camera_info', self.depth_info_callback, qos_profile_sensor_data)
        self.create_subscription(Extrinsics, camera + '/extrinsics/depth_to_color', self.extrinsics_callback, qos_profile_sensor_data)
        self.device_client = self.create_client(DeviceInfo, camera + '/device_info')
        self.parameter_client = self.create_client(GetParameters, camera + '/get_parameters')
        for group in GROUPS:
            self.create_service(Trigger, self.endpoint('capture_' + group),
                                lambda request, response, g=group: self.request_capture(g, response))
        self.create_service(Trigger, self.endpoint('cancel_capture'), self.cancel_capture)
        self.create_timer(.05, self.tick)
        self.create_timer(2., self.query_device)
        self.preview = bool(self.cfg['show_preview'] and os.environ.get('DISPLAY'))
        if self.cfg['show_preview'] and not self.preview:
            self.get_logger().warning('No DISPLAY: preview disabled; use capture services')
        if self.preview:
            self.create_timer(.1, self.preview_tick)
        self.get_logger().info('Dataset: ' + str(self.dataset.root))
        self.report('IDLE', 'Set the measured board size and confirm the active UR TCP before collecting')

    def endpoint(self, name):
        return self.cfg['service_namespace'] + '/' + name

    def require_board_mount(self, group):
        if (group in ('handeye', 'validation') and self.cfg['calibration_mode'] == 'eye_to_hand'
                and not self.cfg['board_mount_confirmed']):
            raise ValueError('Eye-to-hand requires a stationary camera and a board rigidly attached '
                             'to the active TCP; confirm board_mount_confirmed in config')

    @staticmethod
    def ns(stamp):
        return stamp.sec * 1_000_000_000 + stamp.nanosec

    def fresh(self, stamp):
        age = (self.get_clock().now().nanoseconds - stamp) / 1e9
        return 0 <= age <= self.cfg['max_message_age_sec']

    def image_callback(self, msg):
        stamp = self.ns(msg.header.stamp)
        if self.image is None or stamp > self.ns(self.image.header.stamp):
            self.image = msg  # 只保留最新帧，避免推理/预览造成积压

    @staticmethod
    def info_dict(msg):
        return dict(width=msg.width, height=msg.height, frame_id=msg.header.frame_id,
                    distortion_model=msg.distortion_model, D=list(msg.d), K=list(msg.k),
                    R=list(msg.r), P=list(msg.p), binning_x=msg.binning_x, binning_y=msg.binning_y,
                    roi=dict(x_offset=msg.roi.x_offset, y_offset=msg.roi.y_offset,
                             width=msg.roi.width, height=msg.roi.height, do_rectify=msg.roi.do_rectify))

    def info_callback(self, msg):
        self.info = self.info_dict(msg)

    def depth_info_callback(self, msg):
        self.optional_metadata['depth_camera_info'] = self.info_dict(msg)

    def extrinsics_callback(self, msg):
        self.optional_metadata['factory_depth_to_color'] = dict(
            rotation_column_major=list(msg.rotation), translation_m=list(msg.translation))

    def metadata_callback(self, msg):
        try:
            self.metadata[self.ns(msg.header.stamp)] = json.loads(msg.json_data)
            while len(self.metadata) > 150:
                del self.metadata[next(iter(self.metadata))]
        except (ValueError, TypeError):
            pass

    def state_callback(self, msg):
        try:
            state = decode_state(msg, self.cfg['tf_prefix'], time.monotonic_ns())
            if self.fresh(state.stamp_ns) and (not self.states or state.stamp_ns > self.states[-1].stamp_ns):
                self.states.append(state)
        except ValueError as error:
            self.get_logger().warning(str(error), throttle_duration_sec=5.)

    def query_device(self):
        if self.device is None and self.device_future is None and self.device_client.service_is_ready():
            self.device_future = self.device_client.call_async(DeviceInfo.Request())
            self.device_future.add_done_callback(self.device_done)
        if self.parameters_future is None and self.parameter_client.service_is_ready():
            names = ['serial_no', 'rgb_camera.color_profile', 'depth_module.depth_profile',
                     'enable_depth', 'align_depth.enable', 'rgb_camera.enable_auto_exposure',
                     'rgb_camera.exposure', 'rgb_camera.gain']
            request = GetParameters.Request()
            request.names = names
            self.parameters_future = self.parameter_client.call_async(request)
            self.parameters_future.add_done_callback(lambda f: self.parameters_done(f, names))

    def device_done(self, future):
        try:
            result = future.result()
            self.device = {key: getattr(result, key) for key in result.get_fields_and_field_types()}
        except Exception as error:
            self.get_logger().warning('DeviceInfo unavailable: ' + str(error))
        self.device_future = None

    def parameters_done(self, future, names):
        try:
            new = {key: parameter_value_to_python(value)
                   for key, value in zip(names, future.result().values)}
            if hasattr(self, 'session'):
                for key in ('serial_no', 'rgb_camera.color_profile', 'depth_module.depth_profile',
                            'enable_depth', 'align_depth.enable'):
                    if new.get(key) != self.session['camera_parameters'].get(key):
                        self.configuration_fault = 'Camera configuration changed: ' + key
            self.camera_parameters = new
        except Exception as error:
            self.get_logger().warning('Camera parameter snapshot unavailable: ' + str(error))
        self.parameters_future = None

    def request_capture(self, group, response):
        if self.pending:
            response.success, response.message = False, 'Capture already pending; wait or cancel_capture'
            return response
        if not np.isfinite(self.cfg['square_size_m']) or self.cfg['square_size_m'] <= 0:
            response.success, response.message = False, 'Set square_size_m to the measured square edge in meters'
            return response
        if group in ('handeye', 'validation') and (not self.cfg['tcp_definition_confirmed'] or not self.cfg['tcp_config_id']):
            response.success, response.message = False, 'Confirm the active UR TCP definition and tcp_config_id in config first'
            return response
        try:
            self.require_board_mount(group)
        except ValueError as error:
            response.success, response.message = False, str(error)
            return response
        self.pending = dict(group=group, requested_ros_ns=self.get_clock().now().nanoseconds,
                            requested_monotonic=time.monotonic())
        self.candidate = None
        self.report('WAITING', 'Waiting for a new full-board frame and stationary feedback')
        response.success, response.message = True, 'Queued ' + group + '; ' + self.endpoint('status') + ' reports SAVED or FAILED'
        return response

    def cancel_capture(self, request, response):
        self.pending = self.candidate = None
        self.report('CANCELED', 'Pending capture canceled; saved samples unchanged')
        response.success, response.message = True, 'Canceled'
        return response

    def report(self, state, reason, sample_id=''):
        payload = dict(state=state, reason=reason, dataset=str(self.dataset.root),
                       calibration_mode=self.cfg['calibration_mode'],
                       group=self.pending['group'] if self.pending else '',
                       sample_id=sample_id, counts=self.counts)
        text = json.dumps(payload, ensure_ascii=False)
        self.status_pub.publish(String(data=text))
        if text != self.last_status:
            self.get_logger().info(state + ': ' + reason)
            self.last_status = text

    def camera_mount(self):
        try:
            msg = self.tf_buffer.lookup_transform(self.cfg['camera_link_frame'], self.cfg['optical_frame'], rclpy.time.Time())
            t, q = msg.transform.translation, msg.transform.rotation
            matrix = np.eye(4)
            matrix[:3, :3] = Rotation.from_quat([q.x, q.y, q.z, q.w]).as_matrix()
            matrix[:3, 3] = [t.x, t.y, t.z]
            return matrix.tolist()
        except TransformException:
            return None

    def tick(self):
        if not self.pending:
            return
        if time.monotonic() - self.pending['requested_monotonic'] > self.cfg['request_timeout_sec']:
            self.report('FAILED', 'Capture timeout: ' + getattr(self, 'waiting_reason', 'missing input'))
            self.pending = self.candidate = None
            return
        try:
            self.try_capture()
        except ValueError as error:
            self.waiting_reason = str(error)
            # 等待原因只定期发布，防止 50 ms 周期刷屏。
            if time.monotonic() - getattr(self, 'last_wait_report', 0) > 2.:
                self.report('WAITING', self.waiting_reason)
                self.last_wait_report = time.monotonic()
        except Exception as error:
            self.report('FAILED', str(error))
            self.pending = self.candidate = None

    def try_capture(self):
        if self.configuration_fault:
            raise RuntimeError(self.configuration_fault + '; start a new calibration session')
        if self.info is None or self.device is None or not self.camera_parameters:
            raise ValueError('Waiting for CameraInfo, DeviceInfo and camera parameters')
        if self.cfg['expected_serial'] and self.device['serial_number'] != self.cfg['expected_serial']:
            raise ValueError('Camera serial does not match expected_serial')
        if self.frozen_info is not None and self.info != self.frozen_info:
            raise RuntimeError('Camera model/profile changed; start a new calibration session')
        if self.candidate is None:
            msg = self.image
            if msg is None or self.ns(msg.header.stamp) <= max(self.pending['requested_ros_ns'], self.last_bad_image_ns):
                raise ValueError('Waiting for a frame captured after this request')
            stamp = self.ns(msg.header.stamp)
            if (not self.fresh(stamp) or msg.header.frame_id != self.cfg['optical_frame']
                    or [msg.width, msg.height] != [self.info['width'], self.info['height']]
                    or self.info['frame_id'] != self.cfg['optical_frame']):
                raise ValueError('Image is stale or disagrees with CameraInfo/optical frame')
            if self.info['binning_x'] > 1 or self.info['binning_y'] > 1 or self.info['roi']['width'] or self.info['roi']['height']:
                raise ValueError('Use full, unbinned raw color images for this workflow')
            self.candidate = msg
        msg = self.candidate
        stamp = self.ns(msg.header.stamp)
        if not self.fresh(stamp):
            self.candidate = None
            raise ValueError('Candidate expired while waiting for robot feedback')
        robot = None
        if self.pending['group'] in ('handeye', 'validation') or self.pending.get('automation'):
            if not self.states or not self.fresh(self.states[-1].stamp_ns):
                raise ValueError('Waiting for fresh actual TCP/joint interfaces from UR driver')
            try:
                before, after, window = stationary_bracket(
                    list(self.states), stamp, self.cfg['settle_sec'], self.cfg['verify_after_sec'],
                    self.cfg['max_state_gap_sec'], self.cfg['max_joint_velocity_rad_s'],
                    self.cfg['max_tcp_translation_m'], self.cfg['max_tcp_rotation_rad'])
            except ValueError:
                # 等待曝光后反馈；若已有完整窗口仍运动，则跳过本帧等待停稳后的新图。
                if self.states[-1].stamp_ns >= stamp + round(self.cfg['verify_after_sec'] * 1e9):
                    self.last_bad_image_ns = stamp
                    self.candidate = None
                raise
            robot = dict(T_bg=before.matrix.tolist(),
                         actual_tcp_pose_m_rotvec_rad=before.as_dict()['actual_tcp_pose_m_rotvec_rad'],
                         before=before.as_dict(), after=after.as_dict(),
                         stationary_window=[s.as_dict() for s in window],
                         source=self.cfg['robot_state_topic'] + ': tcp_pose (UR actual_TCP_pose)',
                         clock='ROS driver host timestamp; native controller timestamp is not exposed')
        image = self.bridge.imgmsg_to_cv2(msg, desired_encoding='bgr8')
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        pattern = (self.cfg['board_cols'] - 1, self.cfg['board_rows'] - 1)
        detected, _ = cv2.findChessboardCorners(gray, pattern, flags=cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE)
        if not detected:
            self.last_bad_image_ns, self.candidate = stamp, None
            raise ValueError('Complete checkerboard not detected; waiting for another raw frame')
        try:
            sdk_version = version('pyrealsense2')
        except PackageNotFoundError:
            sdk_version = None
        session = dict(schema_version=1, session_id=self.session_id,
                       calibration_mode=self.cfg['calibration_mode'],
                       software=dict(ros_distro=os.environ.get('ROS_DISTRO'), opencv=cv2.__version__,
                                     python_realsense_binding=sdk_version,
                                     note='Python binding version is not necessarily the ROS driver SDK version'),
                       units='m', transform_convention='column_vectors: T_ab maps b to a',
                       frames=dict(base=self.cfg['base_frame'], tcp=self.cfg['tcp_frame_label'],
                                   optical=self.cfg['optical_frame'], camera_link=self.cfg['camera_link_frame']),
                       board=dict(id=self.cfg['board_id'], rows=self.cfg['board_rows'],
                                  cols=self.cfg['board_cols'], square_size_m=self.cfg['square_size_m'],
                                  attachment='active_tcp' if self.cfg['calibration_mode'] == 'eye_to_hand' else 'fixed_in_base',
                                  mount_confirmed=self.cfg['board_mount_confirmed']),
                       tcp_definition=dict(config_id=self.cfg['tcp_config_id'],
                                           confirmed=self.cfg['tcp_definition_confirmed'],
                                           tool0_to_tcp_m_rotvec_rad=self.cfg['tcp_offset_m_rotvec_rad'],
                                           source='operator transcription of active PolyScope TCP; not automatically read by ROS driver'),
                       device=self.device, factory_color_camera_info=self.info,
                       camera_parameters=self.camera_parameters, capture_parameters=self.cfg,
                       T_camera_link_color_optical=self.camera_mount())
        # 内部 TF 只在会话首次落盘时冻结，后续不依赖旧的手眼挂载 TF。
        if not hasattr(self, 'session'):
            self.session = session
        self.dataset.freeze(self.session)
        self.frozen_info = dict(self.info)
        record = dict(session_id=self.session_id,
                      image=dict(ros_stamp_ns=stamp, frame_id=msg.header.frame_id,
                                 encoding=msg.encoding, width=msg.width, height=msg.height,
                                 native_metadata=self.metadata.get(stamp),
                                 clock='RealSense ROS mapped timestamp; raw fields only if metadata topic provides them'),
                      robot=robot, camera_parameters_at_capture=self.camera_parameters.copy(),
                      optional_depth_metadata=self.optional_metadata.copy(),
                      board_detected_complete=True, orientation_reviewed=False,
                      automation=self.pending.get('automation'),
                      captured_utc=datetime.now(timezone.utc).isoformat())
        path = self.dataset.save(self.pending['group'], image, record)
        self.counts[self.pending['group']] += 1
        self.last_sample_id = path.name
        self.report('SAVED', str(path), path.name)
        self.pending = self.candidate = None

    def preview_tick(self):
        if not self.preview or self.image is None:
            return
        image = self.bridge.imgmsg_to_cv2(self.image, desired_encoding='bgr8')
        scale = min(1., 960 / image.shape[1])
        image = cv2.resize(image, None, fx=scale, fy=scale)
        cv2.putText(image, 'i:intrinsics c:intrinsics_check h:handeye v:validation q:hide',
                    (10, 25), cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 255, 0), 1)
        title = 'SN Eye-to-Hand Calibration' if self.cfg['calibration_mode'] == 'eye_to_hand' else 'SN Eye-in-Hand Calibration'
        cv2.imshow(title, image)
        key = cv2.waitKey(1) & 0xff
        if key in (ord('i'), ord('c'), ord('h'), ord('v')):
            self.request_capture(dict(i='intrinsics', c='intrinsics_check', h='handeye', v='validation')[chr(key)], Trigger.Response())
        elif key == ord('q'):
            self.preview = False
            cv2.destroyAllWindows()


def main(args=None, **node_defaults):
    rclpy.init(args=args)
    node = None
    try:
        node = CaptureNode(**node_defaults)
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        cv2.destroyAllWindows()
        rclpy.try_shutdown()
