#!/usr/bin/env python3
"""Detect a receiver hand in camera1 only while the arm awaits handover."""  # 说明当前模块或方法的用途

import math  # 导入距离、角度和有限数值检查所需的数学函数
from pathlib import Path  # 导入可移植文件路径构造工具

import cv2  # 导入图像转换、缩放和预览所需的 OpenCV
import mediapipe as mp  # 导入手部关键点检测与结果绘图接口
import rclpy  # 导入 ROS 2 Python 通信及节点管理接口
from ament_index_python.packages import get_package_share_directory  # 导入 ROS 包安装目录查询函数，定位已安装的手部模型
from cv_bridge import CvBridge, CvBridgeError  # 导入 ROS 图像转换器及对应转换异常
from mediapipe.tasks import python  # 导入手部关键点检测与结果绘图接口
from mediapipe.tasks.python import vision  # 导入手部关键点检测与结果绘图接口
from rclpy.node import Node  # 导入 ROS 2 节点基类，用于管理参数、订阅和服务
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data  # 导入状态保留策略及相机传感器 QoS 配置
from sensor_msgs.msg import Image  # 导入 ROS 彩色图像消息
from std_msgs.msg import Bool  # 导入手部有效性及检测使能使用的布尔消息


class ReleaseHandDetectNode(Node):  # 定义到位后运行的 camera1 接手检测节点
    def __init__(self):  # 初始化对象所需的缓存、参数和通信接口
        super().__init__('release_hand_detect_node')  # 初始化对象所需的缓存、参数和通信接口
        self.declare_parameter('color_topic', '/camera/camera1/color/image_raw')  # 设置原器具相机 camera1 的彩色图像输入话题
        self.declare_parameter('image_timeout_sec', 0.35)  # 设置图像最大允许年龄，超过即拒绝该帧（秒）
        self.declare_parameter('detection_rate_hz', 10.0)  # 设置 camera1 接手检测的最大推理频率（Hz）
        # Normalized image coordinates [left, top, right, bottom]. Calibrate this
        # to the receiving area to exclude hands at the edge of the tool image.
        self.declare_parameter('release_roi', [0.0, 0.0, 1.0, 1.0])  # 设置归一化接手区域，顺序为左、上、右、下
        self.timeout = float(self.get_parameter('image_timeout_sec').value)  # 读取 camera1 图像最大有效年龄，推理前后均检查
        rate = float(self.get_parameter('detection_rate_hz').value)  # 读取接手检测的推理频率上限，单位 Hz
        self.roi = list(self.get_parameter('release_roi').value)  # 读取归一化接手区域，顺序是左、上、右、下
        if (not math.isfinite(rate) or rate <= 0.0  # 推理频率必须是有限正数，才可计算限频间隔
                or not math.isfinite(self.timeout) or self.timeout <= 0.0):  # 图像有效期也必须是有限正数
            raise ValueError('Image timeout and detection rate must be finite and positive')  # 拒绝当前非法参数或退化数据，交由调用方处理失败
        if (len(self.roi) != 4 or not all(math.isfinite(v) for v in self.roi)  # ROI 必须有四个有限数，分别表示两条横向和纵向边界
                or not 0.0 <= self.roi[0] < self.roi[2] <= 1.0  # 横向边界必须在图像归一化范围内，且左边界小于右边界
                or not 0.0 <= self.roi[1] < self.roi[3] <= 1.0):  # 纵向边界必须在归一化范围内，且上边界小于下边界
            raise ValueError('release_roi must be [left, top, right, bottom] within [0, 1]')  # 拒绝当前非法参数或退化数据，交由调用方处理失败
        self.interval_ns = int(1e9 / rate)  # 把 Hz 换算为两次推理之间最小采集时间差，单位纳秒
        self.bridge = CvBridge()  # 创建图像转换器，将 ROS 图像消息转换为 OpenCV 或 NumPy 数据
        self.enabled = False  # 默认不做 camera1 接手推理，仅在机械臂到位后启用
        self.enabled_stamp_ns = 0  # 初始化接手阶段的采集时间边界
        self.last_stamp_ns = None  # 初始化 camera1 消息时间戳，用于过滤重复和倒序图像
        self.last_processed_ns = None  # 清除上次推理时刻，使新阶段第一帧可立即处理
        model = Path(get_package_share_directory('sn_hand_detect')) / 'models/hand_landmarker.task'  # 定位已有手部模型，camera1 复用同一模型资产
        self.landmarker = vision.HandLandmarker.create_from_options(  # 创建仅用于接手图像存在性确认的 MediaPipe 检测器
            vision.HandLandmarkerOptions(  # 开始配置独立图像模式下的手部检测阈值
                base_options=python.BaseOptions(model_asset_path=str(model)),  # 指定包内已安装的手部关键点模型文件
                running_mode=vision.RunningMode.IMAGE,  # 对每个接手图像独立推理，不保留跨帧视频跟踪状态
                num_hands=2,  # 每帧最多检测两只手
                min_hand_detection_confidence=0.6,  # 首次检出手部的最低置信度为 0.6
                min_hand_presence_confidence=0.6))  # 设定存在置信度并完成接手检测器配置
        self.publisher = self.create_publisher(Bool, '/delivery/release_hand_visible', 1)  # 仅发布接手区域内是否有有效手部，不发布器具检测结果
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)  # 保留最近一个状态，供后启动的订阅者立即读取
        self.enabled_sub = self.create_subscription(  # 订阅控制器的接手阶段使能状态
            Bool, '/delivery/awaiting_release', self.enabled_callback, latched)  # 保留最近使能值，使稍晚启动的检测节点也能正确进入阶段
        self.image_sub = self.create_subscription(  # 订阅原器具相机 camera1 的彩色图像
            Image, self.get_parameter('color_topic').value, self.image_callback,  # 输入话题可由参数覆盖，每帧交给接手图像回调
            qos_profile_sensor_data)  # 完成图像订阅，使用与相机发布端兼容的传感器 QoS

    def enabled_callback(self, msg):  # 切换 camera1 检测使能，并设置新会话采集时间边界
        if msg.data and not self.enabled:  # 只有从禁用切换为启用时，开启新的接手时间边界
            self.enabled_stamp_ns = self.get_clock().now().nanoseconds  # 开启新接手阶段，只允许此后采集的图像参与确认
            self.last_processed_ns = None  # 清除上次推理时刻，使新阶段第一帧可立即处理
        self.enabled = msg.data  # 跟随控制器发布的接手检测使能状态
        self.publisher.publish(Bool(data=False))  # 发布无有效接手观测，让控制器清零连续确认计时

    def image_callback(self, msg):  # 只对新鲜且限频后的图像执行接手区域手部检测
        if not self.enabled:  # 机械臂尚未到位或已离开接手阶段时，不执行推理
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        stamp = rclpy.time.Time.from_msg(msg.header.stamp).nanoseconds  # 提取图像采集时刻，用于拒绝旧帧并按采集间隔限频
        age = (self.get_clock().now().nanoseconds - stamp) / 1e9  # 计算当前图像采集年龄，推理前后都会再次执行
        if (not 0.0 <= age <= self.timeout or stamp <= self.enabled_stamp_ns  # 过期、未来或接手使能前采集的图像，不能参与释放确认
                or (self.last_stamp_ns is not None and stamp <= self.last_stamp_ns)):  # 拒绝重复和倒序图像，避免同一旧帧被多次累计
            self.publisher.publish(Bool(data=False))  # 发布无有效接手观测，让控制器清零连续确认计时
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        self.last_stamp_ns = stamp  # 记录最新接收图像的采集时刻，后续只接受更晚图像
        if self.last_processed_ns is not None and stamp - self.last_processed_ns < self.interval_ns:  # 距上次推理采集时刻太近时跳过，控制最大推理频率
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        self.last_processed_ns = stamp  # 记录本帧推理的采集时间，按采集间隔限制推理频率
        try:  # 保护当前转换或异步操作，异常时由后续分支处理
            frame = self.bridge.imgmsg_to_cv2(msg, desired_encoding='rgb8')  # 直接把 camera1 彩色消息转为 MediaPipe 要求的 RGB 图像
            # Inference only needs a presence test; reduce the 1280x720 stream.
            height, width = frame.shape[:2]  # 读取图像高宽，计算等比例缩小后的尺寸
            if width > 640:  # 大于六百四十像素宽时缩小图像，减少接手确认的推理开销
                frame = cv2.resize(frame, (640, max(1, round(height * 640 / width))))  # 保持宽高比，且确保缩小后的图像高度至少为一像素
            result = self.landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=frame))  # 对本张有效图像执行独立手部检测
            visible = any(  # 任一检测手腕落在接手区域内，就视为本帧存在接手手部
                self.roi[0] <= hand[0].x <= self.roi[2]  # 要求手腕横坐标位于 ROI 的左右边界之间
                and self.roi[1] <= hand[0].y <= self.roi[3]  # 同时要求手腕纵坐标位于 ROI 的上下边界之间
                for hand in result.hand_landmarks)  # 遍历检测到的手，索引零为每只手的手腕关键点
            # Reject an observation that became stale during inference as well.
            age = (self.get_clock().now().nanoseconds - stamp) / 1e9  # 计算当前图像采集年龄，推理前后都会再次执行
            self.publisher.publish(Bool(data=visible and 0.0 <= age <= self.timeout))  # 只有接手区域内有手且推理结束时图像仍新鲜，才发布有效确认
        except (CvBridgeError, ValueError, RuntimeError, cv2.error) as error:  # 本次转换、推理或异步请求异常时进入失败处理
            self.publisher.publish(Bool(data=False))  # 发布无有效接手观测，让控制器清零连续确认计时
            self.get_logger().warning(f'Camera1 hand detection failed: {error}', throttle_duration_sec=2.0)  # 输出当前数据或阶段异常的告警

    def destroy_node(self):  # 关闭视觉资源并销毁 ROS 节点
        self.landmarker.close()  # 关闭 MediaPipe 检测器并释放模型资源
        super().destroy_node()  # 调用 ROS 基类释放节点通信资源


def main(args=None):  # 初始化 ROS 并运行节点，退出时清理资源
    rclpy.init(args=args)  # 初始化 ROS 上下文，并允许命令行覆盖节点参数
    node = ReleaseHandDetectNode()  # 保存主 ROS 节点，通过ReleaseHandDetectNode得到当前值
    try:  # 保护当前转换或异步操作，异常时由后续分支处理
        rclpy.spin(node)  # 持续处理图像、话题、服务和定时器回调
    finally:  # 无论正常退出还是出现异常，都执行资源清理
        node.destroy_node()  # 退出时销毁节点并释放它持有的资源
        rclpy.shutdown()  # 关闭 ROS 上下文


if __name__ == '__main__':  # 当__name__等于'__main__'时执行下方分支
    main()  # 作为脚本直接运行时启动节点入口
