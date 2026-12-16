"""Check delegate selection and resource lifetime without a camera or GPU."""

from concurrent.futures import Future
from enum import Enum
import threading
from types import SimpleNamespace as NS

import pytest

from test_hand_camera_resolution import load_detector


class Delegate(Enum):
    CPU = 0
    GPU = 1


def make_worker(device, create):
    module = load_detector()
    module.python.BaseOptions = lambda **kwargs: NS(**kwargs)
    module.python.BaseOptions.Delegate = Delegate
    module.vision.HandLandmarkerOptions = NS
    module.vision.RunningMode = NS(VIDEO='video')
    module.vision.HandLandmarker = NS(create_from_options=create)
    worker = module.RealSenseHandTrackerNode.__new__(module.RealSenseHandTrackerNode)
    worker.hand_inference_device = device
    return worker


@pytest.mark.parametrize('device', ['gpu', 'cpu'])
def test_delegate_and_worker_thread_lifetime(device):
    ready = Future()
    events = []

    def record(event):
        events.append((event, threading.get_ident()))

    def create(options):
        record('create')
        assert options.base_options.delegate is Delegate[device.upper()]
        assert options.base_options.model_asset_path.endswith('/models/hand_landmarker.task')
        assert options.running_mode == 'video' and options.num_hands == 2
        return NS(close=lambda: record('close'))

    worker = make_worker(device, create)
    worker.process_frames = lambda: record('infer')
    thread = threading.Thread(target=worker.run_inference, args=(ready,))
    thread.start()
    ready.result(timeout=2.)
    thread.join(timeout=2.)
    assert events == [(event, thread.ident) for event in ('create', 'infer', 'close')]


def test_gpu_startup_failure_is_reported_without_silent_cpu_fallback():
    def fail(options):
        assert options.base_options.delegate is Delegate.GPU
        raise RuntimeError('GPU unavailable')

    worker = make_worker('gpu', fail)
    ready = Future()
    worker.run_inference(ready)
    with pytest.raises(RuntimeError, match='GPU unavailable'):
        ready.result(timeout=1.)
