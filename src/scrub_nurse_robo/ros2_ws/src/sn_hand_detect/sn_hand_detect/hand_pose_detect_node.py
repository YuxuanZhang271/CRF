#!/usr/bin/env python3

from concurrent.futures import Future
import threading  # 收帧与推理分别执行
import time  # 单调时钟用于耗时统计
from collections import Counter, deque  # 有界缓存与拒帧计数
from sn_hand_detect.rgbd import DepthSampler  # 两种深度输入共用关键点采样
from sn_hand_detect.palm_pose import (
    PALM_CORE, PALM_SAMPLES, estimate_partial_palm, estimate_rtmpose_palm,
    landmark_in_image, palm_rotation, translate_palm_reference,
)

import os  # 导入路径拼接所需的系统接口

import rclpy  # 导入 ROS 2 Python 通信及节点管理接口
from rclpy.node import Node  # 导入 ROS 2 节点基类，用于管理参数、订阅和服务
from rclpy.qos import QoSProfile, ReliabilityPolicy  # 为高分辨率图像配置仅缓存最新一帧的传感器订阅
from sensor_msgs.msg import Image, CameraInfo  # 导入相机图像和内参标定消息
from geometry_msgs.msg import PoseStamped  # 导入带采集时间和坐标系的位姿消息
from std_msgs.msg import Bool  # 导入手部有效性及检测使能使用的布尔消息
from cv_bridge import CvBridge, CvBridgeError  # 导入 ROS 图像转换器及对应转换异常
from scipy.spatial.transform import Rotation as R  # 导入旋转矩阵到四元数的姿态转换工具
from ament_index_python.packages import get_package_share_directory  # 导入 ROS 包安装目录查询函数，定位已安装的手部模型

import cv2  # 导入图像转换、缩放和预览所需的 OpenCV
import numpy as np  # 导入三维坐标及旋转矩阵运算所需的 NumPy
import mediapipe as mp  # 导入手部关键点检测与结果绘图接口
from mediapipe.tasks import python  # 导入手部关键点检测与结果绘图接口
from mediapipe.tasks.python import vision  # 导入手部关键点检测与结果绘图接口
from mediapipe.framework.formats import landmark_pb2  # 导入手部关键点检测与结果绘图接口

# Import the RealSense SDK
import pyrealsense2 as rs  # 导入 RealSense 像素深度反投影接口

class RealSenseHandTrackerNode(Node):  # 使用器具相机的 RGB-D 图像检测手掌位置及平面朝向
    hand_backend = 'mediapipe'
    rtmpose_min_keypoint_score = .15
    rtmpose_min_depth_points = 3
    rtmpose_depth_tolerance_m = .045

    def __init__(self):  # 初始化对象所需的缓存、参数和通信接口
        super().__init__('realsense_hand_tracker_node')  # 初始化对象所需的缓存、参数和通信接口
        
        self.bridge = CvBridge()  # 创建图像转换器，将 ROS 图像消息转换为 OpenCV 或 NumPy 数据
        self.latest_depth_image = None  # 清空对齐深度缓存，避免后续帧使用无效或旧深度
        self.latest_depth_stamp = None  # 初始化最近深度图采集时间，收到深度消息后再赋值
        self.depth_scale = 0.001  # 默认把 16 位深度的毫米值转换为米
        self.last_color_stamp_ns = None  # 尚未处理彩色图，后续用于拒绝重复或倒序时间戳
        self.rs_intrinsics = None  # 等待与当前彩色图分辨率匹配的 RealSense 标定内参
        self.camera_info_signature = None  # 缓存分辨率与标定值，仅在配置变化时重建内参
        self.last_inference_timestamp_ms = -1  # 保证 MediaPipe 视频时间戳严格递增，支持丢帧与不同帧率
        self.declare_parameter('color_topic', '/camera/camera1/color/image_raw')  # 工具和手部共用 camera1 彩色图
        self.declare_parameter('use_aligned_depth', True)  # 关闭时用内外参查找原始深度对应点
        self.use_aligned_depth = self.get_parameter('use_aligned_depth').value  # 启动时选择输入方式
        self.declare_parameter('depth_topic', '/camera/camera1/aligned_depth_to_color/image_raw' if self.use_aligned_depth else '/camera/camera1/depth/image_rect_raw')  # 深度话题跟随模式
        self.declare_parameter('depth_camera_info_topic', '/camera/camera1/depth/camera_info')  # 原始深度内参
        self.declare_parameter('depth_extrinsics_topic', '/camera/camera1/extrinsics/depth_to_color')  # 厂内标定外参
        self.declare_parameter('depth_optical_frame', 'camera1_depth_optical_frame')  # 原始深度光学帧
        self.declare_parameter('camera_info_topic', '/camera/camera1/color/camera_info')  # 使用同一彩色相机标定
        self.declare_parameter('optical_frame', 'camera1_color_optical_frame')  # 避免换图像话题后仍误用 camera2 的 TF
        self.declare_parameter('tracking_point', 'palm')  # 默认跟踪手掌中心；wrist 可恢复旧手腕测量
        self.declare_parameter('partial_hand_enabled', True)  # 腕部或其他掌部点缺失时，用当前帧模型和剩余深度估计同一个掌心
        self.declare_parameter('partial_hand_max_fit_error_m', 0.015)  # 部分关键点配准的最大三维内点残差，单位米
        self.declare_parameter('partial_hand_reference_timeout_sec', 0.5)  # 模型短时不可靠时，可信掌心参考最多保留半秒；回退仍需当前帧三个实测点
        self.partial_hand_enabled = self.get_parameter('partial_hand_enabled').value  # 启动时读取开关
        self.partial_hand_max_fit_error = float(self.get_parameter('partial_hand_max_fit_error_m').value)  # 不把模型预测直接当作深度
        self.partial_hand_reference_timeout = float(self.get_parameter('partial_hand_reference_timeout_sec').value)  # 只允许短时补充，不无限延用旧手形
        self._palm_references = {}  # 左右手独立缓存，回退结果不延长原参考的采集时间
        if (type(self.partial_hand_enabled) is not bool or not np.isfinite(self.partial_hand_max_fit_error) or self.partial_hand_max_fit_error <= 0.
                or not np.isfinite(self.partial_hand_reference_timeout) or self.partial_hand_reference_timeout <= 0.):  # 检查两个独立时效与几何参数
            raise ValueError('Invalid partial hand reconstruction parameters')  # 拒绝字符串开关或非法残差阈值
        self.declare_parameter('inference_max_width', 640)  # 推理图缩小，深度定位仍使用原始分辨率
        self.optical_frame = self.get_parameter('optical_frame').value  # 保存允许的输入光学坐标系
        self.tracking_point = self.get_parameter('tracking_point').value  # 保存定位参考点类型
        self.inference_max_width = int(self.get_parameter('inference_max_width').value)  # 保存手部推理宽度上限
        if self.tracking_point not in ('palm', 'wrist') or self.inference_max_width <= 0:  # 不接受未定义的定位点或无效尺寸
            raise ValueError('tracking_point must be palm/wrist and inference_max_width must be positive')  # 启动阶段拒绝错误配置
        self.declare_parameter('image_timeout_sec', 0.5)  # 设置图像最大允许年龄，超过即拒绝该帧（秒）
        self.declare_parameter('rgb_depth_max_skew_sec', 0.1)  # 限制彩色图与对齐深度图的采集时间差（秒）
        self.declare_parameter('camera_z_offset_m', 0.0)  # 保留相机 Z 轴测量兼容偏移，递送偏移由控制器独立设置（米）
        self.declare_parameter('show_preview', False)  # 控制是否显示 OpenCV 预览窗口
        self.image_timeout = float(self.get_parameter('image_timeout_sec').value)  # 读取允许使用的最大图像年龄，单位秒
        self.depth_max_skew = float(self.get_parameter('rgb_depth_max_skew_sec').value)  # 读取彩色与深度采集时间差上限，单位秒
        self.camera_z_offset = float(self.get_parameter('camera_z_offset_m').value)  # 读取相机 Z 方向兼容偏移，通常保持零以发布真实手腕位置
        if (not np.isfinite(self.image_timeout) or self.image_timeout <= 0.0  # 图像时效阈值必须是有限正数，不能使用零、负数或无穷值
                or not np.isfinite(self.depth_max_skew) or self.depth_max_skew <= 0.0  # 彩色与深度的同步容差也必须是有限正数
                or not np.isfinite(self.camera_z_offset)):  # 测量偏移必须是有限值，允许根据兼容需求正负调整
            raise ValueError('Invalid hand image timing or camera offset parameters')  # 拒绝当前非法参数或退化数据，交由调用方处理失败

        self.hand_backend = self.declare_parameter('hand_backend', self.hand_backend).value
        if self.hand_backend not in ('mediapipe', 'rtmpose_m'):
            raise ValueError("hand_backend must be 'mediapipe' or 'rtmpose_m'")
        self.hand_inference_device = self.declare_parameter('hand_inference_device', 'gpu').value
        if self.hand_inference_device not in ('gpu', 'cpu'):
            raise ValueError("hand_inference_device must be 'gpu' or 'cpu'")

        if self.hand_backend == 'rtmpose_m':
            from sn_hand_detect.rtmpose import RTMPoseThresholds
            self.rtmpose_thresholds = RTMPoseThresholds(
                min_detection_score=self.declare_parameter(
                    'rtmpose_min_detection_score', RTMPoseThresholds.min_detection_score).value,
                min_presence_score=self.declare_parameter(
                    'rtmpose_min_presence_score', RTMPoseThresholds.min_presence_score).value,
                min_handedness_score=self.declare_parameter(
                    'rtmpose_min_handedness_score', RTMPoseThresholds.min_handedness_score).value,
            )
        self.rtmpose_min_keypoint_score = self.declare_parameter(
            'rtmpose_min_keypoint_score', self.rtmpose_min_keypoint_score).value
        self.rtmpose_min_depth_points = self.declare_parameter(
            'rtmpose_min_depth_points', self.rtmpose_min_depth_points).value
        self.rtmpose_depth_tolerance_m = self.declare_parameter(
            'rtmpose_depth_tolerance_m', self.rtmpose_depth_tolerance_m).value
        if not np.isfinite(self.rtmpose_min_keypoint_score) or self.rtmpose_min_keypoint_score < 0:
            raise ValueError('rtmpose_min_keypoint_score must be finite and non-negative')
        if not 3 <= self.rtmpose_min_depth_points <= 21:
            raise ValueError('rtmpose_min_depth_points must be between 3 and 21')
        if not np.isfinite(self.rtmpose_depth_tolerance_m) or self.rtmpose_depth_tolerance_m <= 0:
            raise ValueError('rtmpose_depth_tolerance_m must be finite and positive')

        self._condition = threading.Condition()  # 锁内只交换消息，不执行推理
        self._preview_ready = threading.Condition()  # 预览独立等待，避免抢占 RGB-D 配对通知
        self._depths = deque(maxlen=12)  # 有界缓存用于按采集时刻配对
        self._pending = self._color_info = self._depth_info = self._extrinsics = None  # 最新待处理图像与标定
        self._preview = self._sampler = None  # 最新显示结果及工作线程专用采样上下文
        self._closing = False  # 关闭时先结束工作线程
        self._stats = Counter()  # 每两秒汇总接收、拒帧和耗时
        self._last_right_stamp_ns = self._last_right_publish_monotonic = None  # 跨统计窗口保留最近有效右手的采集时刻和发布时刻
        sensor_qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)  # 只缓存最新图像，避免高分辨率推理时积压旧帧
        # Setup ROS 2 Subscribers
        self.info_sub = self.create_subscription(  # 订阅工具相机彩色内参，用于深度反投影
            CameraInfo,  # 该订阅接收相机内参和畸变信息
            self.get_parameter('camera_info_topic').value,  # 内参与当前工具相机图像一致
            lambda msg: self.receive_info(msg, '_color_info'),  # 收到标定参数后构造 RealSense 内参结构
            sensor_qos  # 内参变化时尽快使用最新标定，兼容传感器发布端 QoS
        )  # 结束参数填写，完成创建 ROS 话题订阅
        
        self.depth_sub = self.create_subscription(  # 订阅已对齐到彩色图坐标的深度流
            Image,  # 该订阅接收 ROS 图像消息
            self.get_parameter('depth_topic').value,  # 对齐深度与彩色关键点共享像素坐标
            self.receive_depth,  # 在深度回调中缓存图像、采集时间和单位比例
            sensor_qos  # 只缓存最新对齐深度，继续由采集时间差检查 RGB-D 对应关系
        )  # 结束参数填写，完成创建 ROS 话题订阅

        self.color_sub = self.create_subscription(  # 订阅工具相机彩色图像，驱动手腕检测与三维定位
            Image,  # 该订阅接收 ROS 图像消息
            self.get_parameter('color_topic').value,  # 手部定位与工具识别订阅同一物理相机
            self.receive_color,  # 每张有效彩色图触发手部关键点推理
            sensor_qos  # 只缓存最新彩色图，推理过慢时丢弃旧帧而非累积跟踪延迟
        )  # 结束参数填写，完成创建 ROS 话题订阅

        # Setup ROS 2 Publishers for hand poses
        self.left_hand_pose_pub = self.create_publisher(PoseStamped, '/hand_pose/left', 10)  # 保留原有左手三维位姿发布接口
        self.right_hand_pose_pub = self.create_publisher(PoseStamped, '/hand_pose/right', 10)  # 持续发布右手三维测量，供实时递送坐标转换
        self.right_visible_pub = self.create_publisher(Bool, '/hand_pose/right_visible', 1)  # 每帧通知有效右手是否存在，使用最新一条状态减少延迟

        if not self.use_aligned_depth:  # 原始深度模式需要内参及静态外参
            from realsense2_camera_msgs.msg import Extrinsics  # RealSense 外参消息
            from rclpy.qos import DurabilityPolicy  # 后启动节点仍可接收静态外参
            self.depth_info_sub = self.create_subscription(CameraInfo, self.get_parameter('depth_camera_info_topic').value, lambda msg: self.receive_info(msg, '_depth_info'), sensor_qos)  # 缓存深度内参
            latched = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)  # 匹配驱动锁存外参
            self.extrinsics_sub = self.create_subscription(Extrinsics, self.get_parameter('depth_extrinsics_topic').value, lambda msg: self.receive_info(msg, '_extrinsics'), latched)  # 缓存深度到彩色变换
        self.diagnostic_timer = self.create_timer(2., self.report_stats)  # 工作线程卡顿时仍能统计接收情况
        ready = Future()
        self._worker = threading.Thread(target=self.run_inference, args=(ready,), name='hand_inference', daemon=True)
        self._worker.start()
        ready.result()  # 初始化失败时由主线程报告，避免留下一直收帧却无法推理的节点
        if self.hand_backend == 'rtmpose_m':
            self.get_logger().info(f'RTMDet-Nano + RTMPose-M initialized on {self.hand_inference_device.upper()}')
        else:
            self.get_logger().info(f'MediaPipe Hand Landmarker initialized with {self.hand_inference_device.upper()} delegate')

    def create_landmarker(self):
        directory = os.path.join(get_package_share_directory('sn_hand_detect'), 'models')
        if self.hand_backend == 'rtmpose_m':
            from sn_hand_detect.rtmpose import RTMPose
            return RTMPose(directory, self.hand_inference_device, self.rtmpose_thresholds)

        model = os.path.join(directory, 'hand_landmarker.task')
        delegate = python.BaseOptions.Delegate[self.hand_inference_device.upper()]
        options = vision.HandLandmarkerOptions(
            base_options=python.BaseOptions(model_asset_path=model, delegate=delegate),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=2,
            min_hand_detection_confidence=0.6,
            min_hand_presence_confidence=0.6,
            min_tracking_confidence=0.5,
        )
        return vision.HandLandmarker.create_from_options(options)

    def run_inference(self, ready):
        """在同一工作线程中创建、使用并释放推理资源。"""
        try:
            self.landmarker = self.create_landmarker()
        except Exception as error:
            ready.set_exception(error)
            return
        try:
            ready.set_result(None)
            self.process_frames()
        finally:
            self.landmarker.close()

    def count(self, name, value=1):  # 小范围加锁，统计不影响图像处理
        with self._condition:
            self._stats[name] += value  # 接收线程与推理线程共享计数

    def record_inference(self, elapsed_ms):  # 一次完成的模型调用作为一个样本，不把累计耗时误当单帧耗时
        with self._condition:
            self._stats['inferred'] += 1  # 独立于 processed，推理前拒绝的图像不应稀释模型平均耗时
            self._stats['inference_ms'] += round(elapsed_ms)  # 保留原有两秒累计字段及毫秒取整行为
            self._stats['inference_max_ms'] = max(self._stats['inference_max_ms'], elapsed_ms)  # 记录本窗口最慢一次推理

    def record_right_measurement(self, stamp):  # 只统计实际产生有效右手位姿的图像，不用重发刷新采集年龄
        now = time.monotonic()  # 发布间隔使用不受 ROS 时钟调整影响的单调时间
        age_ms = (self.get_clock().now().nanoseconds - stamp.nanoseconds) / 1e6  # 原始采集到有效输出的实际延迟
        with self._condition:
            self._stats['right_measurements'] += 1  # 每张产生有效右手的图像计一次
            self._stats['right_age_ms'] += age_ms  # 为本窗口有效测量平均年龄累计总和
            self._stats['right_age_max_ms'] = max(self._stats['right_age_max_ms'], age_ms)  # 捕捉发布延迟的长尾
            previous = getattr(self, '_last_right_publish_monotonic', None)  # 首帧没有发布间隔
            if previous is not None:
                self._stats['right_gap_max_ms'] = max(self._stats['right_gap_max_ms'], (now-previous)*1000)  # 包含跨统计窗口的有效输出间隔
            self._last_right_stamp_ns, self._last_right_publish_monotonic = stamp.nanoseconds, now  # 保留真实采集时刻，不伪造成当前测量

    def reject(self, reason):  # 每个被处理但无效的彩色帧只发布一次否定结果
        self.count(reason)  # 分类记录拒帧原因
        self.right_visible_pub.publish(Bool(data=False))  # 继续使用控制器既有连续丢帧容错

    def receive_info(self, msg, field):  # 标定消息只入缓存，工作线程使用同一快照
        with self._condition:
            setattr(self, field, msg)  # ROS 消息入缓存后不再修改
            self._condition.notify()  # 唤醒等待标定的处理循环

    def receive_depth(self, msg):  # 高频回调不做 CvBridge 转换或三维计算
        with self._condition:
            self._depths.append(msg)  # 超出容量时自动丢弃最老深度
            self._stats['rx_depth'] += 1  # 真实节点内接收数
            self._condition.notify()  # 等待中的彩色帧可能现在能够配对

    def receive_color(self, msg):  # 最新彩色帧优先，不累积等待推理的队列
        with self._condition:
            self._stats['rx_color'] += 1  # 真实节点内接收数
            if self._pending is not None:
                self._stats['replaced'] += 1  # 主动跳过中间帧不等于检测到无手
            waiting_since = self._pending[1] if self._pending is not None else time.monotonic()  # 覆盖图像时保留首次等待起点，防止持续输入无限延后配对
            self._pending = (msg, waiting_since)  # 最多保存一个未处理彩色帧，共用不可延长的等待期限
            self._condition.notify()  # 唤醒推理线程

    @staticmethod
    def stamp_ns(msg):  # 配对直接比较整数采集时间，避免接收时间误差
        return msg.header.stamp.sec * 1_000_000_000 + msg.header.stamp.nanosec

    def take_pair(self):  # 等待最近时刻的深度，锁外执行全部重计算
        with self._condition:
            while not self._closing:
                if self._pending is None:
                    self._condition.wait(.05)  # 无图像时不忙等
                    continue
                color, waiting_since = self._pending  # 拿到最新图像及本轮首次等待起点
                stamp = self.stamp_ns(color)  # 使用彩色采集时刻配对
                depth = min(self._depths, key=lambda msg: abs(self.stamp_ns(msg) - stamp), default=None)  # 在有界缓存中找最接近帧
                remaining = .04 - (time.monotonic() - waiting_since)  # 等待期限不随新彩色帧重置
                if (depth is None or abs(self.stamp_ns(depth) - stamp) > self.depth_max_skew * 1e9) and remaining > 0:
                    self._condition.wait(min(.005, remaining))  # 容差内立即处理；仅缺失或错时深度才有界等待
                    continue
                self._pending = None  # 本帧只处理一次，新图像可立即进入空槽
                return color, depth, self._color_info, self._depth_info, self._extrinsics  # 固定消息和标定快照
        return None  # 退出时不再启动新推理

    def process_frames(self):  # 单独工作线程串行使用模型及几何缓存
        while True:
            pair = self.take_pair()  # 不持锁等待图像处理完成
            if pair is None:
                return  # 关闭时退出线程
            color, depth, color_info, depth_info, extrinsics = pair  # 该次计算不读取实时接收缓存
            started = time.monotonic()  # 记录整次处理耗时
            try:
                if color_info is None or depth is None:
                    self.reject('missing_rgbd')  # 缺少标定或深度时不能估计位置
                    continue
                if abs(self.stamp_ns(color) - self.stamp_ns(depth)) > self.depth_max_skew * 1e9:
                    self.reject('rgbd_skew')  # 明确区分 RGB-D 时差和未检测到手
                    continue
                if not self.use_aligned_depth and (depth_info is None or depth_info.header.frame_id != self.get_parameter('depth_optical_frame').value):
                    self.reject('depth_calibration')  # 原始深度必须使用对应的标定
                    continue
                self.camera_info_callback(color_info)  # 只有工作线程更新计算所用内参
                self.depth_callback(depth)  # 转换选定的深度，不会被接收回调覆盖
                if self.rs_intrinsics is None or self.latest_depth_image is None:
                    continue  # 校验失败已发布不可用状态
                self._sampler = DepthSampler(self.latest_depth_image, self.depth_scale, color_info, None if self.use_aligned_depth else depth_info, extrinsics)  # 为当前图像对建立固定几何上下文
                self.color_callback(color)  # 同步模型运行不会阻塞 ROS 收帧
            except Exception as error:
                self.reject('processing_error')  # 不让单帧转换异常悄悄杀死工作线程
                self.get_logger().warning(f'Hand RGB-D processing: {error}', throttle_duration_sec=2.)  # 限频报告具体原因
            finally:
                elapsed = (time.monotonic() - started) * 1000  # 毫秒耗时便于与图像周期比较
                with self._condition:
                    self._stats['processed'] += 1  # 包含明确拒绝的帧
                    self._stats['total_ms'] += elapsed  # 当前窗口总耗时
                    self._stats['max_ms'] = max(self._stats['max_ms'], elapsed)  # 保留长尾停顿

    def report_stats(self):  # 定时统计不依赖推理是否正在阻塞
        with self._condition:
            values = self._stats.copy()  # 先取快照再格式化日志
            self._stats.clear()  # 下个窗口重新计数
            last_stamp = getattr(self, '_last_right_stamp_ns', None)  # 最近有效样本不能随统计窗口清空
            last_publish = getattr(self, '_last_right_publish_monotonic', None)  # 无新样本时仍报告实际断更时间
        count = values['processed']  # 日志保留已完成数量，便于识别正在阻塞的推理
        values['processed'] = count  # 无完成帧时也明确输出零
        average = values.pop('total_ms', 0) / max(1, count)  # 无完成帧时避免除零
        maximum = values.pop('max_ms', 0)  # 最慢一帧
        values['inferred'] = values['inferred']  # 没有模型调用完成时也显式输出零
        values['inference_total_ms'] = values['inference_ms']  # 明确标注累计量，同时保留旧 inference_ms 字段
        values['inference_avg_ms'] = round(values['inference_ms'] / max(1, values['inferred']), 1)  # 按实际模型调用次数求平均
        values['inference_max_ms'] = round(values['inference_max_ms'], 1)  # 单帧最大推理耗时，与累计量分开
        values['right_measurements'] = values['right_measurements']  # 显式显示是否没有有效右手更新
        values['right_age_avg_ms'] = round(values.pop('right_age_ms', 0) / max(1, values['right_measurements']), 1)  # 有效输出时的平均采集年龄
        values['right_age_max_ms'] = round(values['right_age_max_ms'], 1)  # 本窗口有效输出的最大采集年龄
        values['right_gap_max_ms'] = round(values['right_gap_max_ms'], 1)  # 本窗口完成的有效输出间隔最大值
        values['right_age_current_ms'] = None if last_stamp is None else round((self.get_clock().now().nanoseconds-last_stamp)/1e6, 1)  # 无新帧时年龄继续增加，不把空窗口显示成新鲜测量
        values['right_gap_current_ms'] = None if last_publish is None else round((time.monotonic()-last_publish)*1000, 1)  # 当前已多久没有有效右手输出
        self.get_logger().debug(f'Hand RGB-D/2s: {dict(values)} process_ms={average:.1f}/{maximum:.1f}')

    def preview_once(self):  # 仅由主线程调用 GUI，显示阻塞不会阻塞收帧或推理
        with self._preview_ready:
            # 新帧立即唤醒；仅在断流时超时返回，处理窗口事件和退出请求。
            self._preview_ready.wait_for(lambda: self._preview is not None, timeout=.05)
            result, self._preview = self._preview, None  # 显示结果也只保留最新一帧
        if not self.get_parameter('show_preview').value:
            return  # 关闭显示时不绘图、不处理窗口
        if result is None:
            cv2.waitKey(1)
            return
        frame, detection = result  # 当前结果已完成位姿发布
        if frame.shape[1] > 1280:  # 高分辨率预览等比缩小，避免窗口超过屏幕而看不到完整画面
            preview_height = max(1, round(frame.shape[0] * 1280 / frame.shape[1]))  # 保留整幅图像的宽高比，不裁剪视野
            frame = cv2.resize(frame, (1280, preview_height))  # 仅缩放显示副本，三维定位仍使用原始图像和内参
        for landmarks in detection.hand_landmarks:
            proto = landmark_pb2.NormalizedLandmarkList()  # 转为 MediaPipe 绘图格式
            proto.landmark.extend(landmark_pb2.NormalizedLandmark(x=p.x, y=p.y, z=p.z) for p in landmarks)  # 原图归一化关键点
            mp.solutions.drawing_utils.draw_landmarks(frame, proto, mp.solutions.hands.HAND_CONNECTIONS)  # 仅在开启预览时绘制
        cv2.imshow('ROS 2 RealSense Hand Tracker', frame)  # 显示最新检测结果
        cv2.waitKey(1)  # GUI 等待独立于收帧和推理

    def stop_worker(self):  # 退出前等待模型使用结束，避免线程与模型销毁竞争
        with self._condition:
            self._closing = True  # 禁止开始下一帧
            self._condition.notify_all()  # 唤醒等待中的工作线程
        self._worker.join()  # 当前推理完成后再释放模型

    def camera_info_callback(self, msg: CameraInfo):  # 把 ROS 相机标定参数转换为 RealSense 内参
        """Converts ROS 2 CameraInfo into a native pyrealsense2 intrinsics object."""  # 把 ROS 相机标定参数转换为 RealSense 内参
        valid_calibration = (  # 反投影前必须有合法尺寸、有限内参和正焦距
            msg.width > 0 and msg.height > 0  # 拒绝空尺寸或未初始化的标定信息
            and all(np.isfinite(v) for v in (*msg.k, *msg.d))  # 内参和畸变系数都不能含 NaN 或无穷
            and msg.k[0] > 0.0 and msg.k[4] > 0.0  # 横向和纵向焦距必须为正
            and getattr(getattr(msg, 'header', None), 'frame_id', self.optical_frame) in ('', self.optical_frame)  # 拒绝来自另一物理相机的标定
        )  # 完成标定有效性判断，不按旧分辨率比例猜测新内参
        if not valid_calibration:  # 无效标定不能继续使用此前缓存的旧内参
            self.rs_intrinsics = None  # 禁止后续彩色回调使用无效或不明标定定位
            self.camera_info_signature = None  # 标定恢复后，即使数值相同也重新构造内参
            self.right_visible_pub.publish(Bool(data=False))  # 通知跟踪控制器暂停使用手部目标
            self.get_logger().warning('Invalid hand-camera calibration; waiting for CameraInfo', throttle_duration_sec=2.0)  # 限频提示等待有效标定
            return  # 等待后续相机标定消息恢复定位
        signature = (msg.width, msg.height, tuple(msg.k), tuple(msg.d), msg.distortion_model)  # 分辨率、焦距或畸变变化均触发刷新
        if signature != self.camera_info_signature:  # 切换分辨率或更新标定时自动重建，而非只在首次启动时读取
            # Create an empty pyrealsense2 intrinsics structure
            intrinsics = rs.intrinsics()  # 创建 RealSense 原生内参结构，供反投影接口读取
            
            # Populate dimensions
            intrinsics.width = msg.width  # 填入标定图像宽度
            intrinsics.height = msg.height  # 填入标定图像高度
            
            # Populate principal points and focal lengths from K matrix
            # msg.k layout: [fx, 0, cx, 0, fy, cy, 0, 0, 1]
            intrinsics.ppx = msg.k[2]  # 从内参矩阵 K 读取主点横坐标 cx
            intrinsics.ppy = msg.k[5]  # 从内参矩阵 K 读取主点纵坐标 cy
            intrinsics.fx = msg.k[0]  # 从内参矩阵 K 读取横向焦距 fx
            intrinsics.fy = msg.k[4]  # 从内参矩阵 K 读取纵向焦距 fy
            
            # Map the distortion model
            if msg.distortion_model == 'plumb_bob':  # 把 ROS 针孔相机畸变模型映射为 RealSense 对应模型
                intrinsics.model = rs.distortion.inverse_brown_conrady  # 按现有标定约定使用逆 Brown-Conrady 畸变类型
            elif msg.distortion_model == 'equidistant':  # 等距鱼眼模型使用 RealSense 的对应畸变类型
                intrinsics.model = rs.distortion.kannala_brandt4  # 为鱼眼相机设置 Kannala-Brandt 四参数模型
            else:  # 前面的条件不成立时，进入对应的备用或失败分支
                intrinsics.model = rs.distortion.none  # 其他标定模型沿用无畸变处理
                
            # Populate distortion coefficients (realsense expects an array of 5 floats)
            coefficients = [float(d) for d in msg.d[:5]]  # 先在普通列表中收集最多五个畸变参数
            coefficients.extend([0.0] * (5 - len(coefficients)))  # SDK 赋值前补齐五项，兼容无畸变或少于五项的标定
            intrinsics.coeffs = coefficients  # 一次性写入满足 RealSense 固定长度要求的系数

            self.rs_intrinsics = intrinsics  # 保存完整标定结构，后续每帧反投影复用
            self.camera_info_signature = signature  # 相同的重复 CameraInfo 无需重建或清空缓存
            self._palm_references = {}  # 相机内参改变后不能继续使用旧标定下的三维位移参考
            self.latest_depth_image = None  # 丢弃配置切换前的深度，等待当前配置的新深度图
            self.latest_depth_stamp = None  # 不让旧深度时间戳混入新的 RGB-D 定位
            self.get_logger().info(f'Hand-camera intrinsics updated: {msg.width}x{msg.height}, fx={intrinsics.fx:.3f}, fy={intrinsics.fy:.3f}')  # 输出实际尺寸和焦距

    def deproject_landmark(self, landmark, width, height):  # 从原分辨率对齐深度中稳健读取一个三维关键点
        if not landmark_in_image(landmark):
            return None
        if self.hand_backend == 'rtmpose_m':
            if not np.isfinite(landmark.score) or landmark.score < self.rtmpose_min_keypoint_score:
                return None
        if getattr(self, '_sampler', None) is not None:  # 工作线程使用固定图像对的标定
            return self._sampler.point((landmark.x * width, landmark.y * height))  # 返回彩色相机三维坐标
        x = max(0, min(int(landmark.x * width), width - 1))  # 归一化横坐标映射到原图像素
        y = max(0, min(int(landmark.y * height), height - 1))  # 归一化纵坐标映射到原图像素
        patch = self.latest_depth_image[max(0, y - 2):min(height, y + 3), max(0, x - 2):min(width, x + 3)]  # 五乘五邻域降低深度孔洞影响
        meters = np.asarray(patch, dtype=np.float64) * self.depth_scale  # 按实际深度编码统一换算为米
        valid = meters[np.isfinite(meters) & (meters > 0.18)]  # 排除无深度、非数及近距离盲区
        if valid.size < 3:  # 至少三个有效像素才接受邻域中值
            return None  # 不用单个异常深度生成控制目标
        depth = float(np.median(valid))  # 中值抑制边缘深度跳变
        point = np.asarray(rs.rs2_deproject_pixel_to_point(self.rs_intrinsics, [x, y], depth), dtype=np.float64)  # 反投影到当前相机光学帧
        return point if np.all(np.isfinite(point)) else None  # 拒绝无效三维坐标

    def calculate_hand_pose(self, hand_landmarks, wrist_pos_3d, frame_shape, hand_label, timestamp, model_landmarks=None):  # 发布手掌中心及可选平面姿态
        height, width = frame_shape[:2]  # 关键点归一化坐标始终映射到实际深度尺寸
        points = [wrist_pos_3d] + [self.deproject_landmark(hand_landmarks[i], width, height) for i in (5, 9, 17)]  # 复用本图像已求得的手腕深度，避免再做一次相同的极线搜索
        measured = dict(zip((0, 5, 9, 17), points))  # 后续配准与短时位移回退共用实测点
        if self.hand_backend == 'rtmpose_m' and self.tracking_point == 'palm':
            estimate = estimate_rtmpose_palm(
                hand_landmarks, measured, self._sampler, self.partial_hand_enabled,
                lambda index: self.deproject_landmark(hand_landmarks[index], width, height),
                min_points=self.rtmpose_min_depth_points, tolerance_m=self.rtmpose_depth_tolerance_m)
            if estimate is None:
                self.count('rtmpose_palm_rejected')
                return False
            position, rotation, partial = estimate
            if partial:
                self.count('rtmpose_visible_depth')
            return self.publish_pose(position, rotation, hand_label, timestamp)

        capture_ns = getattr(timestamp, 'nanoseconds', None)  # 兼容离线时钟与 ROS 图像时刻
        if capture_ns is None and hasattr(timestamp, 'sec'):
            capture_ns = timestamp.sec*1_000_000_000 + timestamp.nanosec  # 保留采集时间，不能用处理完成时间更新参考
        translated = False  # 位移回退不能刷新可信模板，避免误差无限累计
        good = [point for point in points if point is not None]  # 收集具有可靠深度的掌部点
        partial = (self.tracking_point == 'palm' and model_landmarks is not None  # 当前帧模型存在时才允许补全缺失掌部
                   and getattr(self, 'partial_hand_enabled', True) and any(point is None for point in points))  # 完整掌部保留原测量
        position = np.asarray(wrist_pos_3d if wrist_pos_3d is not None else [0., 0., 0.], dtype=np.float64)  # wrist 模式保留原始参考位置
        if self.tracking_point == 'palm':  # 默认使用手掌中心，减少手腕偏离掌心的问题
            if len(good) < 3 and not partial:  # 模型补全路径还可从其余指根及近端关节收集实测点
                return False  # 通知本帧不可用于跟踪，不突然跳回手腕目标
            if good:
                position = np.mean(good, axis=0)  # 兼容旧测量；部分模型路径会在验证后替换此临时位置
        rotation = palm_rotation(np.asarray(points), position) if all(point is not None for point in points) else None  # 完整掌部继续使用原来的实测几何
        if partial:  # 仅掌部缺失时执行模型配准和位置回退
            for index in PALM_SAMPLES:
                if index not in measured:
                    measured[index] = self.deproject_landmark(hand_landmarks[index], width, height)  # 允许用指根及近端关节替代缺失腕部
            estimate = estimate_partial_palm(model_landmarks, measured, getattr(self, 'partial_hand_max_fit_error', .015))  # 模型只提供相对手形，位置和尺度由实测深度约束
            if estimate is None:
                self.count('partial_palm_model_rejected')  # 区分模型不匹配与最后确实没有三维目标
                reference = getattr(self, '_palm_references', {}).get(hand_label.lower())  # 不将另一只手的旧坐标用于回退
                if reference is not None and capture_ns is not None and 0 < (capture_ns-reference[0])/1e9 <= getattr(self, 'partial_hand_reference_timeout', .5):
                    estimate = translate_palm_reference(reference[1], reference[2], measured, getattr(self, 'partial_hand_max_fit_error', .015))  # 每帧都验证新的掌部位移
                    translated = estimate is not None  # 仅位置有效时保留无朝向标记
            if estimate is None:
                self.count('partial_palm_rejected')  # 无足够一致的三维点，不发布虚构掌心
                return False  # 沿用控制器的丢帧与丢手处理
            position, rotation, unused_inliers = estimate  # 部分可见时仍输出原定义的四点掌心
            self.count('partial_palm_translation' if translated else 'partial_palm')  # 区分三维模型配准与短时位置回退
        if self.tracking_point == 'palm' and getattr(self, 'partial_hand_enabled', True) and not translated and capture_ns is not None:  # 只有可信定位才能建立短时参考
            if 13 not in measured:
                measured[13] = self.deproject_landmark(hand_landmarks[13], width, height)  # 缓存无名指根，补充腕部离开画面后的掌部支持
            if not hasattr(self, '_palm_references'):
                self._palm_references = {}  # 离线调用同样使用独立缓存
            self._palm_references[hand_label.lower()] = (capture_ns, position.copy(), {i: np.asarray(p).copy() for i, p in measured.items() if i in PALM_CORE and p is not None})  # 不缓存手指弯曲点
        return self.publish_pose(position, rotation, hand_label, timestamp)

    def publish_pose(self, position, rotation, hand_label, timestamp):
        quat = np.zeros(4, dtype=np.float64) if rotation is None else R.from_matrix(rotation).as_quat()  # 无可靠朝向时仅发布位置，保持既有零哨兵协议
        msg = PoseStamped()  # 本消息是视觉测量，不是可直接执行的机械臂目标
        msg.header.stamp = timestamp  # 使用原始图像时刻供历史 TF 查询
        msg.header.frame_id = self.optical_frame  # 与真正输入的工具相机光学帧一致
        msg.pose.position.x, msg.pose.position.y = float(position[0]), float(position[1])  # 写入所选参考点位置
        msg.pose.position.z = float(position[2]) + self.camera_z_offset  # 相机兼容偏移与控制器递送偏移分开
        msg.pose.orientation.x, msg.pose.orientation.y, msg.pose.orientation.z, msg.pose.orientation.w = (float(v) for v in quat)  # 零姿态哨兵不得当作固定目标姿态
        publisher = self.left_hand_pose_pub if hand_label.lower() == 'left' else self.right_hand_pose_pub  # 保留既有左右手话题接口
        publisher.publish(msg)  # 输出参考点及可选掌面方向
        return True  # 三维参考点有效；朝向缺失不使位置跟踪中断

    def depth_callback(self, msg: Image):  # 缓存对齐深度图，并记录采集时间与深度单位
        expected_frame = self.optical_frame if getattr(self, 'use_aligned_depth', True) else self.get_parameter('depth_optical_frame').value  # 按输入模式校验光学帧
        if msg.encoding not in ('16UC1', '32FC1') or (msg.header.frame_id and msg.header.frame_id != expected_frame):  # 编码和对齐深度光学帧都须匹配
            self.latest_depth_image = None  # 清空对齐深度缓存，避免后续帧使用无效或旧深度
            self.right_visible_pub.publish(Bool(data=False))  # 通知控制器右手当前不可用于定位，立即暂停并取消运动
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        try:  # 保护当前转换或异步操作，异常时由后续分支处理
            self.latest_depth_image = self.bridge.imgmsg_to_cv2(msg, desired_encoding="passthrough")  # 保留深度编码数值，将对齐深度消息转换为 NumPy 数组缓存
            self.latest_depth_stamp = rclpy.time.Time.from_msg(msg.header.stamp)  # 记录深度图的原始采集时刻，与彩色图检查时间差
            self.depth_scale = 0.001 if msg.encoding == '16UC1' else 1.0  # 16UC1 的毫米值乘千分之一，32FC1 的米值直接使用
        except CvBridgeError as e:  # 本次转换、推理或异步请求异常时进入失败处理
            self.latest_depth_image = None  # 清空对齐深度缓存，避免后续帧使用无效或旧深度
            self.get_logger().error(f"CvBridge Depth Error: {e}")  # 输出导致本次操作失败的错误信息

    def color_callback(self, msg: Image):  # 从新鲜 RGB-D 图像检测并发布有效手腕位置
        if msg.header.frame_id and msg.header.frame_id != self.optical_frame:  # 图像来源和配置外参不一致时禁止定位
            self.reject('wrong_color_frame')  # 避免把错误相机测量转换成运动目标
            return  # 等待匹配的图像和光学帧
        stamp = rclpy.time.Time.from_msg(msg.header.stamp)  # 读取图像或位姿消息的原始采集时刻
        age = (self.get_clock().now() - stamp).nanoseconds / 1e9  # 用当前 ROS 时间计算采集年龄，并由纳秒换算为秒
        if self.latest_depth_image is None or self.rs_intrinsics is None or self.latest_depth_stamp is None:  # 图像对与标定必须完整
            self.reject('missing_rgbd')
            return
        depth_age = (self.get_clock().now() - self.latest_depth_stamp).nanoseconds / 1e9  # 深度也要独立满足采集时效
        if not 0.0 <= age <= self.image_timeout or not 0.0 <= depth_age <= self.image_timeout:  # 任一路过期或来自未来均拒绝
            self.reject('image_stale')
            return
        if abs((stamp - self.latest_depth_stamp).nanoseconds / 1e9) > self.depth_max_skew:  # 禁止混用不同采集时刻
            self.reject('rgbd_skew')
            return
        if self.last_color_stamp_ns is not None and stamp.nanoseconds <= self.last_color_stamp_ns:  # 重复倒序消息不用于定位
            self.reject('duplicate_color')
            return
        self.last_color_stamp_ns = stamp.nanoseconds  # 标记该彩色帧已被处理，拒绝重复或倒序帧

        try:  # 保护当前转换或异步操作，异常时由后续分支处理
            frame = self.bridge.imgmsg_to_cv2(msg, desired_encoding="bgr8")  # 将彩色 ROS 消息转为 OpenCV 使用的 BGR 图像
        except CvBridgeError as e:  # 本次转换、推理或异步请求异常时进入失败处理
            self.reject('color_conversion')  # 通知控制器右手当前不可用于定位，立即暂停并取消运动
            self.get_logger().error(f"CvBridge Color Error: {e}")  # 输出导致本次操作失败的错误信息
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        if getattr(self, 'use_aligned_depth', True) and frame.shape[:2] != self.latest_depth_image.shape[:2]:  # 对齐深度与彩色图尺寸必须一致，才能用同一像素读取深度
            self.reject('aligned_size')  # 通知控制器右手当前不可用于定位，立即暂停并取消运动
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        if frame.shape[:2] != (self.rs_intrinsics.height, self.rs_intrinsics.width):  # 分辨率切换期间不能用旧尺寸的内参处理新图像
            self.reject('color_calibration')  # 等到图像、对齐深度和内参尺寸一致后再恢复定位
            self.get_logger().warning('Hand-camera image size does not match CameraInfo; waiting for matching calibration', throttle_duration_sec=2.0)  # 提示等待相机发布对应尺寸标定
            return  # 不靠缩放旧焦距猜测新相机模型，避免改变视场时产生三维位置误差

        model_frame = frame
        if frame.shape[1] > self.inference_max_width:
            ratio = self.inference_max_width / frame.shape[1]
            model_frame = cv2.resize(frame, (self.inference_max_width, max(1, round(frame.shape[0] * ratio))))
        try:
            inference_started = time.monotonic()
            if self.hand_backend == 'rtmpose_m':
                detection_result = self.landmarker.detect(model_frame)
            else:
                rgb = cv2.cvtColor(model_frame, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                timestamp_ms = max(stamp.nanoseconds // 1_000_000, self.last_inference_timestamp_ms + 1)
                self.last_inference_timestamp_ms = timestamp_ms
                detection_result = self.landmarker.detect_for_video(mp_image, timestamp_ms)
        except (ValueError, RuntimeError) as error:  # 本次转换、推理或异步请求异常时进入失败处理
            self.reject('inference_error')  # 通知控制器右手当前不可用于定位，立即暂停并取消运动
            self.get_logger().error(f'Hand detection failed: {error}')  # 输出导致本次操作失败的错误信息
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        self.record_inference((time.monotonic() - inference_started) * 1000)  # 同时记录推理次数、累计值及单帧最大值
        if not 0 <= (self.get_clock().now() - stamp).nanoseconds / 1e9 <= self.image_timeout:  # 推理后再次检查，不能发布计算过期的结果
            self.reject('inference_stale')  # 单独统计慢推理导致的过期
            return  # 保留原采集时间，禁止伪造新鲜结果
        right_valid = False  # 只有有效三维右手才允许跟随
        right_seen = False  # 区分没有识别右手和右手深度无效
        models = getattr(detection_result, 'hand_world_landmarks', [])  # 当前帧的米制相对手形，绝不是机械臂 world 坐标
        for hand_index, (landmarks, handedness) in enumerate(zip(detection_result.hand_landmarks, detection_result.handedness)):  # 同时保留左右手输出与对应模型
            wrist = self.deproject_landmark(landmarks[0], frame.shape[1], frame.shape[0])  # 用邻域中值替代单像素深度
            label = handedness[0].category_name  # 获取对应左右手类别
            right_seen |= label.lower() == 'right'  # 保留二维检测是否成功
            if wrist is None and self.tracking_point == 'wrist':  # 手腕模式必须有有效手腕深度
                continue  # 不输出零距离目标
            if hand_index < len(models):  # 新模型路径保留原始图像时刻及左右手一一对应
                valid = self.calculate_hand_pose(landmarks, wrist, frame.shape, label, msg.header.stamp, models[hand_index])  # 部分掌部可见时配准剩余实测点
            else:
                valid = self.calculate_hand_pose(landmarks, wrist, frame.shape, label, msg.header.stamp)  # RTMPose 只提供二维坐标和关键点分数
            right_valid |= bool(valid) and label.lower() == 'right'  # 只累计右手有效性
        if right_valid:
            self.record_right_measurement(stamp)  # 以原始采集时刻统计延迟，不刷新过期判定依据
        self.right_visible_pub.publish(Bool(data=right_valid))  # 每个处理完成的图像发布一次检测状态
        self.count('valid_right' if right_valid else ('right_depth_invalid' if right_seen else 'no_right_detected'))  # 区分无有效手与接收中断
        if self.get_parameter('show_preview').value:  # 关闭预览时连绘制也跳过
            with self._preview_ready:
                self._preview = (frame, detection_result)  # 旧预览可被直接覆盖
                self._preview_ready.notify()

    def destroy_node(self):  # 关闭视觉资源并销毁 ROS 节点
        self.stop_worker()  # 等待工作线程关闭模型
        cv2.destroyAllWindows()  # 由主线程关闭预览窗口
        super().destroy_node()  # 调用 ROS 基类释放节点通信资源

def main(args=None):  # ROS 收帧、模型推理、GUI 分别执行
    from rclpy.executors import SingleThreadedExecutor, ExternalShutdownException  # 收帧仍采用简单串行执行器
    rclpy.init(args=args)  # 允许启动参数覆盖配置
    node = RealSenseHandTrackerNode()  # 构造检测器和工作线程
    executor = SingleThreadedExecutor()  # 专门处理轻量接收回调
    executor.add_node(node)  # 所有订阅与诊断定时器属于该执行器
    def spin():  # 后台处理 ROS 消息
        try:
            executor.spin()  # 原生等待无需忙轮询
        except ExternalShutdownException:
            pass  # Ctrl+C 时正常退出
    receiver = threading.Thread(target=spin, name='hand_receiver')  # 与模型计算独立
    receiver.start()  # 启动消息接收
    try:
        while rclpy.ok():  # 主线程只负责可选预览
            node.preview_once()  # GUI 的线程亲和性由主线程满足
    except KeyboardInterrupt:
        pass  # 统一执行下方资源清理
    finally:
        executor.shutdown()  # 先停止接收，不再增加待处理图像
        receiver.join()  # 等接收回调退出
        node.destroy_node()  # 再停止推理并关闭模型、窗口
        rclpy.try_shutdown()  # 避免 SIGINT 触发重复 shutdown 异常


if __name__ == '__main__':
    main()  # 作为 ROS 可执行程序启动
