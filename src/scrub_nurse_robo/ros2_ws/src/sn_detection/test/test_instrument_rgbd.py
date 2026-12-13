"""离线执行生产回调，覆盖器具检测的两种深度模式，不加载 YOLO 或 ROS。"""

import ast
from pathlib import Path
import sys
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pyrealsense2 as rs
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'sn_hand_detect'))
from sn_hand_detect.rgbd import DepthSampler


def node_for(raw):
    path = Path(__file__).resolve().parents[1] / 'sn_detection/grasp_pose_detect_node.py'
    tree = ast.parse(path.read_text())  # 从生产文件抽取实际回调，避免依赖模型权重
    original = next(item for item in tree.body if isinstance(item, ast.ClassDef) and item.name == 'GraspingNode')
    methods = ['info_callback', 'image_callback', 'get_depth_at', 'pixel_to_camera_coordinates']
    subset = ast.Module(body=[ast.ClassDef(name='Callbacks', bases=[], keywords=[],
        body=[item for item in original.body if isinstance(item, ast.FunctionDef) and item.name in methods], decorator_list=[])], type_ignores=[])
    namespace = dict(np=np, cv2=cv2, rs=rs, DepthSampler=DepthSampler)
    exec(compile(ast.fix_missing_locations(subset), str(path), 'exec'), namespace)
    node = namespace['Callbacks']()
    node.use_aligned_depth = not raw
    node.depth_info = node.color_info = node.depth_extrinsics = node.depth_sampler = None
    node.intrinsics = node.info_signature = None
    node.bridge = NS(imgmsg_to_cv2=lambda msg, encoding: msg.data)
    node.get_parameter = lambda name: NS(value=False)  # 关闭预览时不需要 GUI
    node.get_logger = lambda: NS(info=lambda *a, **kw: None, warning=lambda *a, **kw: None, warn=lambda *a, **kw: None, error=lambda *a, **kw: None)
    return node


def calibration(width, height, fx, frame):
    return NS(width=width, height=height, k=[fx, 0., width/2, 0., fx, height/2, 0., 0., 1.],
              d=[0.] * 5, distortion_model='plumb_bob', header=NS(frame_id=frame))


@pytest.mark.parametrize('raw', [False, True])
@pytest.mark.parametrize('encoding,scale', [('16UC1', 1000), ('32FC1', 1.)])
@pytest.mark.parametrize('width,height,fx', [(1280, 720, 1000.), (1920, 1080, 1500.)])
def test_instrument_geometry_in_color_frame(raw, encoding, scale, width, height, fx):
    node = node_for(raw)
    color_frame, depth_frame = 'camera1_color_optical_frame', 'camera1_depth_optical_frame'
    node.info_callback(calibration(width, height, fx, color_frame))  # 两档彩色流使用各自对应的内参
    node.depth_info = calibration(640, 480, 500., depth_frame)
    node.depth_extrinsics = NS(rotation=np.eye(3).flatten(order='F'), translation=[.04, 0., 0.])
    color = NS(header=NS(frame_id=color_frame), data=np.zeros((height, width, 3), np.uint8))  # 原始彩色尺寸可高于深度尺寸
    depth = NS(header=NS(frame_id=depth_frame if raw else color_frame), encoding=encoding,
               data=np.full((480, 640) if raw else (height, width), scale, np.uint16 if encoding == '16UC1' else np.float32))  # 已对齐模式才与彩色同尺寸
    node.image_callback(color, depth)
    assert np.allclose(node.pixel_to_camera_coordinates((width/2 + .04*fx, height/2)), [.04, 0., 1.], atol=.002)  # 同一空间点不能随彩色分辨率而移动


def test_raw_missing_extrinsics_clears_old_target_images():
    node = node_for(True)
    node.info_callback(calibration(1280, 720, 1000., 'camera1_color_optical_frame'))
    node.depth_info = calibration(640, 480, 500., 'camera1_depth_optical_frame')
    node.latest_color_img = object()  # 已有旧缓存也不得继续抓取
    color = NS(header=NS(frame_id='camera1_color_optical_frame'), data=np.zeros((720, 1280, 3), np.uint8))
    depth = NS(header=NS(frame_id='camera1_depth_optical_frame'), encoding='16UC1', data=np.ones((480, 640), np.uint16))
    node.image_callback(color, depth)
    assert node.latest_color_img is node.latest_depth_img is node.depth_sampler is None


def test_calibration_recovers_after_wrong_frame():
    node = node_for(False)
    correct = calibration(1280, 720, 1000., 'camera1_color_optical_frame')
    node.info_callback(correct)
    node.info_callback(calibration(1280, 720, 1000., 'camera2_color_optical_frame'))
    assert node.intrinsics is node.latest_color_img is None
    node.info_callback(correct)
    assert node.intrinsics is not None
