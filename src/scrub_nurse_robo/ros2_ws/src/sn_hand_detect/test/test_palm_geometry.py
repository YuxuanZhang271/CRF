"""验证工具相机中的掌心深度、法线和历史 TF 朝向变换。"""  # 只使用合成深度，不连接相机或机械臂

import importlib.util  # 从工作区加载待测源码
from pathlib import Path  # 定位发送节点代码
import sys  # 限定 ROS 模块替身的作用域
from types import ModuleType, SimpleNamespace  # 构造消息及通信替身
import unittest  # 标准离线测试框架
from unittest.mock import patch  # 临时替换依赖

import numpy as np  # 使用真实数组检查深度几何，避免复制算法
import pyrealsense2 as rs  # 使用真实反投影接口验证米制坐标
from scipy.spatial.transform import Rotation  # 独立检查四元数旋转组合
from test_hand_camera_resolution import FakeTime, load_detector  # 复用不初始化 ROS 的检测模块加载器与时钟


class Pose:  # 只模拟生产函数读写的 ROS 位姿字段
    def __init__(self):  # 每次构造独立可写消息
        self.header = SimpleNamespace(frame_id='', stamp=None)  # 保留来源帧与图像采集时刻
        self.pose = SimpleNamespace(position=SimpleNamespace(x=0., y=0., z=0.), orientation=SimpleNamespace(x=0., y=0., z=0., w=0.))  # 零默认姿态使缺失语义显式


def load_sender():  # 离线加载坐标发送节点，不依赖 ROS 节点构造
    modules = {}  # 仅替换导入所需接口
    definitions = {  # 后续只执行 publish_transformed_pose
        'rclpy': {'time': SimpleNamespace(Time=FakeTime)}, 'rclpy.node': {'Node': object}, 'rclpy.qos': {'qos_profile_sensor_data': None},  # ROS 基础接口及源时间计算
        'geometry_msgs.msg': {'PoseStamped': Pose}, 'sn_control_interfaces.msg': {'PlacingCommand': SimpleNamespace},  # 位姿和可写启动消息
        'std_srvs.srv': {'Trigger': object}, 'std_msgs.msg': {'Bool': object},  # 服务及状态类型
        'tf2_ros': {'Buffer': object, 'TransformListener': object, 'TransformException': RuntimeError},  # 不建立 TF 监听器
    }  # 完成导入接口声明
    for name, members in definitions.items():  # 将接口装入临时模块
        module = ModuleType(name)  # 使用完整导入名称
        module.__dict__.update(members)  # 注入最小接口
        modules[name] = module  # 退出测试后恢复原模块
    transforms = ModuleType('tf_transformations')  # 以独立 SciPy 旋转实现验证生产组合顺序
    def matrix(q):  # 构造真实四乘四齐次旋转
        result = np.eye(4)  # 平移部分为零
        result[:3, :3] = Rotation.from_quat(q).as_matrix()  # 由独立库求旋转矩阵
        return result  # 与发送节点接口相同
    transforms.quaternion_matrix = matrix  # 位置变换使用的函数
    transforms.quaternion_multiply = lambda a, b: (Rotation.from_quat(a) * Rotation.from_quat(b)).as_quat()  # 验证先后顺序
    modules['tf_transformations'] = transforms  # 不依赖已安装 ROS Python 路径
    path = Path(__file__).resolve().parents[1] / 'sn_hand_detect/hand_pose_send_node.py'  # 使用当前工作区源码
    spec = importlib.util.spec_from_file_location('palm_sender_under_test', path)  # 创建独立加载描述
    module = importlib.util.module_from_spec(spec)  # 准备模块全局对象
    with patch.dict(sys.modules, modules):  # 只在导入时替换依赖
        spec.loader.exec_module(module)  # 绑定实际生产函数
    return module  # 调用时不启动 ROS


class PalmGeometryTest(unittest.TestCase):  # 几何与无效深度回归
    def setUp(self):  # 每例创建独立虚拟相机
        module = load_detector()  # 与旧分辨率测试使用不同模块实例
        module.np, module.rs, module.R, module.PoseStamped = np, rs, Rotation, Pose  # 对几何执行使用真实数值库
        self.node = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)  # 避免加载视觉模型或 ROS 节点
        intrinsics = rs.intrinsics()  # 真实 RealSense 标定结构
        intrinsics.width, intrinsics.height = 640, 480  # 合成对齐 RGB-D 的原始尺寸
        intrinsics.fx = intrinsics.fy = 500.0  # 像素焦距
        intrinsics.ppx, intrinsics.ppy = 320., 240.  # 图像中心主点
        intrinsics.model, intrinsics.coeffs = rs.distortion.none, [0.] * 5  # 合成相机无畸变
        self.node.rs_intrinsics = intrinsics  # 反投影使用真实标定
        self.node.latest_depth_image = np.full((480, 640), 1000, dtype=np.uint16)  # 一米处的平面手掌
        self.node.depth_scale = .001  # 毫米转换为米
        self.node.tracking_point, self.node.optical_frame, self.node.camera_z_offset = 'palm', 'camera1_color_optical_frame', 0.  # 使用新的默认追踪点与相机帧
        self.messages = []  # 捕获实际生成的手部位姿
        self.node.right_hand_pose_pub = SimpleNamespace(publish=self.messages.append)  # 不创建真实 ROS 发布器
        self.node.left_hand_pose_pub = SimpleNamespace(publish=self.messages.append)  # 左右手采用相同几何流程
        self.landmarks = [SimpleNamespace(x=.5, y=.5) for unused in range(21)]  # 构造归一化手部关键点
        for index, xy in {0: (.5, .7), 5: (.42, .5), 9: (.5, .45), 17: (.58, .5)}.items():  # 掌部主要点布局
            self.landmarks[index] = SimpleNamespace(x=xy[0], y=xy[1])  # 不依赖神经网络输出

    def publish(self):  # 运行真实掌心与掌面计算
        wrist = self.node.deproject_landmark(self.landmarks[0], 640, 480)  # 与生产回调一致，先真实采样一次手腕，保留孔洞测试的覆盖
        return self.node.calculate_hand_pose(self.landmarks, wrist, (480, 640, 3), 'Right', 123)  # 后续复用测量，采集时刻使用可识别哨兵

    def test_palm_center_normal_and_camera1_metadata(self):  # 默认位置已从手腕改为手掌中心
        self.assertTrue(self.publish())  # 完整深度可用于跟踪
        msg = self.messages[-1]  # 读取生产代码输出
        self.assertEqual(msg.header.frame_id, 'camera1_color_optical_frame')  # 不再错误标记 camera2
        self.assertEqual(msg.header.stamp, 123)  # 保留原始采集时刻
        self.assertAlmostEqual(msg.pose.position.y, .036, places=5)  # 掌部点均值与手腕位置明显不同
        q = msg.pose.orientation  # 掌面方向为可选测量
        normal = Rotation.from_quat([q.x, q.y, q.z, q.w]).apply([0., 0., 1.])  # 独立检查第三轴
        self.assertLess(normal[2], -.99)  # 法线朝向当前观测相机一侧

    def test_median_depth_tolerates_center_hole(self):  # 深度中心孔洞不能直接变成零距离目标
        self.node.latest_depth_image[336, 320] = 0  # 手腕中心单像素缺深度
        self.assertTrue(self.publish())  # 五乘五有效邻域仍可恢复位置
        self.assertAlmostEqual(self.messages[-1].pose.position.z, 1.)  # 不被零值拉近

    def test_palm_reuses_measured_wrist_without_resampling_its_depth(self):  # 手腕测量无需再次做极线搜索
        sampled = []  # 记录掌心计算额外采样的关键点
        original = self.node.deproject_landmark  # 其他掌部点继续执行真实深度几何
        def sample(landmark, width, height):
            sampled.append(landmark)
            return original(landmark, width, height)
        self.node.deproject_landmark = sample  # 检查零号手腕点没有被重新采样
        cached_wrist = np.array([0., .3, 1.])  # 与当前深度图中的手腕不同，验证确实复用传入测量
        self.assertTrue(self.node.calculate_hand_pose(self.landmarks, cached_wrist, (480, 640, 3), 'Right', 123))
        self.assertEqual(sampled, [self.landmarks[i] for i in (5, 9, 17)])  # 只采食指、中指及小指掌指关节
        self.assertAlmostEqual(self.messages[-1].pose.position.y, .063, places=5)  # 掌心应包含缓存手腕，而非重新采样的值

    def test_missing_cached_wrist_keeps_three_point_palm_without_fake_normal(self):  # 缺手腕时三个掌部点仍可定位
        self.assertTrue(self.node.calculate_hand_pose(self.landmarks, None, (480, 640, 3), 'Right', 123))
        q = self.messages[-1].pose.orientation
        self.assertEqual((q.x, q.y, q.z, q.w), (0., 0., 0., 0.))  # 不重新查询手腕或伪造有效法线

    def test_too_few_valid_depth_points_rejects_palm(self):  # 不能用一两个掌部点臆造稳定手心
        self.node.latest_depth_image[:] = 0  # 所有掌部深度都不可用
        self.assertFalse(self.publish())  # 明确拒绝本帧
        self.assertEqual(self.messages, [])  # 不发布虚构位置或误稳定观测

    def test_missing_one_landmark_preserves_position_without_fake_normal(self):  # 法线不可用时继续位置跟踪并使用视线回退
        self.node.latest_depth_image[238:243, 266:271] = 0  # 清空食指关节五乘五深度邻域
        self.assertTrue(self.publish())  # 其余三个掌部点仍可近似中心
        q = self.messages[-1].pose.orientation  # 缺失法线必须显式标记
        self.assertEqual((q.x, q.y, q.z, q.w), (0., 0., 0., 0.))  # 不用单位四元数伪装可靠方向

    def test_world_transform_rotates_position_and_palm_direction(self):  # 掌面朝向必须与位置一起经过历史 TF
        sender = load_sender()  # 加载实际发送函数
        node = sender.HandPoseSendNode.__new__(sender.HandPoseSendNode)  # 不建立 ROS 接口
        messages = []  # 捕获 world 测量
        node.delivery_frame, node.world_pose_publisher = 'world', SimpleNamespace(publish=messages.append)  # 指定输出帧
        msg = Pose()  # 相机光学坐标中的测量
        msg.header.stamp, msg.header.frame_id = 77, 'camera1_color_optical_frame'  # 标记真实采集时间和来源
        msg.pose.position.x, msg.pose.position.y, msg.pose.position.z = 1., 2., 3.  # 相机中的三维点
        camera_q = Rotation.from_euler('y', 90, degrees=True).as_quat()  # 相机相对 world 绕 Y 旋转九十度
        palm_q = Rotation.from_euler('x', 90, degrees=True).as_quat()  # 掌面相对相机的旋转
        msg.pose.orientation.x, msg.pose.orientation.y, msg.pose.orientation.z, msg.pose.orientation.w = palm_q  # 组合必须遵守先后次序
        transform = SimpleNamespace(transform=SimpleNamespace(rotation=SimpleNamespace(x=camera_q[0], y=camera_q[1], z=camera_q[2], w=camera_q[3]), translation=SimpleNamespace(x=.1, y=.2, z=.3)))  # 合成历史 TF
        node.publish_transformed_pose(msg, transform)  # 实际生产变换
        result = messages[-1]  # 读取 world 结果
        self.assertTrue(np.allclose([result.pose.position.x, result.pose.position.y, result.pose.position.z], [3.1, 2.2, -.7]))  # 位置经过同一旋转和平移
        q = result.pose.orientation  # 输出旋转
        actual = Rotation.from_quat([q.x, q.y, q.z, q.w]).as_matrix()  # 独立转换为矩阵
        expected = (Rotation.from_quat(camera_q) * Rotation.from_quat(palm_q)).as_matrix()  # 正确的层级变换
        self.assertTrue(np.allclose(actual, expected))  # 不能丢失掌面朝向或颠倒乘法顺序
        self.assertEqual(result.header.stamp, 77)  # 不把旧图像时间伪装成当前时间
        msg.pose.orientation.x = msg.pose.orientation.y = msg.pose.orientation.z = msg.pose.orientation.w = 0.  # 再测试未知掌面方向
        node.publish_transformed_pose(msg, transform)  # 不得对零四元数调用归一化
        q = messages[-1].pose.orientation  # 缺失语义经过 TF 后仍应保留
        self.assertEqual((q.x, q.y, q.z, q.w), (0., 0., 0., 0.))  # 让下游安全选择视线回退


class DeliveryStartRequestTest(unittest.TestCase):  # 启动服务必须保持非阻塞并正确表达是否已有有效手部
    def setUp(self):  # 所有操作只写入测试内存
        module = load_sender()  # 使用真实发送节点方法
        self.node = module.HandPoseSendNode.__new__(module.HandPoseSendNode)  # 不建立 ROS 服务
        self.messages = []  # 捕获一次性启动请求
        self.node.placing_command_publisher_ = SimpleNamespace(publish=self.messages.append)  # 不向真实机器人发布
        self.node.publish_pending_pose = lambda: None  # 本组专注缓存有效性，不查询真实 TF
        self.node.latest_hand_pose = None  # 开始时没有检测到手
        self.node.pose_timeout = .5  # 与生产默认时效一致
        self.node.get_clock = lambda: SimpleNamespace(now=lambda: FakeTime(100_000_000_000))  # 固定当前 ROS 时间

    def test_no_hand_publishes_wait_request_with_empty_frame(self):  # 没手也先受理，不能以 world 零点冒充目标
        success, message = self.node.trigger_placing_command()  # 调用真实服务业务逻辑
        self.assertTrue(success)  # 已发布异步请求
        self.assertIn('wait for a fresh hand', message)  # 明确告知后续由控制器等待
        self.assertEqual(len(self.messages), 1)  # 一次请求只发布一次，不能每帧重开会话
        self.assertTrue(self.messages[0].trigger)  # 沿用原启动接口
        self.assertEqual(self.messages[0].target_pose.header.frame_id, '')  # 空来源帧不能通过实际运动位置检查

    def test_stale_or_future_cache_is_not_used_as_target(self):  # 陈旧和未来的缓存等同尚无可用手
        for ns in (99_000_000_000, 101_000_000_000):  # 相对当前时间分别过期与来自未来
            msg = Pose()  # 缓存一条带 world 帧的位置
            msg.header.frame_id, msg.header.stamp = 'world', FakeTime(ns)  # 仅源时间不合法
            self.node.latest_hand_pose = msg  # 触发时必须重新检查时效
            success, unused = self.node.trigger_placing_command()  # 不立即失败，而是请求等待新帧
            self.assertTrue(success)  # 等待请求已发布
            self.assertEqual(self.messages[-1].target_pose.header.frame_id, '')  # 不使用失效缓存作为运动依据

    def test_fresh_cache_preserves_original_start_pose(self):  # 已有新鲜测量时保持原立即启动路径
        msg = Pose()  # 准备有效手部缓存
        msg.header.frame_id, msg.header.stamp = 'world', FakeTime(100_000_000_000)  # 新鲜世界坐标样本
        self.node.latest_hand_pose = msg  # 发送器不必额外等待
        success, message = self.node.trigger_placing_command()  # 发布普通启动请求
        self.assertTrue(success)  # 只表示已发布，最终结果仍看状态话题
        self.assertIs(self.messages[-1].target_pose, msg)  # 保留原位置、方向与采集时间
        self.assertIn('Tracking delivery start published', message)  # 响应没有误报为等待中


if __name__ == '__main__':  # 支持直接运行几何测试
    unittest.main()  # 不初始化 ROS 或视觉硬件
