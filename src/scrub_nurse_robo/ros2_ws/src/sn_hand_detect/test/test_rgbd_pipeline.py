"""用合成相机和可控线程验证 RGB-D 几何与收帧，不连接硬件。"""

from collections import Counter, deque
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pyrealsense2 as rs
import pytest
from scipy.spatial.transform import Rotation

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sn_hand_detect.rgbd import DepthSampler
from test_hand_camera_resolution import load_detector, FakeTime


def info(width=640, height=480, fx=500., frame='camera1_color_optical_frame'):
    return NS(width=width, height=height, k=[fx, 0., width/2, 0., fx, height/2, 0., 0., 1.],
              d=[0.] * 5, distortion_model='plumb_bob', header=NS(frame_id=frame))


def extrinsics(rotation=np.eye(3), translation=(.04, 0., 0.)):
    return NS(rotation=rotation.flatten(order='F').tolist(), translation=list(translation))


@pytest.mark.parametrize('width,height,fx', [(1280, 720, 1000.), (1920, 1080, 1500.)])
@pytest.mark.parametrize('point', [(.04, 0., 1.), (.124, .08, 1.), (.04, -.16, 1.), (-.12, .12, 1.)])
def test_raw_depth_uses_calibration_with_different_image_sizes(width, height, fx, point):
    depth = np.full((480, 640), 1000, np.uint16)  # 一米处的平面
    sampler = DepthSampler(depth, .001, info(width, height, fx), info(), extrinsics())  # 彩色变为全高清时保持同一原始深度图
    pixel = (width/2 + fx*point[0], height/2 + fx*point[1])  # 横向、纵向及非中心的同一空间射线
    assert np.allclose(sampler.point(pixel), point, atol=.002)  # 分辨率改变不能让已有有效三维点消失


@pytest.mark.parametrize('width,height,fx', [(1280, 720, 1000.), (1920, 1080, 1500.)])
def test_resolution_scaling_does_not_accept_reprojection_outliers(width, height, fx):
    depth = np.zeros((480, 640), np.uint16)  # 除偏离查询射线的三个像素外均为孔洞
    depth[239:242, 322] = 1000  # 候选与查询射线相差四个参考彩色像素，必须仍被拒绝
    sampler = DepthSampler(depth, .001, info(width, height, fx), info(), extrinsics())
    assert sampler.point((width/2 + fx*.04, height/2)) is None  # 不能错误地按彩色与深度尺寸比过度放宽容差


def test_lower_resolution_keeps_existing_pixel_tolerance():
    depth = np.zeros((480, 640), np.uint16)  # 构造原低分辨率容差内的三个有效候选
    depth[239:242, 322] = 1000  # 与查询相差两个原生像素，原有二点五像素容差应仍允许
    sampler = DepthSampler(depth, .001, info(), info(), extrinsics())
    assert np.allclose(sampler.point((340., 240.)), [.04, 0., 1.])  # 升分辨率适配不能反向收紧原低分辨率检测


def test_raw_rotated_camera_returns_color_z_not_depth_z():
    rotation = Rotation.from_euler('y', 8., degrees=True).as_matrix()  # 使用非平行相机检验变换方向
    translation = np.array([.04, .01, .03])
    yy, xx = np.indices((480, 640))
    rays = np.stack(((xx-320)/500., (yy-240)/500., np.ones_like(xx)), axis=-1)
    depth = ((1.-translation[2]) / (rays @ rotation[2])).astype(np.float32)  # 彩色 Z=1 的倾斜深度平面
    sampler = DepthSampler(depth, 1., info(1280, 720, 1000.), info(), extrinsics(rotation, translation))
    assert np.allclose(sampler.point((700., 350.)), [.06, -.01, 1.], atol=.003)


def test_raw_holes_and_missing_calibration_do_not_invent_position():
    depth = np.zeros((480, 640), np.uint16)
    with pytest.raises(ValueError):
        DepthSampler(depth, .001, info(), info(), None)
    sampler = DepthSampler(depth, .001, info(), info(), extrinsics())
    assert sampler.point((320., 240.)) is None
    assert sampler.point((-1., 240.)) is None


@pytest.mark.parametrize('width,height,fx', [(640, 480, 500.), (1280, 720, 1000.), (1920, 1080, 1500.)])
def test_raw_depth_edge_does_not_average_hand_with_background(width, height, fx):
    depth = np.full((480, 640), 2000, np.uint16)
    depth[:, :320] = 500  # 近处目标与背景有明显深度跳变
    sampler = DepthSampler(depth, .001, info(width, height, fx), info(), extrinsics())  # 三种彩色尺寸共用原始深度边缘
    point = sampler.point((width/2 + fx*.02, height/2))  # 用相同射线比较升分辨率前后的深度层选择
    assert point is not None
    assert min(abs(point[2] - .5), abs(point[2] - 2.)) < .01  # 不得输出两层平均得到的悬空目标


def test_aligned_depth_median_and_units():
    depth = np.ones((480, 640), np.float32)
    depth[240, 320] = np.nan  # 孔洞不应覆盖有效邻域
    assert np.allclose(DepthSampler(depth, 1., info()).point((320., 240.)), [0., 0., 1.])
    with pytest.raises(ValueError):
        DepthSampler(depth, 1., info(1280, 720))  # 对齐模式仍严格要求尺寸匹配


def bare_node():
    module = load_detector()
    module.np, module.cv2, module.rs = np, cv2, rs  # 数值部分使用真实库
    node = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)
    node._condition, node._stats, node._depths = threading.Condition(), Counter(), deque(maxlen=12)
    node._pending = node._color_info = node._depth_info = node._extrinsics = None
    node._closing, node.use_aligned_depth = False, True
    node.optical_frame, node.depth_max_skew = 'camera1_color_optical_frame', .1
    node.rs_intrinsics = node.camera_info_signature = None
    node.bridge = NS(imgmsg_to_cv2=lambda msg, **kw: msg.data)
    node.right_visible_pub = NS(publish=lambda msg: None)
    node.get_logger = lambda: NS(info=lambda *a, **kw: None, warning=lambda *a, **kw: None, error=lambda *a, **kw: None)
    return node


def frame(stamp, value=1000):
    return NS(header=NS(stamp=NS(sec=stamp, nanosec=0), frame_id='camera1_color_optical_frame'),
              encoding='16UC1', data=np.full((480, 640), value, np.uint16))


def test_latest_color_and_nearest_depth_are_selected_once():
    node = bare_node()
    node.receive_color(frame(100))
    node.receive_color(frame(101))  # 忙时覆盖旧彩色帧
    node.receive_depth(frame(100))
    node.receive_depth(frame(102))
    node.receive_depth(frame(101))  # 即使到达乱序，也按采集时刻选最近帧
    pair = node.take_pair()
    assert pair[0].header.stamp.sec == pair[1].header.stamp.sec == 101
    assert node._pending is None and node._stats['replaced'] == 1
    for stamp in range(30):
        node.receive_depth(frame(stamp))
    assert len(node._depths) == 12  # 深度缓存不能无限积压


def test_receiving_continues_during_slow_inference_without_changing_snapshot():
    node = bare_node()
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    observed = []
    node.receive_info(info(), '_color_info')
    # 模拟转换用时间对象；线程测试不依赖 ROS 上下文。
    import types
    node.depth_callback = types.MethodType(lambda self, msg: (
        setattr(self, 'latest_depth_image', msg.data), setattr(self, 'depth_scale', .001)), node)
    def process(msg):
        if not observed:
            entered.set()
            release.wait(2.)  # 模拟推理阻塞
        observed.append((msg.header.stamp.sec, int(node.latest_depth_image[0, 0])))
        if len(observed) == 2:
            finished.set()
    node.color_callback = process
    node._worker = threading.Thread(target=node.process_frames, daemon=True)
    node._worker.start()
    try:
        node.receive_depth(frame(100, 1000))
        node.receive_color(frame(100))
        assert entered.wait(1.)
        node.receive_depth(frame(101, 2000))
        node.receive_color(frame(101))
        assert node._stats['rx_color'] == 2  # 推理阻塞时接收回调仍完成
        assert node.latest_depth_image[0, 0] == 1000  # 不会被新收到的深度偷偷覆盖
        release.set()
        assert finished.wait(1.)
        assert observed == [(100, 1000), (101, 2000)]
    finally:
        release.set()
        node.stop_worker()


def test_missing_depth_times_out_pair_wait_without_hanging():
    node = bare_node()
    node.receive_color(frame(100))
    started = time.monotonic()
    pair = node.take_pair()
    assert pair[1] is None and time.monotonic() - started < .2


def simulated_stream(monkeypatch, node, depth_offset_ns):
    """在 Condition.wait 中注入持续 30 Hz 输入，避免线程调度影响回归结果。"""
    clock = NS(now=0., next_frame=1, waits=0)
    monkeypatch.setitem(node.take_pair.__func__.__globals__, 'time', NS(monotonic=lambda: clock.now))

    def publish(index):
        stamp = 100_000_000_000 + round(index * 1e9 / 30)
        color = frame(100)
        color.header.stamp = NS(sec=stamp // 1_000_000_000, nanosec=stamp % 1_000_000_000)
        node.receive_color(color)
        if depth_offset_ns is not None:
            depth = frame(100)
            depth_stamp = stamp + depth_offset_ns
            depth.header.stamp = NS(sec=depth_stamp // 1_000_000_000, nanosec=depth_stamp % 1_000_000_000)
            node.receive_depth(depth)

    class Condition:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def notify(self):
            pass

        def wait(self, timeout):
            clock.waits += 1
            target = clock.now + timeout
            while clock.next_frame / 30 <= target:
                clock.now = clock.next_frame / 30
                publish(clock.next_frame)
                clock.next_frame += 1
            clock.now = target
            if clock.now > .25:
                node._closing = True  # 旧实现饥饿时结束模拟并让断言报告失败

    node._condition = Condition()
    publish(0)
    return clock, publish


@pytest.mark.parametrize('offset_ns', [-5_000_000, 5_000_000])
def test_continuous_30hz_with_small_depth_offset_is_not_starved(monkeypatch, offset_ns):
    node = bare_node()
    clock, publish = simulated_stream(monkeypatch, node, offset_ns)
    for index in range(30):
        clock.now = index / 30
        if index:
            publish(index)
        pair = node.take_pair()
        assert pair is not None
        assert node.stamp_ns(pair[1]) - node.stamp_ns(pair[0]) == offset_ns
        assert clock.waits == 0  # 早或晚五毫秒均满足同步容差，无需等待未来帧
    assert node._stats['rx_color'] == 30
    assert node._stats['replaced'] == 0


@pytest.mark.parametrize('offset_ns', [None, -200_000_000])
def test_continuous_color_cannot_extend_missing_or_mismatched_depth_deadline(monkeypatch, offset_ns):
    node = bare_node()
    clock, _ = simulated_stream(monkeypatch, node, offset_ns)
    pair = node.take_pair()
    assert pair is not None
    assert clock.now == pytest.approx(.04)  # 新彩色帧到达后也不能再次等待四十毫秒
    assert node.stamp_ns(pair[0]) == 100_033_333_333  # 超时仍拿最新彩色图
    assert node._stats['replaced'] == 1
    if offset_ns is None:
        assert pair[1] is None
    else:
        assert abs(node.stamp_ns(pair[1]) - node.stamp_ns(pair[0])) > node.depth_max_skew * 1e9
