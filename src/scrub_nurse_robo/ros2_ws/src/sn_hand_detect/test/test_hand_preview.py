"""Check preview notifications and idle event handling without opening a window."""

import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import test_hand_camera_resolution as resolution


@pytest.fixture
def preview(monkeypatch):
    case = resolution.HandCameraResolutionTest()
    case.setUp()
    node = case.node
    node._preview_ready = threading.Condition()
    node._preview = None
    node.get_parameter = lambda name: NS(value=True)
    node.camera_info_callback(case.info(640, 480))
    case.detection = NS(hand_landmarks=[], handedness=[])
    gui = Mock()
    monkeypatch.setattr(resolution.detector, 'cv2', gui)
    return case, gui


def test_frames_notify_preview_and_only_latest_is_drawn(preview, monkeypatch):
    case, gui = preview
    node = case.node
    ready = node._preview_ready
    notify = Mock(wraps=ready.notify)
    monkeypatch.setattr(ready, 'notify', notify)
    for _ in range(2):
        case.now = resolution.FakeTime(case.now.nanoseconds + 33_000_000)
        case.prepare_images(640, 480)
        node.color_callback(case.message())
    assert notify.call_count == 2
    monkeypatch.setattr(ready, 'wait', Mock(side_effect=AssertionError('Frame already available')))
    node.preview_once()
    gui.imshow.assert_called_once()
    assert gui.imshow.call_args.args[1] is case.frame
    gui.waitKey.assert_called_once_with(1)
    assert node._preview is None


@pytest.mark.parametrize('enabled', [True, False])
def test_idle_waits_for_input_without_redrawing(preview, enabled, monkeypatch):
    case, gui = preview
    node = case.node
    node.get_parameter = lambda name: NS(value=enabled)
    wait = Mock(wraps=node._preview_ready.wait)
    monkeypatch.setattr(node._preview_ready, 'wait', wait)
    node.preview_once()
    assert wait.called
    gui.imshow.assert_not_called()
    assert gui.waitKey.call_count == int(enabled)
