"""离线验证手部相机分辨率变化、内参刷新和像素映射，不连接 ROS 或硬件。"""

import importlib.util  # 按实际源码路径加载检测节点，不复制生产逻辑
import math  # 用标准数学函数替代测试所需的有限性检查
from pathlib import Path  # 定位同一功能包中的生产文件
import sys  # 临时替换检测节点导入的 ROS 与视觉依赖
from types import ModuleType, SimpleNamespace  # 构造轻量消息、图像与模块替身
import unittest  # 使用标准库离线测试和断言
import threading  # 构造生产代码使用的消息锁
from collections import Counter  # 捕获新增诊断计数
from unittest.mock import patch  # 仅在模块导入期间替换真实依赖


class FakeTime:  # 模拟节点需要的 ROS 纳秒时间及时间差
    def __init__(self, nanoseconds=100_000_000_000):  # 默认采集时间为第一百秒
        self.nanoseconds = nanoseconds  # 保存整数纳秒，避免时间比较的浮点误差

    @staticmethod  # 与生产代码的 Time.from_msg 调用形式保持一致
    def from_msg(value):  # 测试直接把时间对象作为消息时间戳
        return value  # 无需执行真实 ROS 消息转换

    def __sub__(self, other):  # 支持图像年龄和 RGB-D 时间差计算
        return FakeTime(self.nanoseconds - other.nanoseconds)  # 返回可读取纳秒差的对象


class FakeIntrinsics:  # 模拟 RealSense 对五项畸变系数的要求
    @property  # 使用属性验证生产代码是否在 SDK 赋值前补齐系数
    def coeffs(self):  # 读取测试内参中的畸变系数
        return self._coeffs  # 保留完整的五项系数用于断言

    @coeffs.setter  # 模拟 SDK 固定长度赋值约束
    def coeffs(self, value):  # 生产代码必须一次性传入五个系数
        if len(value) != 5:  # 空畸变或不足五项时也不能直接写入 SDK
            raise ValueError('RealSense requires five distortion coefficients')  # 暴露未补齐系数的回归
        self._coeffs = list(value)  # 保存普通列表，便于检查标定结果


class FakeDepth:  # 记录生产代码真正使用的手腕深度像素
    def __init__(self, width, height):  # 深度尺寸由当前测试场景指定
        self.shape = (height, width)  # 与 NumPy 深度图的行列顺序相同
        self.samples = []  # 记录访问的纵横像素坐标

    def __getitem__(self, pixel):  # 实际 color_callback 会按手腕像素读取深度
        self.samples.append(pixel)  # 保存生产代码算出的像素，验证分辨率适配
        return 1000  # 模拟一千毫米深度，换算后应为一米


def load_detector():  # 通过依赖替身导入真正的手部检测节点
    modules = {}  # 仅在导入上下文中临时使用的模块表

    def add(name, **members):  # 创建具有指定接口的假依赖模块
        module = ModuleType(name)  # 不需要系统实际安装 ROS 或视觉库
        module.__dict__.update(members)  # 注入生产文件导入时需要的名字
        modules[name] = module  # 保存到临时模块替换表
        return module  # 返回对象供父模块引用

    def isfinite(value):  # 支持生产逻辑对标量及三维位置的有限性判断
        return [math.isfinite(v) for v in value] if isinstance(value, (tuple, list)) else math.isfinite(value)  # 模拟 NumPy 的逐元素检查

    add('rclpy', time=SimpleNamespace(Time=FakeTime))  # 提供节点回调所需的时间转换
    add('rclpy.node', Node=type('FakeNode', (), {}))  # 保留真实节点类的继承结构但不初始化 ROS
    add('rclpy.qos', QoSProfile=lambda **kw: SimpleNamespace(**kw), ReliabilityPolicy=SimpleNamespace(BEST_EFFORT=1))  # 提供导入所需 QoS 接口
    add('sensor_msgs')  # 声明相机消息包占位
    add('sensor_msgs.msg', Image=SimpleNamespace, CameraInfo=SimpleNamespace)  # 使用普通对象承载测试图像和内参
    add('geometry_msgs')  # 声明位姿消息包占位
    add('geometry_msgs.msg', PoseStamped=SimpleNamespace)  # 测试位置输出由记录回调检查
    add('std_msgs')  # 声明布尔消息包占位
    add('std_msgs.msg', Bool=lambda **kw: SimpleNamespace(**kw))  # 记录节点发布的手部有效性
    add('cv_bridge', CvBridge=object, CvBridgeError=type('BridgeError', (Exception,), {}))  # 避免真实图像桥导入
    add('scipy')  # 声明姿态库包占位，本测试不执行手掌朝向计算
    add('scipy.spatial')  # 保留姿态库模块层级
    add('scipy.spatial.transform', Rotation=SimpleNamespace())  # 满足原文件姿态转换导入
    add('ament_index_python')  # 声明 ROS 包路径查询接口占位
    add('ament_index_python.packages', get_package_share_directory=lambda name: '/unused')  # 测试不创建真实模型
    add('numpy', isfinite=isfinite, all=all)  # 只替换回调实际使用的数值检查接口
    add('cv2', COLOR_BGR2RGB=1, FONT_HERSHEY_SIMPLEX=0, cvtColor=lambda frame, code: frame, putText=lambda *a: None)  # 图像尺寸不变，仅跳过真实颜色转换和绘图
    drawing = SimpleNamespace(draw_landmarks=lambda *a: None, DrawingSpec=lambda **kw: None)  # 跳过预览绘图，不跳过像素定位逻辑
    hands = SimpleNamespace(HandLandmark=SimpleNamespace(WRIST=0), HAND_CONNECTIONS=[])  # 保留手腕关键点索引
    add('mediapipe', ImageFormat=SimpleNamespace(SRGB=1), Image=lambda **kw: SimpleNamespace(**kw), solutions=SimpleNamespace(hands=hands, drawing_utils=drawing))  # 提供图像包装和绘图接口
    add('mediapipe.tasks')  # 声明模型任务包占位
    add('mediapipe.tasks.python')  # 模型只通过测试检测器返回结果，不运行实际推理
    add('mediapipe.tasks.python.vision')  # 保留生产文件所需视觉模块导入
    add('mediapipe.framework')  # 声明预览关键点包层级
    add('mediapipe.framework.formats', landmark_pb2=SimpleNamespace(NormalizedLandmarkList=lambda: SimpleNamespace(landmark=[]), NormalizedLandmark=lambda **kw: SimpleNamespace(**kw)))  # 为实际颜色回调提供绘图关键点容器
    distortion = SimpleNamespace(inverse_brown_conrady=1, kannala_brandt4=2, none=0)  # 模拟已有畸变模型枚举
    add('pyrealsense2', intrinsics=FakeIntrinsics, distortion=distortion, rs2_deproject_pixel_to_point=lambda intrinsics, pixel, depth: [0.1, 0.2, depth])  # 保留真实像素输入和米制深度，替代硬件 SDK
    path = Path(__file__).resolve().parents[1] / 'sn_hand_detect/hand_pose_detect_node.py'  # 指向生产检测文件
    spec = importlib.util.spec_from_file_location('hand_detector_resolution_test', path)  # 构造源码模块导入描述
    target = importlib.util.module_from_spec(spec)  # 创建生产模块对象
    with patch.object(sys, 'path', [str(path.parents[1]), *sys.path]):  # 从工作区加载新共用模块
        import sn_hand_detect.rgbd  # 几何模块保留真实 NumPy/OpenCV，不被旧回调替身污染
        import sn_hand_detect.palm_pose  # 部分关键点几何同样使用真实 NumPy，不使用导入占位对象
    with patch.dict(sys.modules, modules):  # 仅导入期间使用替身，退出后恢复原环境
        spec.loader.exec_module(target)  # 加载原始节点类，后续测试直接调用生产回调
    return target  # 返回加载后的生产模块


detector = load_detector()  # 所有测试共用同一份真实回调实现


class HandCameraResolutionTest(unittest.TestCase):  # 验证分辨率切换相关行为
    def setUp(self):  # 每项测试创建独立节点缓存和观测记录
        self.node = detector.RealSenseHandTrackerNode.__new__(detector.RealSenseHandTrackerNode)  # 跳过硬件和 ROS 初始化，只测试回调
        self.node.rs_intrinsics = None  # 模拟尚未收到标定的启动状态
        self.node._condition = threading.Condition()  # 初始化新增统计锁
        self.node._stats = Counter()  # 保留真实拒帧计数
        self.node.tracking_point = 'palm'  # 当前默认跟踪参考点
        self.node._sampler = SimpleNamespace(point=lambda pixel: [0.1, 0.2, self.node.latest_depth_image[int(pixel[1]), int(pixel[0])] * self.node.depth_scale])  # 本组只验证像素缩放；几何由独立真实数组测试验证
        self.node.camera_info_signature = None  # 允许首次标定自动创建内参
        self.node.latest_depth_image = None  # 深度必须由当前测试配置提供
        self.node.latest_depth_stamp = None  # 标定更新时应清除旧深度时间
        self.node.last_color_stamp_ns = None  # 不使用上一项测试的图像顺序记录
        self.node.last_inference_timestamp_ms = -1  # 每项测试从新的视频推理时间开始
        self.node.image_timeout = 0.5  # 沿用生产默认图像有效期
        self.node.depth_max_skew = 0.1  # 沿用生产默认 RGB-D 采集时差阈值
        self.node.depth_scale = 0.001  # 测试深度数组使用毫米数值
        self.now = FakeTime()  # 同时驱动采集时刻和当前 ROS 时间
        self.visible = []  # 记录生产回调发布的有效性
        self.detected_times = []  # 记录实际送入 MediaPipe 的时间戳
        self.poses = []  # 记录生产回调最终选出的手腕位置与图像尺寸
        self.node.right_visible_pub = SimpleNamespace(publish=self.visible.append)  # 不发布真实 ROS 消息
        self.node.get_logger = lambda: SimpleNamespace(info=lambda *a, **kw: None, warning=lambda *a, **kw: None, error=lambda *a, **kw: None)  # 允许生产日志调用并屏蔽输出
        self.node.get_clock = lambda: SimpleNamespace(now=lambda: self.now)  # 生产代码从可控时钟读取图像年龄
        self.node.get_parameter = lambda name: SimpleNamespace(value=False)  # 禁用 OpenCV 预览窗口
        self.frame = None  # 当前彩色图由场景指定尺寸
        self.node.bridge = SimpleNamespace(imgmsg_to_cv2=lambda *a, **kw: self.frame)  # 保留实际图像形状，不执行消息复制
        point = SimpleNamespace(x=0.25, y=0.5, z=0.0)  # 设置一个与分辨率无关的归一化手腕位置
        self.detection = SimpleNamespace(hand_landmarks=[[point]], handedness=[[SimpleNamespace(category_name='Right')]])  # 模拟右手检测结果
        self.node.landmarker = SimpleNamespace(detect_for_video=self.detect)  # 实际回调仍执行关键点到像素的换算
        self.node.calculate_hand_pose = lambda landmarks, position, shape, label, stamp: (self.poses.append((position, shape, label, stamp)) or True)  # 记录原始定位数据并模拟三维手掌有效
        self.node.optical_frame = 'camera1_color_optical_frame'  # 新默认输入来自工具相机
        self.node.inference_max_width = 4096  # 分辨率测试保留原图推理，缩小推理另行覆盖

    def detect(self, image, timestamp):  # 模拟 MediaPipe 返回结果，同时记录其真实输入时间
        self.detected_times.append(timestamp)  # 用于验证不再假设固定三十帧间隔
        return self.detection  # 返回统一归一化关键点，检查不同尺寸的像素映射

    def info(self, width, height, fx=600.0, d=()):  # 构造当前彩色分辨率对应的标定消息
        return SimpleNamespace(width=width, height=height, k=[fx, 0.0, width / 2, 0.0, fx, height / 2, 0.0, 0.0, 1.0], d=list(d), distortion_model='plumb_bob')  # 主点位于当前尺寸中心

    def prepare_images(self, width, height):  # 提供尺寸一致的当前配置图像与深度
        self.frame = SimpleNamespace(shape=(height, width, 3))  # 彩色图形状采用高、宽、通道顺序
        self.node.latest_depth_image = FakeDepth(width, height)  # 深度图采用高、宽顺序
        self.node.latest_depth_stamp = self.now  # 保证 RGB-D 采集时刻对应

    def message(self):  # 构造当前时刻的彩色图消息
        return SimpleNamespace(header=SimpleNamespace(stamp=self.now, frame_id='camera1_color_optical_frame'))  # 源时间和坐标系都匹配工具相机

    def test_resolution_change_refreshes_intrinsics_and_clears_old_depth(self):  # 新尺寸必须使用新的内参和新深度
        self.node.camera_info_callback(self.info(640, 480))  # 先接收原分辨率标定
        original = self.node.rs_intrinsics  # 保存原对象用于检查是否真正重建
        self.prepare_images(640, 480)  # 模拟旧配置还有缓存深度
        self.node.camera_info_callback(self.info(1280, 720, fx=900.0))  # 接收更高分辨率与更新焦距
        self.assertIsNot(self.node.rs_intrinsics, original)  # 不能沿用旧内参结构
        self.assertEqual((self.node.rs_intrinsics.width, self.node.rs_intrinsics.height), (1280, 720))  # 检查采用新的尺寸
        self.assertEqual(self.node.rs_intrinsics.fx, 900.0)  # 焦距来自 CameraInfo，而不是按旧图像比例猜测
        self.assertIsNone(self.node.latest_depth_image)  # 不能在新配置下继续读取旧深度
        self.assertIsNone(self.node.latest_depth_stamp)  # 旧深度时刻也需要一起丢弃

    def test_unchanged_info_preserves_depth_and_intrinsics(self):  # 周期重复标定不能每次清空深度
        info = self.info(1280, 720)  # 当前有效分辨率
        self.node.camera_info_callback(info)  # 首次构造内参
        original = self.node.rs_intrinsics  # 保存对象身份
        self.prepare_images(1280, 720)  # 填入当前有效深度
        depth = self.node.latest_depth_image  # 记录当前深度对象
        self.node.camera_info_callback(info)  # 接收内容完全相同的下一条标定
        self.assertIs(self.node.rs_intrinsics, original)  # 相同内参应直接复用
        self.assertIs(self.node.latest_depth_image, depth)  # 不应因此丢弃每帧深度

    def test_same_size_with_changed_focal_length_refreshes(self):  # 同尺寸下标定更新也要生效
        self.node.camera_info_callback(self.info(1280, 720))  # 初始焦距为六百
        self.prepare_images(1280, 720)  # 填入旧标定下的深度
        self.node.camera_info_callback(self.info(1280, 720, fx=700.0))  # 仅改变焦距
        self.assertEqual(self.node.rs_intrinsics.fx, 700.0)  # 不能仅按尺寸判断是否更新
        self.assertIsNone(self.node.latest_depth_image)  # 标定变化时等待新配置深度

    def test_distortion_coefficients_padded_before_sdk_assignment(self):  # 验证 SDK 固定五项系数的兼容处理
        self.node.camera_info_callback(self.info(1280, 720, d=(0.1, 0.2)))  # 输入不足五项的有效标定
        self.assertEqual(self.node.rs_intrinsics.coeffs, [0.1, 0.2, 0.0, 0.0, 0.0])  # 必须先补齐后再赋值

    def test_invalid_calibration_disables_old_intrinsics(self):  # 无效标定不能悄悄沿用旧模型
        for width, fx in ((0, 600.0), (1280, 0.0), (1280, math.nan)):  # 分别检查空尺寸、零焦距和非数值
            with self.subTest(width=width, fx=fx):  # 每一种情况独立报告
                self.node.camera_info_callback(self.info(1280, 720))  # 先恢复一个有效标定
                self.node.camera_info_callback(self.info(width, 720, fx=fx))  # 再传入当前无效标定
                self.assertIsNone(self.node.rs_intrinsics)  # 禁止继续用旧内参定位
                self.assertFalse(self.visible[-1].data)  # 同时通知跟踪控制器暂停

    def test_normalized_wrist_uses_actual_image_dimensions(self):  # 验证原尺寸和新尺寸都按实际宽高映射
        for width, height in ((640, 480), (1280, 720), (1920, 1080)):  # 覆盖新的一零八零行彩色输入，不把像素比例写死
            with self.subTest(width=width, height=height):  # 每组分辨率分别断言
                self.now = FakeTime(self.now.nanoseconds + 100_000_000)  # 提供更新的采集时刻
                self.node.camera_info_callback(self.info(width, height))  # 使用对应尺寸的真实标定路径
                self.prepare_images(width, height)  # 提供与标定一致的 RGB-D 尺寸
                self.node.color_callback(self.message())  # 调用真实生产颜色回调
                self.assertEqual(self.node.latest_depth_image.samples[-1], (height // 2, width // 4))  # 检查归一化位置确实映射到当前图像
                self.assertEqual(self.poses[-1][0][2], 1.0)  # 深度仍正确换算为一米，与分辨率无关
                self.assertEqual(self.poses[-1][1], (height, width, 3))  # 姿态流程拿到原始尺寸，而非固定旧尺寸
                self.assertTrue(self.visible[-1].data)  # 尺寸匹配的有效右手可以继续用于跟踪

    def test_current_frame_models_follow_the_correct_hand_and_source_stamp(self):  # 不把另一只手或另一帧模型用于补全
        self.node.camera_info_callback(self.info(640, 480))  # 当前相机标定
        self.prepare_images(640, 480)  # 当前帧有效 RGB-D
        self.detection.hand_landmarks *= 2  # 同帧检测到两只手
        self.detection.handedness = [[SimpleNamespace(category_name='Left')], [SimpleNamespace(category_name='Right')]]  # 保留检测器顺序
        models = [object(), object()]  # 两只手使用不同的模型哨兵
        self.detection.hand_world_landmarks = models  # 对应 MediaPipe 的当前帧输出
        captured = []  # 捕获真正传入生产几何函数的模型
        self.node.calculate_hand_pose = lambda points, wrist, shape, label, stamp, model: (captured.append((label, stamp, model)) or True)  # 不运行神经网络
        self.node.color_callback(self.message())  # 实际接入路径必须传递正确模型
        self.assertEqual(captured, [('Left', self.now, models[0]), ('Right', self.now, models[1])])  # 对应关系和原始采集时刻都不能丢失
        self.assertTrue(self.visible[-1].data)  # 部分手部成功定位后沿用原控制话题

    def test_old_intrinsics_reject_new_image_size(self):  # 分辨率切换期间不能用旧焦距定位新图像
        self.node.camera_info_callback(self.info(640, 480))  # 内参暂时仍来自旧配置
        self.prepare_images(1280, 720)  # 新的彩色和深度图已先到达
        self.node.color_callback(self.message())  # 真实回调必须在推理前拒绝该帧
        self.assertEqual(self.detected_times, [])  # 不把不匹配的图像送入后续定位流程
        self.assertFalse(self.visible[-1].data)  # 等待对应内参期间暂停跟踪

    def test_mismatched_depth_size_is_rejected(self):  # 深度与彩色未完成尺寸切换时同样等待
        self.node.camera_info_callback(self.info(1280, 720))  # 标定已对应新尺寸
        self.prepare_images(1280, 720)  # 彩色图使用新尺寸
        self.node.latest_depth_image = FakeDepth(640, 480)  # 但深度缓存仍是旧尺寸
        self.node.color_callback(self.message())  # 不允许错位的 RGB-D 像素采样
        self.assertEqual(self.detected_times, [])  # 不进入推理后的手腕读取流程
        self.assertFalse(self.visible[-1].data)  # 明确标记当前无可靠手部位置

    def test_video_timestamps_follow_capture_gaps(self):  # 高分辨率丢帧后不再伪造固定三十帧时间
        self.node.camera_info_callback(self.info(1280, 720))  # 建立当前配置标定
        self.prepare_images(1280, 720)  # 提供第一帧有效 RGB-D
        self.node.color_callback(self.message())  # 第一次推理采集于第一百秒
        self.now = FakeTime(100_200_000_000)  # 下一帧采集在两百毫秒后
        self.prepare_images(1280, 720)  # 同步更新当前深度时刻
        self.node.color_callback(self.message())  # 再次走生产推理时间计算
        self.assertEqual(self.detected_times, [100000, 100200])  # 两次推理反映真实采集间隔

    def test_video_millisecond_timestamps_remain_strictly_increasing(self):  # 毫秒取整也不能产生重复视频时间
        self.node.camera_info_callback(self.info(1280, 720))  # 建立当前尺寸内参
        self.prepare_images(1280, 720)  # 第一帧时间为整数毫秒
        self.node.color_callback(self.message())  # 记录第一次推理
        self.now = FakeTime(self.now.nanoseconds + 500_000)  # 第二帧仅晚半毫秒，用来检查边界
        self.prepare_images(1280, 720)  # 保持深度与当前图像时刻对应
        self.node.color_callback(self.message())  # 两帧取整会同毫秒，但生产代码应递增
        self.assertEqual(self.detected_times, [100000, 100001])  # 满足 MediaPipe VIDEO 模式严格递增要求

    def test_other_camera_image_is_rejected(self):  # 防止改订阅后仍混用第二相机外参
        self.node.camera_info_callback(self.info(1280, 720))  # 工具相机标定已准备
        self.prepare_images(1280, 720)  # 正常彩色和深度尺寸
        msg = self.message()  # 源时间有效
        msg.header.frame_id = 'camera2_color_optical_frame'  # 输入却来自另一台相机
        self.node.color_callback(msg)  # 必须在推理和坐标转换前拒绝
        self.assertEqual(self.detected_times, [])  # 不把错误图像送入跟踪
        self.assertFalse(self.visible[-1].data)  # 明确使控制器停止

    def test_result_expiring_during_inference_is_not_published(self):  # 慢推理结果不能伪装成当前目标
        self.node.camera_info_callback(self.info(1280, 720))
        self.prepare_images(1280, 720)
        def slow_detect(image, timestamp):  # 不等待实际时间，直接推进采集年龄
            self.now = FakeTime(self.now.nanoseconds + 600_000_000)
            return self.detection
        self.node.landmarker.detect_for_video = slow_detect
        self.node.color_callback(self.message())
        self.assertEqual(self.poses, [])  # 过期结果不进入机械臂目标话题
        self.assertEqual(self.node._stats['inference_stale'], 1)
        self.assertFalse(self.visible[-1].data)

    def test_inference_resize_preserves_native_depth_coordinates(self):  # 缩小模型输入后仍按原始深度尺寸定位
        for width, height in ((1280, 720), (1920, 1080)):  # 两种采集分辨率都缩到相同模型尺寸
            with self.subTest(width=width, height=height):  # 分别检查每档输入的真实像素位置
                self.now = FakeTime(self.now.nanoseconds + 100_000_000)  # 每帧使用独立且递增的采集时刻
                self.node.camera_info_callback(self.info(width, height))  # 标定随采集尺寸刷新
                self.prepare_images(width, height)  # 深度定位保留原始对齐图尺寸
                self.node.inference_max_width = 640  # 保持模型输入上限，避免高分辨率增加模型输入像素数
                with patch.object(detector.cv2, 'resize', lambda frame, size: SimpleNamespace(shape=(size[1], size[0], 3)), create=True):  # 仅替代图像缩放，保留真实坐标换算
                    self.node.color_callback(self.message())  # 运行真实缩放和像素定位路径
                self.assertEqual(self.node.latest_depth_image.samples[-1], (height // 2, width // 4))  # 定位使用原图像素，不能误用模型图尺寸
                self.assertEqual(self.poses[-1][1], (height, width, 3))  # 手掌几何始终收到原始分辨率


if __name__ == '__main__':  # 直接运行时执行标准库离线测试
    unittest.main()  # 不初始化 ROS 节点，不加载模型，不操作相机或机械臂
