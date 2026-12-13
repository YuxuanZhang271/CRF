"""部分手部关键点的几何与实际发布路径测试，不连接相机或机器人。"""

from collections import Counter  # 捕获补全成功和失败诊断
from pathlib import Path  # 从当前工作区导入几何模块
from types import SimpleNamespace as NS  # 构造独立的模型关键点
import sys  # 让离线测试使用源码包
import threading  # 复用节点的轻量计数锁

import numpy as np  # 使用真实三维几何
import pytest  # 覆盖多种可见点组合
from scipy.spatial.transform import Rotation  # 独立构造已知相机姿态

from test_hand_camera_resolution import load_detector  # 不初始化 ROS 或神经网络
from test_palm_geometry import Pose  # 捕获生产节点真正发布的消息

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 定位源码中的新几何模块
from sn_hand_detect.palm_pose import PALM_CENTER, PALM_SAMPLES, estimate_partial_palm, palm_rotation, translate_palm_reference


def hand_model():
    points = np.zeros((21, 3))  # 当前帧的相对手形，单位米
    for index, point in {
        0: (0., -.05, 0.), 1: (-.035, -.035, .01), 2: (-.05, -.015, .005),
        5: (-.035, .02, 0.), 9: (-.01, .025, .003), 13: (.015, .02, 0.), 17: (.04, .01, -.002),
        6: (-.035, .055, -.005), 10: (-.01, .065, -.007), 14: (.015, .06, -.005), 18: (.04, .045, -.003),
    }.items():
        points[index] = point  # 包含掌部和近端指关节，不需要指尖
    return points  # 返回可独立变换的模型


def landmarks(points):
    return [NS(x=p[0], y=p[1], z=p[2]) for p in points]  # 使用 MediaPipe 的字段接口


@pytest.mark.parametrize('visible', [(5, 9, 17), (5, 6, 10), (6, 10, 18), (5, 9, 13, 17, 6, 10)])
@pytest.mark.parametrize('scale', [.75, 1.2])
def test_missing_wrist_preserves_palm_origin_and_frame(visible, scale):
    model = hand_model()  # 即使模型保留预测腕部，腕部也没有实测深度
    rotation = Rotation.from_euler('xyz', [.3, -.4, .7]).as_matrix()  # 与模型坐标不同的真实相机姿态
    actual = scale * model @ rotation.T + [.03, -.04, .8]  # 独立的已知米制观测
    result = estimate_partial_palm(landmarks(model), {i: actual[i] for i in visible})  # 没有零号腕部测量
    assert result is not None  # 指根或近端关节能支持配准
    position, frame, count = result  # 输出仍在彩色光学系中
    expected_palm = actual[list(PALM_CENTER)]  # 完整可见时同一个四点掌心定义
    assert np.allclose(position, expected_palm.mean(axis=0), atol=1e-10)  # 不能改成可见点均值而造成目标跳变
    assert np.allclose(frame, palm_rotation(expected_palm, position), atol=1e-10)  # 缺腕部时仍能恢复一致的掌面坐标系
    assert 3 <= count <= len(visible)  # 可优先使用稳定掌部，每个支持点都必须来自本帧实测深度


def test_background_depth_outlier_is_excluded():
    model = hand_model()  # 已知当前帧手形
    actual = model + [0., 0., .9]  # 相机前方九十厘米
    measured = {i: actual[i].copy() for i in PALM_SAMPLES if i != 0}  # 腕部出画，其他点均可见
    measured[6] += [.1, -.2, .7]  # 一个点错误地采到了远处背景
    position, frame, count = estimate_partial_palm(landmarks(model), measured)  # 应用真实一致性检查
    assert np.allclose(position, actual[list(PALM_CENTER)].mean(axis=0))  # 背景不能拖远追踪目标
    assert count >= 3 and frame is not None  # 掌部优先，异常手指深度不应否决可靠掌心


def test_reliable_palm_is_not_outvoted_by_bent_or_background_fingers():
    model = hand_model()  # 同帧的掌部模型仍然可靠
    actual = model + [.02, -.01, .8]
    measured = {i: actual[i].copy() for i in PALM_SAMPLES if i != 0}
    for i in (1, 2, 6, 10, 14, 18):
        measured[i] += [0., .12, .35]  # 大多数非掌部采样点不一致，旧规则会让它们压过掌部
    position, _, count = estimate_partial_palm(landmarks(model), measured)
    assert np.allclose(position, actual[list(PALM_CENTER)].mean(axis=0))  # 四个真实指根应优先决定目标
    assert count == 4


def test_position_fallback_requires_new_consistent_depth_and_keeps_origin():
    model = hand_model() + [0., 0., .8]
    position = model[list(PALM_CENTER)].mean(axis=0)
    previous = {i: model[i] for i in (0, 5, 9, 13, 17)}
    current = {i: model[i]+[.01, -.02, .005] for i in (5, 9, 13, 17)}  # 腕部消失但仍有新深度
    output, orientation, _ = translate_palm_reference(position, previous, current)
    assert np.allclose(output, position+[.01, -.02, .005])  # 不把原点切换成四个指根的均值
    assert orientation is None  # 不用平移假设伪造新的手掌朝向
    assert translate_palm_reference(position, previous, {}) is None  # 没有当前深度不能重复发布旧测量
    assert translate_palm_reference(position, previous, {i:p+[0.,0.,.3] for i,p in current.items()}) is None  # 拒绝大的深度层跳变


def test_insufficient_or_collinear_depth_does_not_invent_pose():
    model = hand_model()  # 三维模型存在不等于有三维观测
    assert estimate_partial_palm(landmarks(model), {}) is None  # 零个有效深度
    assert estimate_partial_palm(landmarks(model), {5: model[5]+[0., 0., 1.], 9: model[9]+[0., 0., 1.]}) is None  # 两点不足
    for i in (5, 9, 13, 17):
        model[i] = [.01*i, 0., 0.]  # 四个点严格共线
    assert estimate_partial_palm(landmarks(model), {i: model[i]+[0., 0., 1.] for i in (5, 9, 13, 17)}) is None  # 点多也不能替代非退化几何


def test_invalid_scale_model_and_distant_extrapolation_are_rejected():
    model = hand_model()  # 正常参考手形
    measured = {i: model[i]+[0., 0., .9] for i in (5, 6, 10, 14)}  # 合格的部分观测
    assert estimate_partial_palm(None, measured) is None  # 没有模型不能凭空推测缺失掌心
    assert estimate_partial_palm(landmarks(model), {i: 4.*model[i]+[0., 0., .9] for i in measured}) is None  # 尺度严重失配
    model[0] = [0., -2., 0.]  # 模型预测的缺失腕部严重错误
    assert estimate_partial_palm(landmarks(model), measured) is None  # 不外推远离可见手部的追踪点


def test_partial_publish_uses_other_joints_when_only_one_original_palm_point_remains():
    module = load_detector()  # 加载实际生产检测节点
    module.np, module.R, module.PoseStamped = np, Rotation, Pose  # 只替换 ROS 消息，使用真实几何库
    node = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)  # 不启动 ROS
    node.tracking_point, node.optical_frame, node.camera_z_offset = 'palm', 'camera1_color_optical_frame', 0.
    node._condition, node._stats = threading.Condition(), Counter()  # 捕获真实补全诊断
    node.partial_hand_enabled, node.partial_hand_max_fit_error = True, .015  # 使用生产默认配置
    model = hand_model()  # 合成当帧模型与少量可见点
    actual = model + [.02, -.01, .8]  # 已知真实相机坐标
    normalized = [NS(x=.5, y=.5) for _ in range(21)]  # 二维关键点以对象身份对应
    visible = (5, 6, 10)  # 腕部、中指根和小指根都没有实测深度
    measured = {id(normalized[i]): actual[i] for i in visible}  # 其余点的采样返回 None
    node.deproject_landmark = lambda point, width, height: measured.get(id(point))  # 模拟实测深度缺失
    messages = []  # 捕获输出，不向机器人发送
    node.right_hand_pose_pub = node.left_hand_pose_pub = NS(publish=messages.append)
    assert node.calculate_hand_pose(normalized, None, (480, 640, 3), 'Right', 123, landmarks(model))  # 不能被旧“三个掌部点”门槛提前拒绝
    msg = messages[-1]  # 检查真实发布内容
    assert np.allclose([msg.pose.position.x, msg.pose.position.y, msg.pose.position.z], actual[list(PALM_CENTER)].mean(axis=0))
    assert msg.header.frame_id == 'camera1_color_optical_frame' and msg.header.stamp == 123  # 保留真实来源和采集时刻
    assert node._stats['partial_palm'] == 1  # 可在实机日志看到此分支生效
    measured.clear()  # 模型仍有全套预测，但所有实测深度都丢失
    assert not node.calculate_hand_pose(normalized, None, (480, 640, 3), 'Right', 124, landmarks(model))  # 不延用上一帧目标
    assert len(messages) == 1 and node._stats['partial_palm_rejected'] == 1  # 无效帧不发布新鲜假测量


def test_short_translation_fallback_does_not_extend_reference_age_or_cross_hands():
    module = load_detector()
    module.np, module.R, module.PoseStamped = np, Rotation, Pose  # 使用实际位姿计算
    node = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)
    node.tracking_point, node.optical_frame, node.camera_z_offset = 'palm', 'camera1_color_optical_frame', 0.
    node._condition, node._stats = threading.Condition(), Counter()
    node.partial_hand_enabled, node.partial_hand_max_fit_error, node.partial_hand_reference_timeout = True, .015, .5
    node._palm_references = {}
    model = hand_model()
    actual = model + [.02, -.01, .8]
    normalized = [NS(x=.5, y=.5) for _ in range(21)]
    measured = {id(normalized[i]): actual[i].copy() for i in (0, 5, 9, 13, 17)}  # 完整掌部建立可信模板
    node.deproject_landmark = lambda point, width, height: measured.get(id(point))
    messages = []
    node.right_hand_pose_pub = node.left_hand_pose_pub = NS(publish=messages.append)
    assert node.calculate_hand_pose(normalized, measured[id(normalized[0])], (480, 640, 3), 'Right', NS(sec=100, nanosec=0), landmarks(model))
    measured.pop(id(normalized[0]))  # 腕部离开画面
    for key in measured:
        measured[key] += [.01, 0., 0.]  # 剩余点仍有真实且一致的新位移
    model[0] = np.nan  # 当前帧模型不可靠，迫使实际代码使用短时位置回退
    assert node.calculate_hand_pose(normalized, None, (480, 640, 3), 'Right', NS(sec=100, nanosec=100_000_000), landmarks(model))
    assert node._stats['partial_palm_translation'] == 1 and node._palm_references['right'][0] == 100_000_000_000  # 回退不刷新原模板时刻
    assert messages[-1].pose.position.x == pytest.approx(messages[0].pose.position.x+.01)
    assert messages[-1].pose.orientation.w == 0.  # 只确认位置，不伪造朝向
    assert not node.calculate_hand_pose(normalized, None, (480, 640, 3), 'Left', NS(sec=100, nanosec=200_000_000), landmarks(model))  # 不能借用右手参考
    assert not node.calculate_hand_pose(normalized, None, (480, 640, 3), 'Right', NS(sec=100, nanosec=700_000_000), landmarks(model))  # 超过半秒后停止回退
    assert len(messages) == 2  # 拒绝帧没有伪造新鲜测量


@pytest.mark.parametrize('point', [None, NS(x=-.01, y=.5), NS(x=1., y=.5), NS(x=.5, y=1.1), NS(x=np.nan, y=.5)])
def test_outside_landmarks_are_not_clamped_to_edge_depth(point):
    module = load_detector()  # 执行真实边界检查
    node = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)  # 不建立相机连接
    sampled = []  # 无效点不应触发任何深度查找
    node._sampler = NS(point=lambda uv: sampled.append(uv))
    assert node.deproject_landmark(point, 640, 480) is None  # 屏外腕部必须当作缺失
    assert not sampled  # 不把边缘背景当成腕部深度
