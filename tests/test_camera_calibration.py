"""Hardware-free geometry, capture, and stream-revision regression checks."""

import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from scope.calibrate.calib import object_points, solve, calibrate, main as calibrate_main
from scope.calibrate.record import record, main as record_main
from scope.camera import CameraFeed
from scope.intrinsics import Intrinsics
from scope.yolo import Detection
from utilities.runtime.tasks import TaskState
from utilities.runtime.status import Recorder
from utilities.recording.server import RecordingArchive
from app import _Handler


class CameraCalibration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'intrinsics.json'
        self.matrix = np.array([[800., 0., 320.], [0., 810., 240.], [0., 0., 1.]])
        self.data = {'model': 'pinhole', 'image_size': [640, 480],
                     'camera_matrix': self.matrix.tolist(), 'dist_coeffs': [0.] * 5}
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data), encoding='utf-8')

    def test_recover_known_intrinsics_for_both_lens_models(self):
        points = object_points()
        self.assertEqual(points.shape, (88, 3))
        np.testing.assert_equal(points[-1], [500, 350, 0])
        rng = np.random.default_rng(4)
        for model in ('pinhole', 'fisheye'):
            with self.subTest(model=model):
                views = []
                distortion = np.array([-.12, .025, .001, -.001, 0.]) if model == 'pinhole' else np.array([-.08, .015, 0., 0.])
                for _ in range(22):
                    rotation = rng.uniform(-.4, .4, 3)
                    translation = np.array([-250., -175., rng.uniform(1100, 1600)])
                    if model == 'pinhole':
                        image, _ = cv2.projectPoints(points, rotation, translation, self.matrix, distortion)
                    else:
                        image, _ = cv2.fisheye.projectPoints(points.astype(float).reshape(-1, 1, 3),
                                                            rotation, translation, self.matrix, distortion)
                    views.append(image.astype(np.float32))
                rms, matrix, coefficients, errors = solve(views, (640, 480), model=model)
                self.assertLess(rms, .001)
                np.testing.assert_allclose(matrix, self.matrix, atol=.05)
                np.testing.assert_allclose(coefficients.reshape(-1), distortion, atol=.005)
                self.assertLess(max(errors), .001)

    def test_invalid_candidate_does_not_replace_existing_calibration(self):
        before = self.path.read_bytes()
        candidate = dict(self.data, dist_coeffs=[-.9, 0., 0., 0., 0.])
        with patch('scope.calibrate.calib.calibrate', return_value=candidate), \
                patch('sys.stderr'), self.assertRaises(SystemExit) as failure:
            calibrate_main([str(self.path.with_name('clip.avi')), '--output', str(self.path)])
        self.assertEqual(failure.exception.code, 1)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_record_cli_defaults(self):
        with patch('scope.calibrate.record.record') as capture:
            record_main([])
        self.assertEqual(capture.call_args.kwargs['delay'], 5)
        self.assertEqual(capture.call_args.kwargs['seconds'], 60)

    def test_maps_preserve_pixels_and_reject_wrong_resolution(self):
        intrinsics = Intrinsics(self.path)
        frame = np.random.default_rng(1).integers(0, 255, (480, 640, 3), dtype=np.uint8)
        np.testing.assert_array_equal(intrinsics.apply(frame), frame)
        maps = intrinsics._maps
        intrinsics.apply(frame)
        self.assertIs(maps, intrinsics._maps)
        with self.assertRaisesRegex(ValueError, 'Recalibrate'):
            intrinsics.apply(frame[:240])
        self.data['camera_matrix'][0][0] = -1
        self.save()
        with self.assertRaises(ValueError):
            Intrinsics(self.path)

    def test_toggle_invalidates_stream_and_observations(self):
        camera = CameraFeed(calibration_path=self.path)
        self.assertFalse(camera.status()['calibration_available'])
        camera._capture_size = (640, 480)
        camera._raw = camera._latest = camera._observation = camera._detections = object()
        state = camera.select_undistort(True)
        self.assertTrue(state['undistort_enabled'])
        self.assertEqual(state['revision'], 1)
        self.assertIsNone(camera.observation())
        self.assertIsNone(camera._raw)
        self.assertEqual(list(camera.frames(0)), [])
        self.assertEqual(camera.select_undistort(True)['revision'], 1)
        self.assertFalse(camera.select_undistort(False)['undistort_enabled'])
        with self.assertRaises(ValueError):
            camera.select_undistort(1)
        camera._capture_size = (320, 240)
        with self.assertRaises(ValueError):
            camera.select_undistort(True)

    def test_full_view_contains_original_boundary_for_both_models(self):
        width, height = 640, 480
        x, y = np.arange(width), np.arange(height)
        boundary = np.concatenate((np.c_[x, np.zeros(width)], np.c_[x, np.full(width, height - 1)],
                                   np.c_[np.zeros(height), y], np.c_[np.full(height, width - 1), y]))
        for model, coefficients in (('pinhole', [-.22, .03, .001, .0005, 0.]),
                                    ('fisheye', [-.02, .002, 0., 0.])):
            with self.subTest(model=model):
                self.data.update(model=model, dist_coeffs=coefficients,
                                 camera_matrix=[[400., 0., 320.], [0., 410., 240.], [0., 0., 1.]])
                self.save()
                intrinsics = Intrinsics(self.path)
                frame = np.full((height, width, 3), 120, np.uint8)
                corrected = intrinsics.apply(frame)
                ideal = intrinsics._ideal_points(boundary)
                self.assertTrue(np.any((ideal < 0) | (ideal > [width - 1, height - 1])))
                scale = intrinsics.output_matrix[0, 0] / intrinsics.matrix[0, 0]
                transformed = intrinsics.matrix[:2, 2] + scale * (ideal - intrinsics.matrix[:2, 2])
                self.assertTrue((transformed >= 1.99).all())
                self.assertTrue((transformed <= [width - 2.99, height - 2.99]).all())
                self.assertAlmostEqual(scale, intrinsics.output_matrix[1, 1] / intrinsics.matrix[1, 1])
                np.testing.assert_array_equal(intrinsics.output_matrix[:2, 2], intrinsics.matrix[:2, 2])
                self.assertEqual(corrected.shape, frame.shape)
                self.assertTrue(np.all(corrected[0] == 0))
                clean = corrected.copy()
                intrinsics.draw_grid(corrected)
                self.assertTrue(np.any(corrected != clean))
                self.assertLess(np.count_nonzero(np.any(corrected != clean, axis=2)), width * height // 3)
                self.assertLessEqual(np.max(np.abs(corrected.astype(int) - clean.astype(int))), 82)
                np.testing.assert_array_equal(frame, np.full_like(frame, 120))

    def test_correction_precedes_inference_but_recorded_raw_frame_stays_original(self):
        camera = CameraFeed(calibration_path=self.path)
        camera._capture_size = (640, 480)
        camera.select_undistort(True)
        original = np.full((480, 640, 3), 20, np.uint8)
        corrected = np.full_like(original, 200)
        camera._intrinsics = Mock()
        camera._intrinsics.apply.return_value = corrected
        camera._intrinsics.draw_grid.side_effect = lambda image: image.fill(150)
        capture = Mock()
        capture.read.return_value = (True, original)
        events = []

        def event(kind, data, **images):
            events.append((kind, data, images))
            camera._closed = True

        camera.recorder = SimpleNamespace(status=lambda: {'active': True}, event=event)
        camera._capture(capture)
        np.testing.assert_array_equal(camera._raw[-1], corrected)
        camera._intrinsics.draw_grid.assert_called_once()
        np.testing.assert_array_equal(corrected, np.full_like(corrected, 200))
        self.assertTrue(events[0][1]['undistort_enabled'])
        saved_raw = cv2.imdecode(np.frombuffer(events[0][2]['raw_jpeg'], np.uint8), cv2.IMREAD_COLOR)
        np.testing.assert_array_equal(saved_raw, original)

    def test_invalid_full_view_mapping_falls_back_to_original_stream(self):
        camera = CameraFeed(calibration_path=self.path)
        camera._capture_size = (640, 480)
        camera.select_undistort(True)
        camera._intrinsics = Mock()
        camera._intrinsics.apply.side_effect = ValueError('Cannot map the boundary')
        frame = np.full((480, 640, 3), 20, np.uint8)
        capture = Mock()
        capture.read.return_value = (True, frame)
        events = []

        def event(kind, data, **images):
            if kind == 'camera_frame':
                events.append(data)
                camera._closed = True

        camera.recorder = SimpleNamespace(status=lambda: {'active': False}, event=event)
        camera._capture(capture)
        self.assertIsNone(camera._error)
        self.assertFalse(camera.status()['undistort_enabled'])
        self.assertFalse(camera.status()['calibration_available'])
        self.assertIn('boundary', camera.status()['calibration_error'])
        self.assertFalse(events[0]['undistort_enabled'])
        np.testing.assert_array_equal(camera._raw[-1], frame)

    def test_api_guards_tracking_stop_and_stale_revisions(self):
        camera = CameraFeed(calibration_path=self.path)
        camera._capture_size = (640, 480)
        handler = object.__new__(_Handler)
        handler.path = '/api/camera/undistort'
        handler.server = SimpleNamespace(camera=camera, tasks=TaskState(), recorder=None,
            stopping=False, interrupting=False, node=SimpleNamespace(control_lock=threading.RLock(), flex=None))
        handler._json = Mock()
        for body in ({'enabled': True}, {'enabled': 1, 'revision': 0}):
            handler._control_command(body)
            self.assertEqual(handler._json.call_args.args[1], 400)
        handler.server.tasks.select(16)
        handler._control_command({'enabled': True, 'revision': 0})
        self.assertEqual(handler._json.call_args.args[1], 409)
        self.assertFalse(camera.status()['undistort_enabled'])
        handler.server.tasks.select(0)
        handler.server.interrupting = True
        handler._control_command({'enabled': True, 'revision': 0})
        self.assertEqual(handler._json.call_args.args[1], 409)
        handler.server.interrupting = False
        handler._control_command({'enabled': True, 'revision': 99})
        self.assertEqual(handler._json.call_args.args[1], 409)
        handler._control_command({'enabled': True, 'revision': 0})
        self.assertTrue(handler._json.call_args.args[0]['undistort_enabled'])

    def test_recorder_saves_unmodified_frames_and_actual_resolution(self):
        frame = np.zeros((480, 640, 3), np.uint8)
        capture = Mock()
        capture.read.return_value = (True, frame)
        capture.get.return_value = 30.
        output = Path(self.temp.name) / 'board.avi'
        settings = SimpleNamespace(camera_index=2, camera_width=1280, camera_height=720,
                                   camera_fps=25, camera_fourcc='YUY2')
        with patch('scope.calibrate.record.load_flex_endo_settings', return_value=settings), \
                patch('scope.calibrate.record.open_camera', return_value=capture) as open_device, \
                patch('scope.calibrate.record.cv2.VideoWriter') as writer, \
                patch('scope.calibrate.record.time.monotonic', side_effect=[0., 0., 1., 1.]):
            record(output, delay=0., seconds=.000001, preview=False)
        open_device.assert_called_once_with(2, 1280, 720, 25, 'YUY2')
        written = writer.return_value.write.call_args.args[0]
        np.testing.assert_array_equal(written, frame)
        metadata = json.loads(output.with_suffix('.json').read_text())
        self.assertEqual(metadata['image_size'], [640, 480])
        self.assertEqual(metadata['capture_fourcc'], 'YUY2')
        capture.release.assert_called_once()
        writer.return_value.release.assert_called_once()
        with self.assertRaisesRegex(ValueError, 'overwrite'):
            record(output)

    def test_recorder_waits_three_seconds_then_records_ten_seconds_automatically(self):
        clock = [0.]
        frame = np.zeros((480, 640, 3), np.uint8)
        capture = Mock()
        capture.get.return_value = 30.

        def read():
            clock[0] += .5
            return True, frame

        capture.read.side_effect = read
        writes = []
        output = Path(self.temp.name) / 'timed.avi'
        with patch('scope.calibrate.record.open_camera', return_value=capture), \
                patch('scope.calibrate.record.cv2.VideoWriter') as writer, \
                patch('scope.calibrate.record.time.monotonic', side_effect=lambda: clock[0]):
            writer.return_value.write.side_effect = lambda frame: writes.append(clock[0])
            record(output, delay=3., seconds=10., preview=False)
        self.assertEqual(writes[0], 3.5)  # Camera becomes ready at .5s, then a 3s countdown.
        self.assertTrue(all(3.5 <= timestamp < 13.5 for timestamp in writes))
        self.assertEqual(len(writes), 20)
        metadata = json.loads(output.with_suffix('.json').read_text())
        self.assertEqual(metadata['elapsed_s'], 10.)
        self.assertEqual(metadata['delay_s'], 3.)
        self.assertEqual(metadata['requested_duration_s'], 10.)
        capture.release.assert_called_once()
        writer.return_value.release.assert_called_once()

    def test_missing_corrupt_and_wrong_size_keep_preview_without_scope(self):
        for payload in (None, '{broken', json.dumps(self.data)):
            with self.subTest(payload=payload):
                if payload is None:
                    self.path.unlink()
                else:
                    self.path.write_text(payload)
                camera = CameraFeed(calibration_path=self.path, vision_enabled=False,
                                    capture_width=640, capture_height=480)
                frame = np.zeros((240, 320, 3), np.uint8)
                capture = Mock()
                capture.read.return_value = True, frame
                camera.recorder = SimpleNamespace(status=lambda: {'active': False},
                    event=lambda *args, **kwargs: setattr(camera, '_closed', True))
                camera._capture(capture)
                state = camera.status()
                self.assertTrue(state['ready'])
                self.assertEqual(state['configured_size'], (640, 480))
                self.assertEqual(state['capture_size'], (320, 240))
                self.assertTrue(state['calibration_error'])
                self.assertFalse(state['calibration_available'])
                with self.assertRaises(ValueError):
                    camera.select_undistort(True)

    def test_live_semseg_switch_is_per_stream_and_preserves_correction(self):
        camera = CameraFeed(calibration_path=self.path)
        camera._capture_size = (640, 480)
        self.assertEqual(camera.status()['mode'], 'full')
        self.assertEqual(camera.status()['stage']['status'], 'loading')
        revision = camera.select_undistort(True)['revision']
        frame = np.full((480, 640, 3), 36, np.uint8)
        mask = np.zeros(frame.shape[:2], np.uint8)
        mask[80:300, 40:360] = 1
        camera._detections = (revision, 10., [], {1: mask})
        capture = Mock()
        capture.read.side_effect = [(True, frame), StopIteration]
        camera.recorder = Mock()
        camera.recorder.status.return_value = {'active': True}
        with patch('scope.camera.time.monotonic', return_value=10.), self.assertRaises(StopIteration):
            camera._capture(capture)

        annotated = next(camera.frames(revision))
        clean_stream = camera.frames(revision, semseg=False)
        plain = next(clean_stream)
        self.assertNotEqual(plain, annotated)
        expected = camera._intrinsics.apply(frame)
        camera._intrinsics.draw_grid(expected)
        self.assertEqual(plain, cv2.imencode('.jpg', expected, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes())
        np.testing.assert_array_equal(camera._raw[-1], frame)
        self.assertEqual(camera.recorder.event.call_args.kwargs['jpeg'], annotated)
        self.assertEqual(next(camera.frames(revision)), annotated)
        self.assertEqual(camera.status()['revision'], revision)
        self.assertEqual(camera.select_mode('test')['stage']['status'], 'inactive')
        self.assertEqual(list(clean_stream), [])

    def test_dashboard_can_hide_test_boxes_without_changing_other_streams(self):
        camera = CameraFeed(calibration_path=self.path)
        revision = camera.select_mode('test')['revision']
        frame = np.full((480, 640, 3), 36, np.uint8)
        camera._detections = (revision, 10., [Detection(39, .85, (100, 80, 200, 300))], None)
        capture = Mock()
        capture.read.side_effect = [(True, frame), StopIteration]
        with patch('scope.camera.time.monotonic', return_value=10.), self.assertRaises(StopIteration):
            camera._capture(capture)
        annotated = next(camera.frames(revision))
        clean = next(camera.frames(revision, semseg=False))
        self.assertNotEqual(annotated, clean)
        self.assertEqual(clean, cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes())
        self.assertEqual(next(camera.frames(revision)), annotated)
        self.assertEqual(camera.status()['revision'], revision)

    def test_camera_stream_defaults_to_annotations(self):
        for query, enabled in [('', True), ('&semseg=0', False), ('&semseg=1', True)]:
            handler = SimpleNamespace(path='/api/camera/stream?revision=7' + query,
                                      server=SimpleNamespace(), _stream_camera=Mock())
            _Handler.do_GET(handler)
            handler._stream_camera.assert_called_once_with(7, semseg=enabled)

    def test_no_scope_recording_round_trip_keeps_raw_separate_from_preview(self):
        camera = CameraFeed(calibration_path=self.path, vision_enabled=False)
        camera._capture_size = (640, 480)
        source = SimpleNamespace(snapshot=lambda: {'config': {}, 'robot': {}, 'camera': camera.status()})
        recorder = Recorder(source, self.temp.name)
        original = np.full((480, 640, 3), 36, np.uint8)
        capture = Mock()
        capture.read.return_value = True, original

        def publish(kind, data, **images):
            recorder.event(kind, data, **images)
            if kind == 'camera_frame':
                camera._closed = True

        camera.recorder = SimpleNamespace(status=recorder.status, event=publish)
        try:
            name = Path(recorder.start()['session']).name
            camera.select_undistort(True)
            camera._capture(capture)
        finally:
            recorder.close()
        archive = RecordingArchive(self.temp.name)
        session = archive.load(name)
        self.assertEqual(session['counts']['camera_undistort'], 1)
        self.assertTrue(session['frames'][0][1]['undistort_enabled'])
        self.assertFalse(session['frames'][0][1]['scope_enabled'])
        raw = cv2.imdecode(np.frombuffer(archive.image(name, 0, raw=True), np.uint8), cv2.IMREAD_COLOR)
        preview = cv2.imdecode(np.frombuffer(archive.image(name, 0), np.uint8), cv2.IMREAD_COLOR)
        np.testing.assert_array_equal(raw, original)
        self.assertFalse(np.array_equal(preview, raw))
        self.assertEqual(camera.status()['vision_status'], 'disabled')
        self.assertEqual(camera.status()['stage']['status'], 'inactive')

    def test_full_mode_discards_inflight_results_and_resets_history_without_reloading(self):
        camera = CameraFeed(calibration_path=self.path)
        camera._capture_size = (640, 480)
        revision = camera.status()['revision']
        frame = np.zeros((480, 640, 3), np.uint8)
        detector, phase = Mock(), Mock(samples=1)
        detector.detect.return_value = []
        entered, resume = threading.Event(), threading.Event()

        def step(**kwargs):
            entered.set()
            resume.wait(3)
            phase_id = (1, 2, 2, 6)[phase.step.call_count - 1]
            return [{'id': phase_id, 'prob': .7}, {'id': 3, 'prob': .2},
                    {'id': 4, 'prob': .08}, {'id': 5, 'prob': .02}]

        phase.step.side_effect = step
        with patch('scope.camera.load_phase', return_value=phase) as load, \
                patch('scope.camera.SurgicalDetector', return_value=detector) as create:
            camera._raw = (1, 10., revision, None, frame)
            camera._worker.start()
            camera._stage_worker.start()
            try:
                self.assertTrue(entered.wait(3))
                with camera._condition:
                    self.assertTrue(camera._condition.wait_for(lambda: camera._observation is not None, 3))
                corrected = camera.select_undistort(True)['revision']
                self.assertGreater(corrected, revision)
                self.assertIsNone(camera.observation())
                with camera._condition:
                    camera._raw = (2, 10.1, corrected, None, frame)
                    camera._condition.notify_all()
                    resume.set()
                    self.assertTrue(camera._condition.wait_for(
                        lambda: camera._stage.get('captured_at') == 10.1 and camera._observation is not None, 3))
                    self.assertEqual(camera._stage['history'], [{'captured_at': 10.1, 'id': 2}])
                    self.assertEqual(camera._observation.revision, corrected)
                    camera._frame_id = 23
                    with patch('scope.camera.time.monotonic', return_value=11.):
                        stage = camera.status()['stage']
                    self.assertEqual(stage['phase_elapsed_frames'], 21)
                    self.assertEqual([p['id'] for p in stage['top3']], [2, 3, 4])
                    self.assertEqual(stage['phases'][4]['prob'], .02)
                    for frame_id, captured_at, expected in [(32, 11.2, 30), (62, 12.3, 0)]:
                        camera._raw = (frame_id, captured_at, corrected, None, frame)
                        camera._frame_id = frame_id
                        camera._condition.notify_all()
                        self.assertTrue(camera._condition.wait_for(
                            lambda: camera._stage.get('captured_at') == captured_at, 3))
                        with patch('scope.camera.time.monotonic', return_value=captured_at):
                            self.assertEqual(camera.status()['stage']['phase_elapsed_frames'], expected)
                    with patch('scope.camera.time.monotonic', return_value=16.):
                        stale = camera.status()['stage']
                        self.assertIsNone(stale['phase_elapsed_frames'])
                        self.assertTrue(all(p['prob'] is None for p in stale['phases']))
                detector.reset_flow.assert_called_once()
                phase.reset.assert_called_once()
                load.assert_called_once()
                create.assert_called_once()
            finally:
                resume.set()
                with camera._condition:
                    camera._closed = True
                    camera._condition.notify_all()
                camera._worker.join(3)
                camera._stage_worker.join(3)

    def test_real_video_corner_detection_and_insufficient_view_rejection(self):
        # A 12x9-square board must produce 11x8 inner corners.
        image = np.full((560, 720, 3), 220, np.uint8)
        for y in range(9):
            for x in range(12):
                image[100+y*40:100+(y+1)*40, 100+x*40:100+(x+1)*40] = 255 if (x+y) % 2 else 0
        found, corners = cv2.findChessboardCornersSB(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (11, 8))
        self.assertTrue(found)
        self.assertEqual(len(corners), 88)
        video = Path(self.temp.name) / 'static.avi'
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 4., (720, 560))
        self.assertTrue(writer.isOpened())
        for _ in range(16):
            writer.write(image)
        writer.release()
        with self.assertRaisesRegex(ValueError, 'only 1 distinct'):
            calibrate(video, min_views=10)


if __name__ == '__main__':
    unittest.main()
