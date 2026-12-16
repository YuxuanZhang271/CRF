import os
import json
from collections import Counter
from std_msgs.msg import String
from pathlib import Path
import rclpy
from rcl_interfaces.msg import FloatingPointRange, ParameterDescriptor
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy  # 图像只保留最新帧，外参使用锁存
from realsense2_camera_msgs.msg import Extrinsics  # 原始深度到彩色的厂内标定
from sn_hand_detect.rgbd import DepthSampler  # 与手部检测共用稀疏深度几何
from sensor_msgs.msg import Image, CameraInfo
from geometry_msgs.msg import PoseStamped
from cv_bridge import CvBridge
import message_filters
import cv2
import numpy as np
import sys
LOCAL_ULTRALYTICS_PATH = str(Path(__file__).resolve().parent.parent)

if LOCAL_ULTRALYTICS_PATH not in sys.path:
    sys.path.insert(0, LOCAL_ULTRALYTICS_PATH)

import ultralytics
from ultralytics import YOLO
import pyrealsense2 as rs
from scipy.spatial.transform import Rotation as R
from sn_control_interfaces.action import DetectGraspTarget

KPT_HANDLE = 0
KPT_MIDDLE = 1
KPT_BOTTOM = 2

KEYPOINT_NAMES = (
    'handle',
    'middle',
    'bottom',
)

KEYPOINT_THRESHOLD_OVERRIDES = (
    'clip', 'curved_grasper', 'straight_grasper', 'laparoscopic_scissors', 'needle_holder',
)

class GraspingNode(Node):
    def __init__(self, model_path):
        super().__init__('grasp_pose_detect')
        thresholds = {
            'yolo_confidence_threshold': 0.05,
            'keypoint_confidence_threshold': 0.5,
            **{f'{tool}_keypoint_confidence_threshold': 0.01 for tool in KEYPOINT_THRESHOLD_OVERRIDES},
        }
        for name, default in thresholds.items():
            self.declare_parameter(
                name, default,
                ParameterDescriptor(floating_point_range=[
                    FloatingPointRange(from_value=0.0, to_value=1.0, step=0.0)
                ]),
            )

        self.get_logger().info('Initializing Grasping Node...'
                               f'getting ultralytics from {ultralytics.__file__}')

        self.get_logger().info(f'Loading YOLO model from: {model_path}...')
        self.model = YOLO(model_path)
        self.bridge = CvBridge()

        self.declare_parameter('use_aligned_depth', True)  # 与相机启动的深度模式一致
        self.declare_parameter('show_preview', False)  # 默认关闭空闲时的绘图和窗口刷新
        self.use_aligned_depth = self.get_parameter('use_aligned_depth').value  # 启动时固定输入模式
        self.color_info = self.depth_info = self.depth_extrinsics = self.depth_sampler = None  # 几何标定及当前图像对
        self.depth_scale = .001  # 深度消息编码决定真实单位
        self.info_signature = None  # 标定变化时刷新内参
        sensor_qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)  # 不积压高分辨率图像
        depth_topic = '/camera/camera1/aligned_depth_to_color/image_raw' if self.use_aligned_depth else '/camera/camera1/depth/image_rect_raw'  # 根据模式选择深度
        self.color_sub = message_filters.Subscriber(self, Image, '/camera/camera1/color/image_raw', qos_profile=sensor_qos)  # 与手部检测共用相机
        self.depth_sub = message_filters.Subscriber(self, Image, depth_topic, qos_profile=sensor_qos)  # 接收对应深度图
        self.info_sub = self.create_subscription(CameraInfo, '/camera/camera1/color/camera_info', self.info_callback, sensor_qos)  # 彩色标定随分辨率更新
        if not self.use_aligned_depth:  # 无整图对齐时必须具备完整标定
            self.depth_info_sub = self.create_subscription(CameraInfo, '/camera/camera1/depth/camera_info', lambda msg: setattr(self, 'depth_info', msg), sensor_qos)  # 缓存深度内参
            latched = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)  # 静态外参支持晚加入
            self.extrinsics_sub = self.create_subscription(Extrinsics, '/camera/camera1/extrinsics/depth_to_color', lambda msg: setattr(self, 'depth_extrinsics', msg), latched)  # 缓存外参
        self.ts = message_filters.ApproximateTimeSynchronizer([self.color_sub, self.depth_sub], 5, .1, allow_headerless=False)  # 小队列按采集时间配对
        self.ts.registerCallback(self.image_callback)  # 回调只转换和缓存，不运行 YOLO

        self.pose_pub = self.create_publisher(PoseStamped, '/target_grasp_pose', 10)

        self.inventory_id = self.image_header = self.last_scan = None
        self.inventory = self.create_publisher(String, '/instrument/detections', 10)
        self.create_subscription(String, '/arm_task/grasp_started', self.start_inventory,
                                 QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_timer(.5, self.scan_inventory)
        self.latest_color_img = None
        self.latest_depth_img = None
        self.intrinsics = None

        #new supported classes based on the new dataset
        self.support_class={
            "clip",
            "curved_grasper",
            "forceps",
            "gauze",
            "laparoscopic_scissors",
            "mayo_scissors",
            "needle_holder",
            "straight_grasper",
        }

        # Visualization variables
        self.annotated_frame = None
        self.display_timer = 0  # To hold the visualization on screen for a moment

        self.detection_action_server = ActionServer(
            self,
            DetectGraspTarget,
            '/detect_grasp_target',
            execute_callback=self.execute_detection_callback,
            goal_callback=self.detection_goal_callback,
            cancel_callback=self.detection_cancel_callback,
        )

        self.get_logger().info(
            'Grasping Node Initialized. Send a goal to '
            '/detect_grasp_target to start detection.'
        )

    def detection_goal_callback(self, goal_request):
        target = goal_request.target.strip().lower()
        if target not in self.support_class:
            self.get_logger().warning(
                f'Rejecting unsupported target class: {target}'
            )
            return GoalResponse.REJECT

        self.get_logger().info(
            f'Accepted grasp detection goal for {target}'
        )
        return GoalResponse.ACCEPT

    def detection_cancel_callback(self, goal_handle):
        self.get_logger().info('Received grasp detection cancel request')
        return CancelResponse.ACCEPT

    async def execute_detection_callback(self, goal_handle):
        result = DetectGraspTarget.Result()
        target = goal_handle.request.target.strip().lower()

        feedback = DetectGraspTarget.Feedback()
        feedback.stage = 'running inference'
        goal_handle.publish_feedback(feedback)

        if goal_handle.is_cancel_requested:
            result.success = False
            result.message = 'Detection canceled before inference'
            goal_handle.canceled()
            return result

        try:
            pose, message = self.detect_grasp_pose(target)
        except Exception as error:
            self.get_logger().error(
                f'Grasp detection failed with an exception: {error}'
            )
            result.success = False
            result.message = str(error)
            goal_handle.abort()
            return result

        result.message = message

        if goal_handle.is_cancel_requested:
            result.message = 'Detection canceled'
            goal_handle.canceled()
        elif pose is not None:
            result.success = True
            result.target_pose = pose
            if not goal_handle.request.return_pose:
                self.pose_pub.publish(pose)
            self.display_timer = 50
            goal_handle.succeed()
        else:
            goal_handle.abort()

        return result


    def info_callback(self, msg):
        if msg.header.frame_id != 'camera1_color_optical_frame':  # 禁止错误相机内参进入几何计算
            self.intrinsics = self.color_info = None  # 禁用旧标定
            self.info_signature = None  # 正确标定恢复后必须重新构造内参
            self.latest_color_img = self.latest_depth_img = self.depth_sampler = None  # 同时清空旧目标图像
            return
        signature = (msg.width, msg.height, tuple(msg.k), tuple(msg.d), msg.distortion_model)  # 实际尺寸和内参共同决定配置
        self.color_info = msg  # 保存本帧标定供两种深度模式使用
        if signature == self.info_signature:
            return  # 相同标定无需重复构造
        self.info_signature = signature  # 记录当前标定
        self.latest_color_img = self.latest_depth_img = self.depth_sampler = None  # 不能混用旧配置图像
        self.intrinsics = rs.intrinsics()
        self.intrinsics.width = msg.width
        self.intrinsics.height = msg.height
        self.intrinsics.ppx = msg.k[2]
        self.intrinsics.ppy = msg.k[5]
        self.intrinsics.fx = msg.k[0]
        self.intrinsics.fy = msg.k[4]
        if msg.distortion_model == 'plumb_bob':
            self.intrinsics.model = rs.distortion.brown_conrady
        else:
            self.intrinsics.model = rs.distortion.none
        self.intrinsics.coeffs = (list(msg.d) + [0.] * 5)[:5]  # RealSense 接口固定接收五个畸变系数
        self.get_logger().info('Camera Intrinsics Received.')

    def image_callback(self, color_msg, depth_msg):  # 同步回调每张图只转换一次
        try:
            expected = 'camera1_color_optical_frame' if self.use_aligned_depth else 'camera1_depth_optical_frame'  # 深度帧必须匹配输入模式
            if color_msg.header.frame_id != 'camera1_color_optical_frame' or depth_msg.header.frame_id != expected:
                raise ValueError('Wrong RGB-D optical frame')  # 不允许像素来自不同相机
            if depth_msg.encoding not in ('16UC1', '32FC1') or self.color_info is None:
                raise ValueError('Missing calibration or unsupported depth encoding')  # 等待完整标定
            if not self.use_aligned_depth and (self.depth_info is None or self.depth_info.header.frame_id != expected):
                raise ValueError('Missing raw depth calibration')  # 原始深度模式不能沿用彩色内参
            color_img = self.bridge.imgmsg_to_cv2(color_msg, 'bgr8')  # 原始彩色只转换一次
            depth_img = self.bridge.imgmsg_to_cv2(depth_msg, 'passthrough')  # 原始深度只转换一次
            if color_img.shape[:2] != (self.color_info.height, self.color_info.width):
                raise ValueError('Color size does not match calibration')  # 分辨率切换期间等待匹配图像
            scale = .001 if depth_msg.encoding == '16UC1' else 1.  # 同时支持毫米和米制深度
            sampler = DepthSampler(depth_img, scale, self.color_info, None if self.use_aligned_depth else self.depth_info, self.depth_extrinsics)  # 原始深度只在查询关键点时计算投影
            self.image_header = color_msg.header
            self.latest_color_img, self.latest_depth_img = color_img, depth_img  # 保存同一个采集对
            self.depth_sampler, self.depth_scale = sampler, scale  # 几何上下文与图像一起更新
        except (ValueError, RuntimeError, cv2.error) as error:
            self.latest_color_img = self.latest_depth_img = self.depth_sampler = None  # 无效帧不能遗留可执行旧目标
            self.get_logger().warning(f'Invalid instrument RGB-D: {error}', throttle_duration_sec=2.)  # 限频提示
            return
        if self.get_parameter('show_preview').value:  # 关闭时不复制和绘制整幅图
            display_img = color_img.copy()  # 避免修改定位用图像
            if self.display_timer > 0 and self.annotated_frame is not None:
                display_img = self.annotated_frame  # 保留原器具结果预览
                self.display_timer -= 1
            cv2.imshow('Camera Stream', display_img)  # 手动开启的器具预览
            cv2.waitKey(1)  # 默认关闭，避免空闲显示负载

    def keypoint_threshold(self, detection):
        tool = detection['class_name']
        name = 'keypoint_confidence_threshold'
        if tool in KEYPOINT_THRESHOLD_OVERRIDES:
            name = f'{tool}_{name}'
        return self.get_parameter(name).value

    def validate_keypoints(
        self,
        detection,
        required_indices=(0, 1, 2),
    ):
        """Validate only the keypoints required by one strategy."""
        keypoints = np.asarray(
            detection['keypoints'],
            dtype=np.float64,
        )

        if keypoints.shape != (3, 3):
            self.get_logger().error(
                f'Unexpected keypoint shape: '
                f'{keypoints.shape}'
            )
            return False

        if not np.all(np.isfinite(keypoints)):
            self.get_logger().error(
                'Keypoints contain NaN or Inf'
            )
            return False

        confidence_threshold = self.keypoint_threshold(detection)

        image_height, image_width = (
            self.latest_color_img.shape[:2]
        )

        for index in required_indices:
            x, y, confidence = keypoints[index]
            name = KEYPOINT_NAMES[index]

            if confidence < confidence_threshold:
                self.get_logger().warning(
                    f'{name} confidence too low: '
                    f'{confidence:.3f} < '
                    f'{confidence_threshold:.3f}'
                )
                return False

            if not (
                0 <= x < image_width
                and 0 <= y < image_height
            ):
                self.get_logger().warning(
                    f'{name} is outside image: '
                    f'({x:.1f}, {y:.1f})'
                )
                return False
        return True
    
    def start_inventory(self, msg):
        self.inventory_id = msg.data
        self.last_scan = None

    def detect_instruments(self):
        threshold = self.get_parameter('yolo_confidence_threshold').value
        return self.model(self.latest_color_img, conf=threshold, verbose=False)

    def scan_inventory(self):
        if self.inventory_id is None or not self.inventory.get_subscription_count():
            return
        header = self.image_header
        try:
            if (self.latest_color_img is None or header is None or
                    self.get_clock().now().nanoseconds - rclpy.time.Time.from_msg(header.stamp).nanoseconds > 1000000000):
                self.publish_inventory([], 'NO_FRAME')
            elif self.last_scan != header.stamp:
                self.publish_inventory(self.detect_instruments())
        except Exception as error:
            self.get_logger().warning(f'Inventory unavailable: {error}', throttle_duration_sec=5.)
            self.publish_inventory([], 'ERROR')

    def publish_inventory(self, results, status='OK'):
        header = self.image_header
        self.last_scan = header.stamp if header else None
        objects = []
        if results and results[0].obb is not None:
            result = results[0]
            boxes = result.obb
            keypoints = result.keypoints.data.cpu().tolist() if result.keypoints is not None else []
            for i, (cls, confidence, polygon) in enumerate(zip(
                    boxes.cls.cpu().tolist(), boxes.conf.cpu().tolist(), boxes.xyxyxyxy.cpu().tolist())):
                name = str(result.names[int(cls)]).strip().lower()
                if name in self.support_class:
                    objects.append(dict(target=name, confidence=confidence, obbPx=polygon,
                                        keypoints=keypoints[i] if i < len(keypoints) else None))
        counts = Counter(item['target'] for item in objects) if status == 'OK' else None
        sample = dict(requestId=self.inventory_id, status=status, counts=counts, objects=objects,
                      frameId=header.frame_id if header else None,
                      stamp=dict(sec=header.stamp.sec, nanosec=header.stamp.nanosec) if header else None)
        self.inventory.publish(String(data=json.dumps(sample, allow_nan=False)))

    def detect_grasp_pose(self, target_class):
        self.get_logger().info(f'Processing target: {target_class}')

        if self.latest_color_img is None or self.latest_depth_img is None:
            message = 'No synchronized color/depth image is available'
            self.get_logger().warn(message)
            return None, message

        if self.intrinsics is None:
            message = 'Camera intrinsics are not available'
            self.get_logger().warn(message)
            return None, message

        # Inference
        results = self.detect_instruments()
        if self.inventory_id is not None:
            try:
                self.publish_inventory(results)
            except Exception as error:
                self.get_logger().warning(f'Inventory unavailable: {error}')
        if not results or results[0].obb is None or len(results[0].obb) == 0:
            message = 'No objects detected'
            self.get_logger().warn(message)
            return None, message

        target_detection = self.find_best_target_detection(
            results,
            target_class,
        )

        if target_detection is None:
            message = f'No {target_class} detected in the current image'
            self.get_logger().warn(message)
            return None, message

        grasp_result = self.calculate_grasp_for_target(
            target_class,
            target_detection,
        )
        if grasp_result is None:
            message = f'No grasp strategy available for {target_class}'
            self.get_logger().warn(message)
            return None, message

        u_grasp,v_grasp=grasp_result['pixel']
        x,y,z=grasp_result['position_3d']
        x_axis=grasp_result['x_axis']
        y_axis=grasp_result['y_axis']
        z_axis=grasp_result['z_axis']

        self.get_logger().info(
            f"Using strategy: "
            f"{grasp_result['strategy']}"
        )

        pose = self.make_grasp_pose(x, y, z, x_axis, y_axis, z_axis, u_grasp, v_grasp)

        # Create Visualization for Display
        self.draw_visualization(
            self.latest_color_img,
            target_detection,
            grasp_result,
        )
        return pose, f'Detected grasp pose for {target_class}'

    def draw_visualization(self, img, detection, grasp_result):
        """Draw the selected OBB, keypoints, strategy axis and 3D grasp."""
        vis_img = img.copy()
        image_height, image_width = vis_img.shape[:2]

        def to_image_point(pixel):
            """Round and clamp a floating-point pixel to the image."""
            return (
                int(np.clip(round(float(pixel[0])), 0, image_width - 1)),
                int(np.clip(round(float(pixel[1])), 0, image_height - 1)),
            )

        box_points = np.asarray(
            detection['poly'],
            dtype=np.float64,
        )
        keypoints = np.asarray(
            detection['keypoints'],
            dtype=np.float64,
        )
        threshold = self.keypoint_threshold(detection)

        # Draw a lightly filled OBB so the selected instance is unambiguous.
        if box_points.shape == (4, 2) and np.all(np.isfinite(box_points)):
            box_points_int = np.rint(box_points).astype(np.int32)
            overlay = vis_img.copy()
            cv2.fillPoly(overlay, [box_points_int], color=(0, 180, 0))
            cv2.addWeighted(overlay, 0.12, vis_img, 0.88, 0.0, vis_img)
            cv2.polylines(
                vis_img,
                [box_points_int.reshape((-1, 1, 2))],
                isClosed=True,
                color=(0, 255, 0),
                thickness=2,
                lineType=cv2.LINE_AA,
            )

        # Draw the annotated keypoint chain: handle -> middle -> bottom.
        keypoint_colors = (
            (255, 120, 0),   # handle: blue
            (0, 255, 255),   # middle: yellow
            (255, 0, 255),   # bottom: magenta
        )
        keypoint_pixels = []
        if keypoints.shape == (3, 3):
            for index, (x_kpt, y_kpt, confidence) in enumerate(keypoints):
                u_kpt, v_kpt = to_image_point((x_kpt, y_kpt))
                keypoint_pixels.append((u_kpt, v_kpt))

                valid = confidence >= threshold
                color = keypoint_colors[index] if valid else (128, 128, 128)
                cv2.circle(
                    vis_img,
                    (u_kpt, v_kpt),
                    radius=6,
                    color=color,
                    thickness=-1 if valid else 2,
                    lineType=cv2.LINE_AA,
                )
                cv2.putText(
                    vis_img,
                    f'{KEYPOINT_NAMES[index]} {confidence:.2f}',
                    (
                        int(np.clip(u_kpt + 8, 0, max(0, image_width - 150))),
                        int(np.clip(v_kpt - 8, 16, image_height - 1)),
                    ),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.45,
                    color,
                    1,
                    cv2.LINE_AA,
                )

            cv2.line(
                vis_img,
                keypoint_pixels[KPT_HANDLE],
                keypoint_pixels[KPT_MIDDLE],
                color=(255, 255, 255),
                thickness=1,
                lineType=cv2.LINE_AA,
            )
            cv2.line(
                vis_img,
                keypoint_pixels[KPT_MIDDLE],
                keypoint_pixels[KPT_BOTTOM],
                color=(255, 255, 255),
                thickness=1,
                lineType=cv2.LINE_AA,
            )

        # Show the exact image-space direction selected by the class strategy.
        axis_start = grasp_result.get('axis_start_pixel')
        axis_end = grasp_result.get('axis_end_pixel')
        if axis_start is not None and axis_end is not None:
            start = to_image_point(axis_start)
            end = to_image_point(axis_end)
            cv2.arrowedLine(
                vis_img,
                start,
                end,
                color=(0, 165, 255),
                thickness=3,
                line_type=cv2.LINE_AA,
                tipLength=0.12,
            )

        # Needle holder supplies its physical long axis separately because its
        # magnetic grasp axis is rotated 90 degrees. Other strategies omit it.
        tool_axis_start = grasp_result.get('tool_axis_start_pixel')
        tool_axis_end = grasp_result.get('tool_axis_end_pixel')
        if tool_axis_start is not None and tool_axis_end is not None:
            cv2.arrowedLine(
                vis_img,
                to_image_point(tool_axis_start),
                to_image_point(tool_axis_end),
                color=(255, 255, 255),
                thickness=2,
                line_type=cv2.LINE_AA,
                tipLength=0.12,
            )

        # Curved grasper supplies the perpendicular projection of handle onto
        # the middle-bottom line. Draw the construction used by that strategy.
        projection = grasp_result.get('handle_projection_pixel')
        handle_pixel = grasp_result.get('handle_pixel')
        if projection is not None and handle_pixel is not None:
            projection_point = to_image_point(projection)
            cv2.line(
                vis_img,
                to_image_point(handle_pixel),
                projection_point,
                color=(180, 180, 180),
                thickness=1,
                lineType=cv2.LINE_AA,
            )
            cv2.circle(
                vis_img,
                projection_point,
                radius=5,
                color=(0, 165, 255),
                thickness=2,
                lineType=cv2.LINE_AA,
            )

        # Mark the pixel whose depth was used. For the needle holder this is
        # middle; for the curved grasper this is handle.
        depth_source = grasp_result.get('depth_source_pixel')
        if depth_source is not None:
            depth_point = to_image_point(depth_source)
            cv2.circle(
                vis_img,
                depth_point,
                radius=11,
                color=(255, 255, 0),
                thickness=2,
                lineType=cv2.LINE_AA,
            )
            cv2.putText(
                vis_img,
                'depth',
                (
                    int(np.clip(depth_point[0] + 10, 0, max(0, image_width - 60))),
                    int(np.clip(depth_point[1] + 18, 16, image_height - 1)),
                ),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                (255, 255, 0),
                1,
                cv2.LINE_AA,
            )

        u, v = grasp_result['pixel']
        u = int(np.clip(u, 0, image_width - 1))
        v = int(np.clip(v, 0, image_height - 1))
        x, y, z = grasp_result['position_3d']

        # A ring and cross distinguish the chosen grasp from model keypoints.
        cv2.circle(vis_img, (u, v), 10, (0, 0, 255), 2, cv2.LINE_AA)
        cv2.drawMarker(
            vis_img,
            (u, v),
            color=(0, 0, 255),
            markerType=cv2.MARKER_CROSS,
            markerSize=18,
            thickness=2,
            line_type=cv2.LINE_AA,
        )

        # Put status in a fixed panel rather than over the detected instrument.
        info_lines = [
            f"Tool: {detection['class_name']}  conf={detection['confidence']:.2f}",
            f"Strategy: {grasp_result['strategy']}",
            f"Grasp pixel: ({u}, {v})",
            f"Camera XYZ: ({x:.3f}, {y:.3f}, {z:.3f}) m",
        ]
        depth_used = grasp_result.get('depth_used')
        if depth_used is not None:
            info_lines.append(f'Depth used: {float(depth_used):.3f} m')

        panel_width = min(image_width - 20, 430)
        panel_height = 24 + 24 * len(info_lines)
        overlay = vis_img.copy()
        cv2.rectangle(overlay, (10, 55), (10 + panel_width, 55 + panel_height), (0, 0, 0), -1)
        cv2.addWeighted(overlay, 0.65, vis_img, 0.35, 0.0, vis_img)
        for line_index, text in enumerate(info_lines):
            cv2.putText(
                vis_img,
                text,
                (20, 80 + 24 * line_index),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
            )

        # Update the class variable to be shown in the main loop
        self.annotated_frame = vis_img

    def find_best_target_detection(self, results, target_class):
        """Return the highest-confidence OBB matching the LLM target."""
        result = results[0]

        if result.obb is None or result.keypoints is None:
            self.get_logger().error(
                '模型结果没有同时包含 OBB 和关键点'
            )
            return None

        if len(result.obb) != len(result.keypoints):
            self.get_logger().error(f'OBB and keypoints have different lengths obb: {len(result.obb)}, keypoints: {len(result.keypoints)}')
            return None
        
        polygons = (result.obb.xyxyxyxy.cpu().numpy())
        centers = (result.obb.xywhr.cpu().numpy())
        class_ids = (result.obb.cls.cpu().numpy())
        confidences = (result.obb.conf.cpu().numpy())
        keypoints=(result.keypoints.data.cpu().numpy())

        if keypoints.ndim != 3:
            self.get_logger().error(
                f'Unexpected keypoint dimensions: '
                f'{keypoints.shape}'
            )
            return None

        if keypoints.shape[1:] != (3, 3):
            self.get_logger().error(
                'Expected keypoint shape (N, 3, 3), '
                f'got {keypoints.shape}'
            )
            return None


        candidates = []

        for index, class_id in enumerate(class_ids):
            class_name = str(result.names[int(class_id)]).strip().lower()
            if class_name != target_class:
                continue

            candidates.append({
                'poly': polygons[index],
                'center': centers[index],
                'class_id': int(class_id),
                'class_name': class_name,
                'confidence': float(confidences[index]),
                'keypoints': keypoints[index],
            })

        if not candidates:
            return None

        #select the candidate with the highest confidence
        return max(
            candidates,
            key=lambda candidate: candidate['confidence'],
        )

    def get_obb_long_axis_pixels(self, detection):
        points=np.asarray(detection['poly'],dtype=np.float64)
        if points.shape!=(4,2):
            self.get_logger().error(
                f'Unexpected OBB shape for gauze: {points.shape}'
            )
            return None

        edges=np.roll(points,-1,axis=0)-points
        lengths=np.linalg.norm(edges,axis=1)
        longest_index=int(np.argmax(lengths))
        next_index=(longest_index+1)%4
        opposite_start=(longest_index+3)%4
        opposite_end=(longest_index+2)%4

        axis_start=(points[longest_index]+points[opposite_start])/2.0
        axis_end=(points[next_index]+points[opposite_end])/2.0
        center=np.mean(points,axis=0)

        return center, axis_start, axis_end

    def calculate_grasp_for_target(
        self,
        target_class,
        detection,
    ):
        """Dispatch detection to its tool-specific grasp strategy."""
        handlers = {
            'clip': self.calculate_clip_grasp,
            'gauze': self.calculate_gauze_grasp,
            'needle_holder': self.calculate_needle_holder_grasp,
            'curved_grasper': self.calculate_curved_grasper_grasp,
            'forceps': self.calculate_forceps_grasp,
            'laparoscopic_scissors': self.calculate_laparoscopic_scissors_grasp,
            'mayo_scissors': self.calculate_mayo_scissors_grasp,
            'straight_grasper': self.calculate_straight_grasper_grasp,
        }

        handler = handlers.get(target_class)

        if handler is None:
            self.get_logger().error(
                f'No strategy for {target_class}'
            )
            return None

        return handler(detection)

    def calculate_center_grasp(self, detection):
        """Initial common policy: grasp at the OBB center along its long axis."""
        center_x, center_y = detection['center'][:2]
        points = np.asarray(detection['poly'], dtype=np.float64)
        edges = np.roll(points, -1, axis=0) - points
        edge_lengths = np.linalg.norm(edges, axis=1)
        longest_edge = edges[int(np.argmax(edge_lengths))]

        norm = np.linalg.norm(longest_edge)
        if norm <= 1e-6:
            self.get_logger().error('Degenerate OBB: cannot determine orientation.')
            return None

        x_axis = np.array([
            longest_edge[0] / norm,
            longest_edge[1] / norm,
            0.0,
        ])
        y_axis = np.array([-x_axis[1], x_axis[0], 0.0])
        z_axis = np.cross(x_axis, y_axis)

        return (
            int(round(center_x)),
            int(round(center_y)),
            x_axis,
            y_axis,
            z_axis,
        )

    # These separate entry points intentionally share the center policy for
    # now. Each can later be replaced without changing detection or dispatch.
    def calculate_forceps_grasp(self,detection,):
        """Calculate the grasp pose for forceps.

        Strategy:
        1. Grasp at the middle keypoint.
        2. Use middle depth to calculate camera X/Y.
        3. Use handle -> bottom as the tool longitudinal axis.
        4. Keep the grasp Z axis vertical.
        5. The final world Z is overridden later by
        forceps_fixed_world_z in sn_control.
        """
        if not self.validate_keypoints(
            detection,
            required_indices=(
                KPT_HANDLE,
                KPT_MIDDLE,
                KPT_BOTTOM,
            ),
        ):
            self.get_logger().warning(
                'Forceps keypoints are invalid'
            )
            return None

        keypoints = np.asarray(
            detection['keypoints'],
            dtype=np.float64,
        )

        handle_pixel = keypoints[
            KPT_HANDLE, :2
        ]

        middle_pixel = keypoints[
            KPT_MIDDLE, :2
        ]

        bottom_pixel = keypoints[
            KPT_BOTTOM, :2
        ]

        # The grasp point is exactly the middle keypoint.
        grasp_pixel = middle_pixel.copy()

        # Read the middle depth. Although world Z will later
        # be replaced, camera depth is still required to
        # calculate the correct camera X/Y coordinates.
        depth_radius = 3

        middle_depth = self.get_depth_at(
            middle_pixel[0],
            middle_pixel[1],
            radius=depth_radius,
        )

        if middle_depth <= 0.0:
            self.get_logger().warning(
                'Forceps middle keypoint '
                'has no valid depth'
            )
            return None

        # Deproject the grasp pixel using middle depth.
        grasp_3d = self.deproject_pixel_with_depth(
            grasp_pixel,
            middle_depth,
        )

        # Use the same depth for both tool-axis endpoints.
        # This keeps the estimated tool axis in the camera XY
        # plane and avoids depth noise tilting the orientation.
        handle_3d = self.deproject_pixel_with_depth(
            handle_pixel,
            middle_depth,
        )

        bottom_3d = self.deproject_pixel_with_depth(
            bottom_pixel,
            middle_depth,
        )

        if (
            grasp_3d is None
            or handle_3d is None
            or bottom_3d is None
        ):
            self.get_logger().warning(
                'Failed to deproject forceps points'
            )
            return None

        # Tool longitudinal direction: handle -> bottom.
        x_axis = (
            bottom_3d
            - handle_3d
        )

        # Force it into the camera XY plane.
        x_axis[2] = 0.0

        x_axis_norm = np.linalg.norm(
            x_axis
        )

        if x_axis_norm <= 1e-6:
            self.get_logger().error(
                'Forceps handle and bottom '
                'points overlap'
            )
            return None

        x_axis = (
            x_axis
            / x_axis_norm
        )

        # Fixed vertical Z axis.
        #
        # This assumes camera optical Z is aligned with
        # the vertical/table normal.
        z_axis = np.array(
            [0.0, 0.0, 1.0],
            dtype=np.float64,
        )

        # Construct a right-handed Y axis:
        # x cross y = z.
        y_axis = np.cross(
            z_axis,
            x_axis,
        )

        y_axis_norm = np.linalg.norm(
            y_axis
        )

        if y_axis_norm <= 1e-6:
            self.get_logger().error(
                'Failed to construct forceps Y axis'
            )
            return None

        y_axis = (
            y_axis
            / y_axis_norm
        )

        # Recalculate X to reduce numerical error.
        x_axis = np.cross(
            y_axis,
            z_axis,
        )

        x_axis_norm = np.linalg.norm(
            x_axis
        )

        if x_axis_norm <= 1e-6:
            return None

        x_axis = (
            x_axis
            / x_axis_norm
        )

        image_height, image_width = (
            self.latest_color_img.shape[:2]
        )

        u_grasp = int(np.clip(
            round(grasp_pixel[0]),
            0,
            image_width - 1,
        ))

        v_grasp = int(np.clip(
            round(grasp_pixel[1]),
            0,
            image_height - 1,
        ))

        self.get_logger().info(
            'Forceps grasp: '
            f'pixel=({u_grasp}, {v_grasp}), '
            f'middle_depth={middle_depth:.4f} m, '
            'world Z will be fixed by sn_control'
        )

        return {
            'pixel': (
                u_grasp,
                v_grasp,
            ),

            # Camera-frame position. Its world Z will be
            # replaced later by the controller parameter.
            'position_3d': grasp_3d,

            # Orange visualization arrow: tool/grasp X axis.
            'axis_start_pixel': (
                handle_pixel
            ),
            'axis_end_pixel': (
                bottom_pixel
            ),

            # Physical tool axis for optional visualization.
            'tool_axis_start_pixel': (
                handle_pixel
            ),
            'tool_axis_end_pixel': (
                bottom_pixel
            ),

            'axis_start_3d': handle_3d,
            'axis_end_3d': bottom_3d,

            'tool_axis': x_axis,

            'x_axis': x_axis,
            'y_axis': y_axis,
            'z_axis': z_axis,

            'strategy': (
                'forceps_middle_'
                'fixed_world_z'
            ),

            # Visualization/debug information.
            'depth_source_pixel': (
                middle_pixel
            ),
            'depth_used': middle_depth,
            'handle_pixel': handle_pixel,
            'middle_pixel': middle_pixel,
            'bottom_pixel': bottom_pixel,
        }

    def calculate_clip_grasp(self, detection):
        if not self.validate_keypoints(
            detection,
            required_indices=(
                KPT_HANDLE,
                KPT_MIDDLE,
                KPT_BOTTOM,
            ),
        ):
            self.get_logger().warning(
                'Clip keypoints are invalid or missing'
            )
            return None
        keypoints = np.asarray(
            detection['keypoints'],
            dtype=np.float64,
        )

        handle = keypoints[KPT_HANDLE][:2]
        middle = keypoints[KPT_MIDDLE][:2]
        bottom = keypoints[KPT_BOTTOM][:2]

        # Read depth only at the grasp point. The handle and bottom points are
        # used to determine the 2D direction and share the middle-point depth.
        middle_depth = self.get_depth_at(
            middle[0],
            middle[1],
            radius=2,
        )

        if middle_depth <= 0.0:
            self.get_logger().warning(
                'clip_middle: middle depth is invalid'
            )
            return None

        grasp_3d = self.deproject_pixel_with_depth(
            middle,
            middle_depth,
        )
        bottom_3d = self.deproject_pixel_with_depth(
            bottom,
            middle_depth,
        )
        handle_3d = self.deproject_pixel_with_depth(
            handle,
            middle_depth,
        )

        if (
            grasp_3d is None
            or bottom_3d is None
            or handle_3d is None
        ):
            self.get_logger().warning(
                'clip_middle: deprojection failed'
            )
            return None

        # Preserve the original build_3d_grasp direction: handle - bottom.
        x_axis = handle_3d - bottom_3d
        x_norm = np.linalg.norm(x_axis)

        if x_norm <= 1e-6:
            self.get_logger().error(
                'clip_middle: degenerate X axis'
            )
            return None

        x_axis /= x_norm

        camera_z = np.array(
            [0.0, 0.0, 1.0],
            dtype=np.float64,
        )
        z_axis = (
            camera_z
            - np.dot(camera_z, x_axis) * x_axis
        )
        z_norm = np.linalg.norm(z_axis)

        if z_norm <= 1e-6:
            self.get_logger().error(
                'clip_middle: degenerate Z axis'
            )
            return None

        z_axis /= z_norm

        y_axis = np.cross(z_axis, x_axis)
        y_norm = np.linalg.norm(y_axis)

        if y_norm <= 1e-6:
            self.get_logger().error(
                'clip_middle: degenerate Y axis'
            )
            return None

        y_axis /= y_norm

        # Recalculate Z to keep the output basis orthonormal.
        z_axis = np.cross(x_axis, y_axis)
        z_axis /= np.linalg.norm(z_axis)

        u = int(round(middle[0]))
        v = int(round(middle[1]))

        return {
            'pixel': (u, v),
            'position_3d': grasp_3d,
            'axis_start_pixel': bottom,
            'axis_end_pixel': handle,
            'axis_start_3d': bottom_3d,
            'axis_end_3d': handle_3d,
            'x_axis': x_axis,
            'y_axis': y_axis,
            'z_axis': z_axis,
            'strategy': 'clip_middle_shared_depth',
            'depth_source_pixel': middle,
            'depth_used': middle_depth,
        }

    def calculate_gauze_grasp(self, detection):
        axis_result=self.get_obb_long_axis_pixels(detection)
        if axis_result is None:
            self.get_logger().error(
                'Failed to get gauze long axis'
            )
            return None

        center, axis_start, axis_end=axis_result


        center_depth=self.get_depth_at(center[0],center[1],radius=6)
        if center_depth <= 0.0:
            self.get_logger().warning(
                'gauze_obb_center: center depth is invalid'
            )
            return None


        gauze_lift_offset=0.008
        grasp_depth=center_depth-gauze_lift_offset


        grasp_3d=self.deproject_pixel_with_depth(center,center_depth)
        axis_start_3d=self.deproject_pixel_with_depth(axis_start,center_depth)
        axis_end_3d=self.deproject_pixel_with_depth(axis_end,center_depth)
        if (
            grasp_3d is None
            or axis_start_3d is None
            or axis_end_3d is None
        ):
            self.get_logger().warning(
                'gauze_obb_center: deprojection failed'
            )
            return None
        x_axis = axis_start_3d - axis_end_3d

        x_norm = np.linalg.norm(x_axis)

        if x_norm <= 1e-6:
            self.get_logger().error(
                'gauze_obb_center: degenerate X axis'
            )
            return None

        x_axis = x_axis / x_norm

        # 4. 构造正交的右手坐标系
        camera_z = np.array(
            [0.0, 0.0, 1.0],
            dtype=np.float64,
        )

        z_axis = (
            camera_z
            - np.dot(camera_z, x_axis) * x_axis
        )

        z_norm = np.linalg.norm(z_axis)

        if z_norm <= 1e-6:
            self.get_logger().error(
                'gauze_obb_center: degenerate Z axis'
            )
            return None

        z_axis = z_axis / z_norm

        y_axis = np.cross(z_axis, x_axis)
        y_norm = np.linalg.norm(y_axis)

        if y_norm <= 1e-6:
            self.get_logger().error(
                'gauze_obb_center: degenerate Y axis'
            )
            return None

        y_axis = y_axis / y_norm

        # 再计算一次 Z，减少数值误差
        z_axis = np.cross(x_axis, y_axis)
        z_axis = z_axis / np.linalg.norm(z_axis)

        x_axis = -x_axis
        y_axis = -y_axis

        u = int(round(center[0]))
        v = int(round(center[1]))

        self.get_logger().info(
            'Gauze grasp: '
            f'pixel=({u}, {v}), '
            f'center_depth={center_depth:.4f} m'
        )

        return {
            'pixel': (u, v),
            'position_3d': grasp_3d,

            # 用于图像上的方向箭头
            'axis_start_pixel': np.asarray(
                axis_start,
                dtype=np.float64,
            ),
            'axis_end_pixel': np.asarray(
                axis_end,
                dtype=np.float64,
            ),

            # 使用相同中心深度得到的辅助三维点
            'axis_start_3d': axis_start_3d,
            'axis_end_3d': axis_end_3d,

            'x_axis': x_axis,
            'y_axis': y_axis,
            'z_axis': z_axis,
            'strategy': 'gauze_obb_center_shared_depth',

            # 用于调试和可视化
            'depth_source_pixel': np.asarray(
                center,
                dtype=np.float64,
            ),
            'depth_used': center_depth,
        }

    def calculate_curved_grasper_grasp(self, detection):
        if not self.validate_keypoints(
            detection,
            required_indices=(
                KPT_HANDLE,
                KPT_MIDDLE,
                KPT_BOTTOM,
            ),
        ):
            self.get_logger().warning(
                'Curved grasper keypoints are invalid'
            )
            return None

        keypoints = np.asarray(detection['keypoints'],dtype=np.float64,)
        handle_pixel = keypoints[KPT_HANDLE][:2]
        middle_pixel = keypoints[KPT_MIDDLE][:2]
        bottom_pixel = keypoints[KPT_BOTTOM][:2]

        # 1. Define the line from middle to bottom.
        middle_to_bottom = bottom_pixel - middle_pixel
        line_length_squared=float(np.dot(middle_to_bottom,middle_to_bottom))
        if line_length_squared <= 1e-6:
            self.get_logger().error(
                'Curved grasper middle and bottom '
                'keypoints overlap'
            )
            return None

        #Orthogonally project handle onto the infinite line through middle and bottom.
        projection_parameter=float(np.dot(handle_pixel-middle_pixel,middle_to_bottom)/line_length_squared)
        handle_projection_pixel=middle_pixel+projection_parameter*middle_to_bottom

        #grasp point
        projection_to_middle_ratio=0.5
        grasp_pixel=self.interpolate_pixel(handle_projection_pixel,middle_pixel,projection_to_middle_ratio)
        
        handle_depth=self.get_depth_at(handle_pixel[0],handle_pixel[1],radius=2)
        if handle_depth <= 0.0:
            self.get_logger().warning(
                'Curved grasper handle point '
                'has no valid depth'
            )
            return None

        grasp_3d=self.deproject_pixel_with_depth(grasp_pixel,handle_depth)
        middle_3d=self.deproject_pixel_with_depth(middle_pixel,handle_depth)
        bottom_3d=self.deproject_pixel_with_depth(bottom_pixel,handle_depth)
        if (grasp_3d is None or middle_3d is None or bottom_3d is None):
            self.get_logger().warning(
                'Failed to deproject curved '
                'grasper points'
            )
            return None

        # Construct the tool X axis from the tip/bottom towards the middle.
        # The gripper-servo tools use this direction as the target-frame
        # longitudinal axis.
        x_axis=middle_3d-bottom_3d
        x_norm=np.linalg.norm(x_axis)
        if x_norm <= 1e-6:
            self.get_logger().error(
                'Curved grasper middle and bottom '
                '3D points overlap'
            )
            return None
        x_axis/=x_norm

        #Construct an orthonormal basis for the tool frame
        camera_z_reference=np.array([0.0,0.0,1.0],dtype=np.float64)
        z_axis=camera_z_reference-np.dot(camera_z_reference,x_axis)*x_axis
        z_norm=np.linalg.norm(z_axis)
        if z_norm <= 1e-6:
            self.get_logger().error(
                'Curved grasper X axis is parallel '
                'to camera Z axis'
            )
            return None
        z_axis/=z_norm
        y_axis=np.cross(z_axis,x_axis)
        y_norm=np.linalg.norm(y_axis)
        if y_norm <= 1e-6:  
            self.get_logger().error(
                'Curved grasper Y axis is degenerate'
            )
            return None
        y_axis/=y_norm

        z_axis=np.cross(x_axis,y_axis)
        z_axis/=np.linalg.norm(z_axis)

        # Convert grasp pixel to safe integer coordinates.
        image_height, image_width = self.latest_color_img.shape[:2]
        u_grasp=int(np.clip(round(grasp_pixel[0]),0,image_width-1))
        v_grasp=int(np.clip(round(grasp_pixel[1]),0,image_height-1))
        self.get_logger().info(
            'Curved grasper grasp calculation: '
            f'projection_parameter='
            f'{projection_parameter:.3f}, '
            f'projection='
            f'({handle_projection_pixel[0]:.1f}, '
            f'{handle_projection_pixel[1]:.1f}), '
            f'grasp=({u_grasp}, {v_grasp}), '
            f'handle_depth={handle_depth:.4f} m'
        ) 
                    
        return {
            'pixel': (
                u_grasp,
                v_grasp,
            ),

            # XYZ is computed at grasp_pixel using handle depth.
            'position_3d': grasp_3d,

            # The orange visualization arrow follows the target-frame X axis:
            # bottom -> middle.
            'axis_start_pixel': bottom_pixel,
            'axis_end_pixel': middle_pixel,

            'axis_start_3d': bottom_3d,
            'axis_end_3d': middle_3d,

            'x_axis': x_axis,
            'y_axis': y_axis,
            'z_axis': z_axis,

            'strategy': (
                'curved_grasper_'
                'projected_handle_50_50'
            ),

            # Additional information for visualization/debugging.
            'handle_pixel': handle_pixel,
            'handle_projection_pixel': (
                handle_projection_pixel
            ),
            'middle_pixel': middle_pixel,
            'bottom_pixel': bottom_pixel,
            'depth_source_pixel': handle_pixel,
            'depth_used': handle_depth,
            'projection_parameter': (
                projection_parameter
            ),
            'projection_to_middle_ratio': (
                projection_to_middle_ratio
            ),
        }
    def calculate_laparoscopic_scissors_grasp(self, detection):
        return self.calculate_curved_grasper_grasp(detection)

    def calculate_straight_grasper_grasp(self, detection):
        return self.calculate_curved_grasper_grasp(detection)
    
    def calculate_needle_holder_grasp(self, detection):
        if not self.validate_keypoints(detection, required_indices=(KPT_HANDLE, KPT_MIDDLE)):
            self.get_logger().warning(
                'Needle holder keypoints are invalid or missing'
            )
            return None
        keypoints=np.asarray(detection['keypoints'],dtype=np.float64)
        handle_pixel=keypoints[KPT_HANDLE][:2]
        middle_pixel=keypoints[KPT_MIDDLE][:2]

        grasp_pixel=self.interpolate_pixel(handle_pixel,middle_pixel,0.4)
        depth_radius=3
        middle_depth=self.get_depth_at(middle_pixel[0],middle_pixel[1],radius=depth_radius)
        if middle_depth <= 0.0:
            self.get_logger().warning(
                'Needle holder middle point has no valid depth'
            )
            return None
        
        grasp_3d=self.deproject_pixel_with_depth(grasp_pixel,middle_depth)
        handle_3d=self.deproject_pixel_with_depth(handle_pixel,middle_depth)
        middle_3d=self.deproject_pixel_with_depth(middle_pixel,middle_depth)

        if (grasp_3d is None or handle_3d is None or middle_3d is None):
            self.get_logger().warning(
                'Failed to deproject needle holder points'
            )
            return None

        tool_axis=middle_3d-handle_3d
        tool_axis[2]=0.0
        tool_axis_norm=np.linalg.norm(tool_axis)
        if tool_axis_norm <= 1e-6:
            self.get_logger().error(
                'Needle holder handle and middle 3D points overlap'
            )
            return None 
        tool_axis/=tool_axis_norm
        z_axis=np.array([0.0,0.0,1.0],dtype=np.float64)
        x_axis=np.cross(tool_axis,z_axis)
        x_axis/=np.linalg.norm(x_axis)
        y_axis=np.cross(z_axis,x_axis)
        y_axis/=np.linalg.norm(y_axis)  
        if np.linalg.norm(y_axis) <= 1e-6:
            self.get_logger().error(
                'Needle holder Y axis is degenerate'
            )
            return None

        x_axis=np.cross(y_axis,z_axis)
        x_axis/=np.linalg.norm(x_axis)

        image_height,image_width=self.latest_color_img.shape[:2]
        u_grasp=int(np.clip(round(grasp_pixel[0]),0,image_width-1))
        v_grasp=int(np.clip(round(grasp_pixel[1]),0,image_height-1))

        tool_direction_2d=middle_pixel-handle_pixel
        tool_direction_norm=np.linalg.norm(tool_direction_2d)
        if tool_direction_norm <= 1e-6:
            self.get_logger().error(
                'Needle holder handle and middle pixels overlap'
            )
            return None
        tool_direction_2d/=tool_direction_norm
        rotated_direction_2d=np.array([tool_direction_2d[1],-tool_direction_2d[0]],dtype=np.float64)

        arrow_length_pixels=60.0
        axis_start_pixel = (
        grasp_pixel
        - 0.5
        * arrow_length_pixels
        * rotated_direction_2d
    )

        axis_end_pixel = (
            grasp_pixel
            + 0.5
            * arrow_length_pixels
            * rotated_direction_2d
        )

        self.get_logger().info(
            'Needle holder grasp: '
            f'pixel=({u_grasp}, {v_grasp}), '
            f'middle_depth={middle_depth:.4f} m, '
            'rotation=90 deg'
        )

        return {
            'pixel': (
                u_grasp,
                v_grasp,
            ),

            # The midpoint pixel is deprojected using
            # the middle keypoint depth.
            'position_3d': grasp_3d,

            # draw_visualization() uses these to draw
            # the rotated magnetic grasp direction.
            'axis_start_pixel': (
                axis_start_pixel
            ),
            'axis_end_pixel': (
                axis_end_pixel
            ),

            # Store the physical tool axis separately.
            'tool_axis_start_pixel': (
                handle_pixel
            ),
            'tool_axis_end_pixel': (
                middle_pixel
            ),

            'axis_start_3d': handle_3d,
            'axis_end_3d': middle_3d,

            'tool_axis': tool_axis,

            # Magnetic grasp coordinate axes.
            'x_axis': x_axis,
            'y_axis': y_axis,
            'z_axis': z_axis,

            'strategy': (
                'needle_holder_midpoint_'
                'middle_depth_rotated_90'
            ),

            # Extra debugging/visualization fields.
            'depth_source_pixel': (
                middle_pixel
            ),
            'depth_used': middle_depth,
            'handle_pixel': handle_pixel,
            'middle_pixel': middle_pixel,
        }

    def calculate_mayo_scissors_grasp(self, detection):
        if not self.validate_keypoints(
            detection,
            required_indices=(
                KPT_HANDLE,
                KPT_MIDDLE,
            ),
        ):
            self.get_logger().warning(
                'Mayo scissors handle/middle '
                'keypoints are invalid'
            )
            return None

        keypoints = np.asarray(
            detection['keypoints'],
            dtype=np.float64,
        )

        handle_pixel = keypoints[
            KPT_HANDLE, :2
        ]

        middle_pixel = keypoints[
            KPT_MIDDLE, :2
        ]

        # Grasp exactly at the middle keypoint.
        grasp_pixel = middle_pixel.copy()

        # Read depth from the middle point.
        depth_radius = 3

        middle_depth = self.get_depth_at(
            middle_pixel[0],
            middle_pixel[1],
            radius=depth_radius,
        )

        if middle_depth <= 0.0:
            self.get_logger().warning(
                'Mayo scissors middle point '
                'has no valid depth'
            )
            return None

        # Use middle depth for all points.
        grasp_3d = self.deproject_pixel_with_depth(
            grasp_pixel,
            middle_depth,
        )

        handle_3d = self.deproject_pixel_with_depth(
            handle_pixel,
            middle_depth,
        )

        middle_3d = self.deproject_pixel_with_depth(
            middle_pixel,
            middle_depth,
        )

        if (
            grasp_3d is None
            or handle_3d is None
            or middle_3d is None
        ):
            self.get_logger().warning(
                'Failed to deproject Mayo '
                'scissors points'
            )
            return None

        # Tool longitudinal axis: handle -> middle.
        tool_axis = (
            middle_3d
            - handle_3d
        )

        # Force the tool direction into the camera XY plane.
        tool_axis[2] = 0.0

        tool_axis_norm = np.linalg.norm(
            tool_axis
        )

        if tool_axis_norm <= 1e-6:
            self.get_logger().error(
                'Mayo scissors handle and middle '
                'points overlap'
            )
            return None

        tool_axis = (
            tool_axis
            / tool_axis_norm
        )

        # Fixed vertical Z axis.
        z_axis = np.array(
            [0.0, 0.0, 1.0],
            dtype=np.float64,
        )

        # Rotate grasp X direction by 90 degrees.
        x_axis = np.cross(
            tool_axis,
            z_axis,
        )

        x_axis_norm = np.linalg.norm(
            x_axis
        )

        if x_axis_norm <= 1e-6:
            self.get_logger().error(
                'Failed to construct Mayo '
                'scissors grasp X axis'
            )
            return None

        x_axis = (
            x_axis
            / x_axis_norm
        )

        # Complete the right-handed coordinate system.
        y_axis = np.cross(
            z_axis,
            x_axis,
        )

        y_axis_norm = np.linalg.norm(
            y_axis
        )

        if y_axis_norm <= 1e-6:
            self.get_logger().error(
                'Failed to construct Mayo '
                'scissors grasp Y axis'
            )
            return None

        y_axis = (
            y_axis
            / y_axis_norm
        )

        # Recalculate X to reduce numerical error.
        x_axis = np.cross(
            y_axis,
            z_axis,
        )

        x_axis_norm = np.linalg.norm(
            x_axis
        )

        if x_axis_norm <= 1e-6:
            return None

        x_axis = (
            x_axis
            / x_axis_norm
        )

        image_height, image_width = (
            self.latest_color_img.shape[:2]
        )

        u_grasp = int(np.clip(
            round(grasp_pixel[0]),
            0,
            image_width - 1,
        ))

        v_grasp = int(np.clip(
            round(grasp_pixel[1]),
            0,
            image_height - 1,
        ))

        # Create a 2D visualization arrow for the
        # 90-degree rotated magnetic grasp direction.
        tool_direction_2d = (
            middle_pixel
            - handle_pixel
        )

        tool_direction_2d_norm = np.linalg.norm(
            tool_direction_2d
        )

        if tool_direction_2d_norm <= 1e-6:
            self.get_logger().error(
                'Mayo scissors handle and middle '
                'pixels overlap'
            )
            return None

        tool_direction_2d = (
            tool_direction_2d
            / tool_direction_2d_norm
        )

        # Clockwise 90-degree rotation.
        rotated_direction_2d = np.array(
            [
                tool_direction_2d[1],
                -tool_direction_2d[0],
            ],
            dtype=np.float64,
        )

        # Visualization only.
        arrow_length_pixels = 60.0

        axis_start_pixel = (
            grasp_pixel
            - 0.5
            * arrow_length_pixels
            * rotated_direction_2d
        )

        axis_end_pixel = (
            grasp_pixel
            + 0.5
            * arrow_length_pixels
            * rotated_direction_2d
        )

        self.get_logger().info(
            'Mayo scissors grasp: '
            f'pixel=({u_grasp}, {v_grasp}), '
            f'middle_depth={middle_depth:.4f} m, '
            'rotation=90 degrees'
        )

        return {
            'pixel': (
                u_grasp,
                v_grasp,
            ),
            'position_3d': grasp_3d,

            # Rotated magnetic grasp direction.
            'axis_start_pixel': (
                axis_start_pixel
            ),
            'axis_end_pixel': (
                axis_end_pixel
            ),

            # Original physical tool direction.
            'tool_axis_start_pixel': (
                handle_pixel
            ),
            'tool_axis_end_pixel': (
                middle_pixel
            ),

            'axis_start_3d': handle_3d,
            'axis_end_3d': middle_3d,
            'tool_axis': tool_axis,

            'x_axis': x_axis,
            'y_axis': y_axis,
            'z_axis': z_axis,

            'strategy': (
                'mayo_scissors_middle_'
                'middle_depth_rotated_90'
            ),

            # Visualization/debugging.
            'depth_source_pixel': (
                middle_pixel
            ),
            'depth_used': middle_depth,
            'handle_pixel': handle_pixel,
            'middle_pixel': middle_pixel,
        }
        
    #get depth value at pixel (u,v) and convert to meters
    def get_depth_at(self, u, v,radius=2):
        if not self.use_aligned_depth:  # 原始深度必须先做标定对应，不能按相同像素索引
            point = self.depth_sampler.point((u, v), radius) if self.depth_sampler is not None else None  # 返回彩色坐标中的测量
            return float(point[2]) if point is not None else 0.  # 原抓取策略仍使用彩色相机 Z 深度
        try:
            if self.latest_depth_img is None:
                self.get_logger().warning(
                    'Depth image is unavailable'
                )
                return 0.0

            if not np.isfinite(u) or not np.isfinite(v):
                self.get_logger().warning(
                    f'Non-finite depth pixel: ({u}, {v})'
                )
                return 0.0

            # YOLO keypoints and OBB centres are floating-point image
            # coordinates. NumPy image indexing requires integer pixels.
            u_pixel = int(round(float(u)))
            v_pixel = int(round(float(v)))
            radius = max(0, int(radius))

            h, w = self.latest_depth_img.shape[:2]
            if not (0 <= u_pixel < w and 0 <= v_pixel < h):
                self.get_logger().warning(
                    'Depth pixel is outside the image: '
                    f'({u_pixel}, {v_pixel}), size=({w}, {h})'
                )
                return 0.0

            d_raw = self.latest_depth_img[v_pixel, u_pixel]
            if d_raw == 0:
                v_min = max(0, v_pixel - radius)
                v_max = min(h, v_pixel + radius + 1)
                u_min = max(0, u_pixel - radius)
                u_max = min(w, u_pixel + radius + 1)
                region = self.latest_depth_img[v_min:v_max, u_min:u_max]
                if np.any(region > 0):
                    d_raw = np.median(region[region > 0])
                else:
                    return 0.0
            return float(d_raw) * self.depth_scale  # 由消息编码决定深度单位
        except Exception as e:
            self.get_logger().error(f"Depth error: {e}")
            return 0.0

    def pixel_to_camera_coordinates(self, pixel, depth_radius=3):
        u=float(pixel[0])
        v=float(pixel[1])
        depth_val = self.get_depth_at(u, v, radius=depth_radius)
        if depth_val <= 0:
            self.get_logger().warn(f'Invalid depth at ({u}, {v})')
            return None

        point=rs.rs2_deproject_pixel_to_point(
            self.intrinsics,
            [u, v],
            depth_val
        )
        point=np.asarray(point, dtype=np.float64)

        if (
            point.shape != (3,)
            or not np.all(np.isfinite(point))
        ):
            self.get_logger().error(
                f'Invalid 3D point: {point}'
            )
            return None

        return point
    
    def deproject_pixel_with_depth(self, pixel, depth):
        if self.intrinsics is None:
            self.get_logger().error(
                'Camera intrinsics are unavailable'
            )
            return None

        pixel = np.asarray(pixel, dtype=np.float64,)

        if pixel.shape != (2,):
            self.get_logger().error(
                f'Invalid pixel shape: {pixel.shape}'
            )
            return None

        if (not np.all(np.isfinite(pixel)) or not np.isfinite(depth) or depth <= 0.0):
            self.get_logger().error(
                f'Invalid pixel/depth: '
                f'pixel={pixel}, depth={depth}'
            )
            return None

        point = rs.rs2_deproject_pixel_to_point(
            self.intrinsics,
            [
                float(pixel[0]),
                float(pixel[1]),
            ],
            float(depth),
        )

        point = np.asarray(
            point,
            dtype=np.float64,
        )

        if (
            point.shape != (3,)
            or not np.all(np.isfinite(point))
        ):
            self.get_logger().error(
                f'Invalid 3D point: {point}'
            )
            return None

        return point
    

    #interpolate between pixel
    def interpolate_pixel(self, point_a,point_b,alpha):
        point_a=np.asarray(point_a,dtype=np.float64)
        point_b=np.asarray(point_b,dtype=np.float64)
        return (point_a * (1 - alpha) + point_b * alpha)

    def build_3d_grasp(self,grasp_pixel,axis_start_pixel,axis_end_pixel,depth_radius,strategy_name):
        grasp_3d=self.pixel_to_camera_coordinates(grasp_pixel,depth_radius)
        axis_start_3d=self.pixel_to_camera_coordinates(axis_start_pixel,depth_radius)
        axis_end_3d=self.pixel_to_camera_coordinates(axis_end_pixel,depth_radius)

        if (
            grasp_3d is None
            or axis_start_3d is None
            or axis_end_3d is None
        ):
            self.get_logger().warning(
                f'{strategy_name}: missing depth'
            )
            return None

        x_axis=(axis_end_3d - axis_start_3d)
        x_norm=np.linalg.norm(x_axis)
        if x_norm <= 1e-6:
            self.get_logger().error(
                f'{strategy_name}: degenerate axis'
            )
            return None
        x_axis/=x_norm

        camera_z=np.array([0.0, 0.0, 1.0],dtype=np.float64)
        z_axis=(camera_z-np.dot(camera_z,x_axis)*x_axis)
        z_norm=np.linalg.norm(z_axis)
        if z_norm <= 1e-6:
            self.get_logger().error(
                f'{strategy_name}: degenerate z axis'
            )
            return None
        z_axis/=z_norm

        y_axis=np.cross(z_axis,x_axis)
        y_norm=np.linalg.norm(y_axis)

        if y_norm <= 1e-6:
            self.get_logger().error(
                f'{strategy_name}: degenerate y axis'
            )
            return None

        y_axis/=y_norm

        z_axis = np.cross(
            x_axis,
            y_axis,
        )
        z_axis /= np.linalg.norm(z_axis)

        u = int(round(grasp_pixel[0]))
        v = int(round(grasp_pixel[1]))
        return {
            'pixel': (u, v),
            'position_3d': grasp_3d,
            'axis_start_pixel': np.asarray(axis_start_pixel, dtype=np.float64),
            'axis_end_pixel': np.asarray(axis_end_pixel, dtype=np.float64),
            'axis_start_3d': axis_start_3d,
            'axis_end_3d': axis_end_3d,
            'x_axis': x_axis,
            'y_axis': y_axis,
            'z_axis': z_axis,
            'strategy': strategy_name,
        }

    def make_grasp_pose(self, x, y, z, x_dir_vec_normal, y_dir_vec_normal, z_dir_vec_normal, u_pixel, v_pixel):
        msg = PoseStamped()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.header.frame_id = "camera1_color_optical_frame"

        msg.pose.position.x = float(x)
        msg.pose.position.y = float(y)
        msg.pose.position.z = float(z)
        print("x_dir_vec_normal")
        print(x_dir_vec_normal)
        print("y_dir_vec_normal")
        print(y_dir_vec_normal)
        print("z_dir_vec_normal")
        print(z_dir_vec_normal)
        # rotation_matrix_transpose = np.array([[x_dir_vec_normal, y_dir_vec_normal, z_dir_vec_normal]])
        # rotation_matrix = rotation_matrix_transpose.T
        rotation_matrix = np.array([
                                        [x_dir_vec_normal[0], y_dir_vec_normal[0], z_dir_vec_normal[0]],
                                        [x_dir_vec_normal[1], y_dir_vec_normal[1], z_dir_vec_normal[1]],
                                        [x_dir_vec_normal[2], y_dir_vec_normal[2], z_dir_vec_normal[2]]
                                    ])
        r = R.from_matrix(rotation_matrix)

        q = r.as_quat()
        print("q")
        print(q)
        msg.pose.orientation.x = q[0]
        msg.pose.orientation.y = q[1]
        msg.pose.orientation.z = q[2]
        msg.pose.orientation.w = q[3]

        self.get_logger().info('------------------------------------------------')
        self.get_logger().info('Detected target in the camera frame')
        self.get_logger().info(f'  Pixel Ref: ({u_pixel}, {v_pixel})')
        self.get_logger().info(f'  X: {x:.4f} m')
        self.get_logger().info(f'  Y: {y:.4f} m')
        self.get_logger().info(f'  Z: {z:.4f} m')
        # self.get_logger().info(f'  Angle: {angle:.2f} rad')
        self.get_logger().info('------------------------------------------------')
        return msg

    def rot_to_quat(self, m):
        """
        Converts 3x3 rotation matrix to quaternion (w, x, y, z)
        """
        # Sum of diagonal elements
        trace = np.trace(m)
        
        if trace > 0:
            s = 0.5 / np.sqrt(trace + 1.0)
            w = 0.25 / s
            x = (m[2, 1] - m[1, 2]) * s
            y = (m[0, 2] - m[2, 0]) * s
            z = (m[1, 0] - m[0, 1]) * s
        else:
            # If trace is negative, find the largest diagonal element
            if (m[0, 0] > m[1, 1]) and (m[0, 0] > m[2, 2]):
                s = 2.0 * np.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2])
                w = (m[2, 1] - m[1, 2]) / s
                x = 0.25 * s
                y = (m[0, 1] + m[1, 0]) / s
                z = (m[0, 2] + m[2, 0]) / s
            elif m[1, 1] > m[2, 2]:
                s = 2.0 * np.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2])
                w = (m[0, 2] - m[2, 0]) / s
                x = (m[0, 1] + m[1, 0]) / s
                y = 0.25 * s
                z = (m[1, 2] + m[2, 1]) / s
            else:
                s = 2.0 * np.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1])
                w = (m[1, 0] - m[0, 1]) / s
                x = (m[0, 2] + m[2, 0]) / s
                y = (m[1, 2] + m[2, 1]) / s
                z = 0.25 * s
                
        return np.array([w, x, y, z])

    def euler_to_quaternion(self, roll, pitch, yaw):
        qx = np.sin(roll / 2) * np.cos(pitch / 2) * np.cos(yaw / 2) - np.cos(roll / 2) * np.sin(pitch / 2) * np.sin(
            yaw / 2)
        qy = np.cos(roll / 2) * np.sin(pitch / 2) * np.cos(yaw / 2) + np.sin(roll / 2) * np.cos(pitch / 2) * np.sin(
            yaw / 2)
        qz = np.cos(roll / 2) * np.cos(pitch / 2) * np.sin(yaw / 2) - np.sin(roll / 2) * np.sin(pitch / 2) * np.cos(
            yaw / 2)
        qw = np.cos(roll / 2) * np.cos(pitch / 2) * np.cos(yaw / 2) + np.sin(roll / 2) * np.sin(pitch / 2) * np.sin(
            yaw / 2)
        return [qx, qy, qz, qw]

def main(args=None):
    rclpy.init(args=args)
    default_model_path = os.environ.get("SN_MODEL_PATH", str(Path(os.environ.get("SN_WORKSPACE_DIR", Path.home() / "sn_ws")) / "yolo26-obbpose-cadaver.pt"))
    # Alternative model: yolov11-obbpose.pt in the workspace root.

    if len(sys.argv) > 1:
        if sys.argv[1].endswith('.pt'):
            model_path = sys.argv[1]
        else:
            model_path = default_model_path
    else:
        model_path = default_model_path

    print(f"Starting Grasping Node with model: {model_path}")
    node = GraspingNode(model_path)

    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()
        cv2.destroyAllWindows()


if __name__ == '__main__':
    main()
