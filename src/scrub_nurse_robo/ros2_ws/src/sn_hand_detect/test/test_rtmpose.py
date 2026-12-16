"""Offline RTMPose decoding, handedness, and measured partial palm depth."""

from collections import Counter
import threading
from types import SimpleNamespace as NS

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from test_hand_camera_resolution import load_detector
from test_palm_geometry import Pose
from test_rgbd_pipeline import extrinsics, info
from sn_hand_detect.rgbd import DepthSampler
from sn_hand_detect.rtmpose import RTMPose, RTMPoseThresholds, _HandSide, _Session


def test_decode_keeps_offscreen_coordinates_and_undoes_padding():
    model = RTMPose.__new__(RTMPose)
    model.thresholds = RTMPoseThresholds()
    model.mean, model.std = 0., 1.
    model.detector = lambda x: [np.array([[[0, 10, 100, 110, .9], [0, 0, 20, 20, .1]]])]
    x = np.zeros((1, 21, 512))
    y = np.zeros_like(x)
    x[0, :, 256] = .8
    x[0, 0, 0] = 1.
    y[0, :, 256] = .6
    model.pose = lambda image: (x, y)
    model.classify = lambda image, points: 'Left'
    result = model.detect(np.zeros((360, 640, 3), np.uint8))
    hand, = result.hand_landmarks
    assert hand[0].x == pytest.approx(-25 / 640)
    assert hand[9].x == pytest.approx(100 / 640)
    assert hand[9].y == pytest.approx(120 / 360)
    assert hand[9].score == pytest.approx(.6)
    assert result.handedness[0][0].category_name == 'Left'
    assert not result.hand_world_landmarks


@pytest.mark.parametrize('name,value', [
    ('min_detection_score', -.01), ('min_detection_score', np.nan),
    ('min_presence_score', 1.01), ('min_presence_score', np.inf),
    ('min_handedness_score', .49), ('min_handedness_score', 1.1),
])
def test_invalid_thresholds_report_parameter_name(name, value):
    with pytest.raises(ValueError, match='rtmpose_' + name):
        RTMPoseThresholds(**{name: value})


def test_detection_threshold_includes_boundary():
    model = RTMPose.__new__(RTMPose)
    model.mean, model.std = 0., 1.
    model.detector = lambda x: [np.array([[[0, 0, 10, 10, .3], [0, 0, 20, 20, .7]]])]
    frame = np.zeros((320, 320, 3), np.uint8)
    model.thresholds = RTMPoseThresholds()
    assert len(model._boxes(frame)) == 2
    model.thresholds = RTMPoseThresholds(min_detection_score=.7)
    np.testing.assert_array_equal(model._boxes(frame), [[0, 0, 20, 20]])


@pytest.mark.parametrize('presence,right,label,overrides', [
    (.95, .96, 'Right', {}), (.95, .02, 'Left', {}), (.9, .51, None, {}),
    (.1, .99, None, {}), (.98, np.nan, None, {}),
    (.6, .6, 'Right', {}), (.6, .4, 'Left', {}),
    (.7, .99, None, dict(min_presence_score=.8)),
    (.5, .99, 'Right', dict(min_presence_score=.5)),
    (.95, .75, 'Right', dict(min_handedness_score=.75)),
    (.95, .25, 'Left', dict(min_handedness_score=.75)),
    (.95, .7, None, dict(min_handedness_score=.75)),
    (.95, .3, None, dict(min_handedness_score=.75)),
    (.95, .5, None, dict(min_handedness_score=.5)),
])
def test_side_requires_presence_and_unambiguous_class(presence, right, label, overrides):
    classifier = _HandSide.__new__(_HandSide)
    classifier.thresholds = RTMPoseThresholds(**overrides)
    classifier.input, classifier.presence, classifier.right = 0, 1, 2
    classifier.net = NS(set_tensor=lambda i, x: None, invoke=lambda: None,
                        get_tensor=lambda i: np.array([[presence if i == 1 else right]]))
    points = np.full((21, 2), 50.)
    points[0, 1] = 90.
    assert classifier(np.zeros((100, 100, 3), np.uint8), points) == label


def test_distinct_same_side_candidates_do_not_switch_delivery_target():
    model = RTMPose.__new__(RTMPose)
    model._boxes = lambda frame: np.array([[0, 0, 20, 20], [50, 50, 80, 80]])
    model._keypoints = lambda frame, box: (np.full((21, 2), box[0]), np.ones(21))
    model.classify = lambda image, points: 'Right'
    assert not model.detect(np.zeros((100, 100, 3), np.uint8)).hand_landmarks


def test_gpu_request_refuses_cpu_fallback(tmp_path):
    ort = NS(SessionOptions=NS, InferenceSession=lambda *args, **kw:
             NS(get_providers=lambda: ['CPUExecutionProvider']))
    with pytest.raises(RuntimeError, match='CUDAExecutionProvider'):
        _Session(ort, tmp_path / 'pose.onnx', 'CUDAExecutionProvider')


@pytest.fixture
def rig():
    module = load_detector()
    module.np, module.R, module.PoseStamped = np, Rotation, Pose
    node = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)
    node._condition, node._stats = threading.Condition(), Counter()
    node.hand_backend, node.tracking_point = 'rtmpose_m', 'palm'
    node.partial_hand_enabled = True
    node.optical_frame, node.camera_z_offset = 'camera1_color_optical_frame', 0.
    messages = []
    node.right_hand_pose_pub = NS(publish=messages.append)
    points = [NS(x=-1., y=-1., score=.9) for _ in range(21)]
    for i, (x, y) in {0: (320, 490), 5: (300, 440), 9: (320, 435), 17: (340, 440),
                      13: (331, 438), 6: (300, 420), 10: (320, 415), 18: (340, 420),
                      8: (300, 390), 12: (320, 385), 20: (340, 390)}.items():
        points[i] = NS(x=x / 640, y=y / 480, score=.9)
    depth = np.zeros((480, 640), np.uint16)
    node._sampler = DepthSampler(depth, .001, info())

    def set_depth(index, mm):
        x, y = round(points[index].x * 640), round(points[index].y * 480)
        depth[y-2:y+3, x-2:x+3] = mm

    def publish():
        wrist = node.deproject_landmark(points[0], 640, 480)
        return node.calculate_hand_pose(points, wrist, (480, 640, 3), 'Right', 123)

    return NS(node=node, messages=messages, points=points, depth=depth,
              publish=publish, set_depth=set_depth)


@pytest.mark.parametrize('raw', [True, False])
@pytest.mark.parametrize('ids', [(5, 9, 17), (6, 10, 18), (8, 12, 20)])
def test_visible_joints_set_depth_without_changing_palm_ray(rig, raw, ids):
    if raw:
        rig.node._sampler = DepthSampler(rig.depth, .001, info(), info(),
                                         extrinsics(translation=(0., 0., 0.)))
    for i in ids:
        rig.set_depth(i, 800)
    rig.depth[-3:, :] = 1800  # An off-screen wrist must never sample the edge.
    rig.set_depth(13, 1700)
    assert rig.publish()
    msg, = rig.messages
    assert msg.header.stamp == 123
    assert msg.pose.position.z == pytest.approx(.8)
    assert msg.pose.position.y == pytest.approx((451.25 - 240) * .8 / 500)
    assert msg.pose.orientation.w == 0.
    assert rig.node._stats['rtmpose_visible_depth'] == 1
    rig.depth[:] = 0
    assert not rig.publish()
    assert len(rig.messages) == 1


def test_complete_palm_and_partial_switch(rig):
    rig.node.partial_hand_enabled = False
    rig.depth[:] = 800
    assert not rig.publish()
    rig.points[0].y = 475 / 480
    assert rig.publish()
    assert rig.node._stats['rtmpose_visible_depth'] == 0
    assert rig.messages[0].pose.position.z == pytest.approx(.8)


@pytest.mark.parametrize('reason', ['low_score', 'outside', 'inconsistent', 'duplicate'])
def test_unreliable_support_rejects_frame(rig, reason):
    for i in (5, 9, 17):
        rig.set_depth(i, 800)
    if reason == 'low_score':
        rig.points[9].score = .05
    elif reason == 'outside':
        rig.points[0].y = 2.
    elif reason == 'inconsistent':
        rig.set_depth(17, 1800)
    else:
        rig.points[9] = rig.points[5]
    assert not rig.publish()
    assert not rig.messages


def test_partial_depth_thresholds_follow_detector_parameters(rig):
    for index in (5, 9, 17):
        rig.set_depth(index, 800)
    rig.points[5].score = .18
    assert rig.publish()
    rig.node.rtmpose_min_keypoint_score = .2
    assert not rig.publish()
    rig.node.rtmpose_min_keypoint_score = .15
    rig.node.rtmpose_min_depth_points = 4
    assert not rig.publish()
    rig.set_depth(13, 830)
    assert rig.publish()
    rig.node.rtmpose_depth_tolerance_m = .02
    assert not rig.publish()
    rig.set_depth(13, 810)
    assert rig.publish()
