"""Capture and encode one camera feed for all web viewers."""

import logging
import json
import threading
import time
from contextlib import ExitStack
from functools import cached_property

import cv2

from utilities.runtime.events import record_event, recording_active
from utilities.config import DEFAULT_INTRINSICS_PATH
from .capture import CAMERA_INDEX, TARGET_WIDTH, TARGET_HEIGHT, TARGET_FPS, FOURCC, open_camera
from .intrinsics import Intrinsics
from .yolo import MODEL_PATH, Detector, Observation, draw_detections, select_target, target_error
from .flow import TemporalBoxRefiner
from .catalog import (SURGICAL_MODEL_PATH, TEMPORAL_MODEL_PATH, TIPS_PATH,
                      PHASE_NAMES, PHASE_DURATIONS_S, categories_for, colors_for, category_metadata)
from .surgical import SurgicalDetector, load_phase


DETECTION_MAX_AGE_S = 0.5

log = logging.getLogger("ScopeCamera")


def _preview_jpeg(frame):
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise OSError("Could not encode the camera frame as JPEG")
    return encoded.tobytes()


class _Preview:
    """One published frame. Only viewers hiding annotations need the second JPEG."""

    def __init__(self, jpeg, clean_frame, grid):
        self.jpeg = jpeg
        self.clean_frame = clean_frame
        self.grid = grid

    @cached_property
    def without_annotations(self):
        if self.clean_frame is None:
            return self.jpeg
        preview = self.clean_frame
        if self.grid is not None:
            preview = preview.copy()
            self.grid.draw_grid(preview)
        return _preview_jpeg(preview)


class CameraFeed:
    def __init__(self, index=CAMERA_INDEX, model_path=MODEL_PATH, *,
                 surgical_model=SURGICAL_MODEL_PATH, temporal_model=TEMPORAL_MODEL_PATH,
                 stage_tips=TIPS_PATH, vision_enabled=True, capture_width=TARGET_WIDTH,
                 capture_height=TARGET_HEIGHT, capture_fps=TARGET_FPS, capture_fourcc=FOURCC,
                 calibration_path=DEFAULT_INTRINSICS_PATH):
        self.calibration_path = str(calibration_path)
        self._intrinsics = None
        self._capture_size = None
        self._calibration_error = None
        self._undistort_enabled = False
        self._correction_revision = 0
        try:
            self._intrinsics = Intrinsics(calibration_path)
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
            self._calibration_error = str(error)
            log.info("Camera correction unavailable: %s", error)
        self.index = index
        self.model_path = model_path
        self.surgical_model = surgical_model
        self.temporal_model = temporal_model
        self.vision_enabled = vision_enabled
        self.capture_width = capture_width
        self.capture_height = capture_height
        self.capture_fps = capture_fps
        self.capture_fourcc = capture_fourcc
        self._mode = "full"
        self._mode_revision = 0
        self._flow_enabled = True
        self._vision_state = "loading" if vision_enabled else "disabled"
        self._stage = {"status": "loading" if vision_enabled else "inactive", "top3": [], "samples": 0,
                       "captured_at": None, "history": [], "error": None}
        self._tips = {}
        self._tips_error = None
        try:
            with open(stage_tips, encoding="utf-8") as stream:
                tips = json.load(stream)
            if not isinstance(tips, dict) or any(
                    key not in {str(i) for i in range(1, 8)} or not isinstance(value, str)
                    for key, value in tips.items()):
                raise ValueError("Stage tips must map stage IDs 1–7 to text.")
            self._tips = tips
        except (OSError, ValueError) as error:
            self._tips_error = str(error)
            log.warning("Stage tips unavailable: %s", error)
        self._condition = threading.Condition()
        self._capture_worker = threading.Thread(target=self._run_capture, name="scope-capture")
        self._worker = threading.Thread(target=self._run_detection, name="scope-detection")
        self._stage_worker = threading.Thread(target=self._run_stage, name="scope-stage")
        self._closed = False
        self._error = None
        self._detection_error = None
        self._category = None
        self._revision = 0
        self._frame_id = 0
        self._stream_fps = None
        self._latest = None
        self._observation = None
        self._raw = None  # One latest frame; inference never accumulates a backlog.
        self._detections = None
        self.recorder = None

    def __enter__(self):
        self._capture_worker.start()
        if self.vision_enabled:
            self._worker.start()
            self._stage_worker.start()
        return self

    def __exit__(self, *args):
        with self._condition:
            self._closed = True
            self._observation = None
            self._condition.notify_all()
        self._capture_worker.join()
        if self.vision_enabled:
            self._worker.join()
            self._stage_worker.join()

    def categories(self):
        if not self.vision_enabled:
            return {}
        with self._condition:
            return dict(categories_for(self._mode))

    def select_mode(self, mode):
        if not self.vision_enabled:
            raise ValueError("SCOPE vision is disabled.")
        if mode not in ("test", "full"):
            raise ValueError("Perception mode must be test or full.")
        with self._condition:
            if mode != self._mode:
                self._mode = mode
                self._mode_revision += 1
                self._revision += 1
                self._category = None
                self._latest = self._raw = self._observation = self._detections = None
                self._detection_error = None
                self._vision_state = "loading"
                self._stage = {"status": "loading" if mode == "full" else "inactive",
                               "top3": [], "samples": 0, "captured_at": None,
                               "history": [], "error": None}
                self._condition.notify_all()
            state = self._status()
        if self.recorder is not None:
            record_event(self.recorder, "perception_mode", state)
        return state

    def select_category(self, category, *, expected_revision=None):
        if not self.vision_enabled:
            raise ValueError("SCOPE vision is disabled.")
        with self._condition:
            if expected_revision is not None and expected_revision != self._revision:
                raise ValueError('Camera selection changed while preparing tracking.')
            if category is not None and (type(category) is not int or category not in categories_for(self._mode)):
                raise ValueError("Select one of the available categories or send null for all categories.")
            if category != self._category:
                self._category = category
                self._revision += 1
                self._latest = None
                self._observation = None
                self._raw = self._detections = None
                self._condition.notify_all()
            return self._status()

    def select_flow(self, enabled):
        if not self.vision_enabled:
            raise ValueError("SCOPE vision is disabled.")
        if type(enabled) is not bool:
            raise ValueError("Flow refinement setting must be true or false.")
        with self._condition:
            changed = enabled != self._flow_enabled
            if changed:
                self._flow_enabled = enabled
                self._revision += 1
                self._latest = self._raw = self._observation = self._detections = None
                self._condition.notify_all()
            state = self._status()
        if changed and self.recorder is not None:
            record_event(self.recorder, "flow_refinement", state)
        return state

    def _change_correction(self, enabled):
        """Invalidate all consumers of the previous image geometry under _condition."""
        self._undistort_enabled = enabled
        self._correction_revision += 1
        self._revision += 1
        self._latest = self._raw = self._observation = self._detections = None
        if self.vision_enabled and self._mode == "full" and self._stage["status"] != "error":
            self._stage = {"status": "waiting", "top3": [], "samples": 0,
                           "captured_at": None, "history": [], "error": None}
        self._condition.notify_all()

    def select_undistort(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Distortion correction setting must be true or false.")
        with self._condition:
            if enabled:
                if self._intrinsics is None or self._calibration_error:
                    raise ValueError(self._calibration_error or "Camera calibration unavailable.")
                if self._capture_size is None:
                    raise ValueError("Wait for the camera resolution before enabling correction.")
                self._intrinsics.validate_size(self._capture_size)
            changed = enabled != self._undistort_enabled
            if changed:
                self._change_correction(enabled)
            state = self._status()
        if changed and self.recorder is not None:
            record_event(self.recorder, "camera_undistort", state)
        return state

    def status(self):
        with self._condition:
            return self._status()

    def observation(self):
        with self._condition:
            return self._observation

    def wait_for_observation(self, revision, category, *, timeout=2., cancelled=None):
        """Wait for inference for one exact selection, without holding any motion lock.

        Target visibility is not required: tracking can remain in Waiting for target.
        Cancellation is checked outside the camera lock to preserve lock ordering.
        """
        if not self.vision_enabled:
            raise ValueError("Tracking requires SCOPE vision, which is disabled.")
        deadline = time.monotonic() + timeout
        while True:
            if cancelled is not None and cancelled():
                return None
            with self._condition:
                if self._closed:
                    raise ValueError('Camera closed while preparing tracking.')
                if self._error or self._detection_error:
                    raise ValueError(f'Camera unavailable for tracking: {self._error or self._detection_error}')
                if category is None:
                    raise ValueError('Select one YOLO category before tracking.')
                if (revision, category) != (self._revision, self._category):
                    raise ValueError('YOLO category changed while preparing tracking.')
                obs = self._observation
                if (obs is not None and (obs.revision, obs.category) == (revision, category)
                        and 0 <= time.monotonic() - obs.captured_at <= DETECTION_MAX_AGE_S):
                    return obs
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError(f'Timed out waiting for a fresh YOLO observation for {categories_for(self._mode)[category]}.')
                self._condition.wait(min(.05, remaining))

    def _status(self):
        stage = {**self._stage, "history": list(self._stage["history"])}
        if stage['status'] == 'ready' and time.monotonic() - stage['captured_at'] > 3:
            stage.update(status='waiting', top3=[])
        started = stage.get('phase_started_at')
        stage['phase_elapsed_s'] = (max(0., time.monotonic() - started)
                                    if stage['status'] == 'ready' and started is not None else None)
        first_frame = stage.pop('phase_start_frame', None)
        stage['phase_elapsed_frames'] = (max(0, self._frame_id - first_frame)
                                         if stage['status'] == 'ready' and first_frame is not None else None)
        top = stage['top3']
        probabilities = stage.pop('probabilities', {})
        stage.update(phases=[{'id': i, 'name': name, 'duration_s': PHASE_DURATIONS_S[i - 1],
                              'prob': probabilities.get(i) if top else None}
                             for i, name in enumerate(PHASE_NAMES, 1)],
                     tip=self._tips.get(str(top[0]['id']), '') if top else '',
                     tips_error=self._tips_error)
        return {"scope_enabled": self.vision_enabled,
                "category": self._category, "revision": self._revision,
                "mode": self._mode, "mode_revision": self._mode_revision,
                "flow_enabled": self._flow_enabled,
                "undistort_enabled": self._undistort_enabled,
                "calibration_available": (self._intrinsics is not None and
                                          self._capture_size is not None and not self._calibration_error),
                "calibration_error": self._calibration_error,
                "calibration_path": self.calibration_path,
                "categories": category_metadata(self._mode) if self.vision_enabled else [],
                "configured_size": (self.capture_width, self.capture_height),
                "capture_size": self._capture_size, "stream_fps": self._stream_fps,
                "vision_status": self._vision_state,
                "stage": stage,
                "ready": self._latest is not None, "error": self._error,
                "detection_error": self._detection_error}

    def frames(self, revision, *, semseg=True):
        previous_id = 0
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._error
                                         or self._revision != revision
                                         or (self._latest is not None and self._frame_id != previous_id))
                if self._closed or self._error or self._revision != revision:
                    return
                previous_id = self._frame_id
                preview = self._latest
            # The optional encode runs on the requesting thread, outside the camera lock.
            if semseg:
                yield preview.jpeg
            else:
                jpeg = preview.without_annotations
                with self._condition:
                    if self._closed or self._error or self._revision != revision:
                        return
                yield jpeg

    def _run_capture(self):
        try:
            with ExitStack() as resources:
                capture = open_camera(self.index, self.capture_width, self.capture_height,
                                      self.capture_fps, self.capture_fourcc)
                resources.callback(capture.release)
                self._capture(capture)
        except Exception as error:
            log.exception("SCOPE capture stopped")
            with self._condition:
                self._error = str(error) or type(error).__name__
                self._latest = self._raw = self._observation = self._detections = None
                self._stage = {**self._stage,
                               'status': 'error' if self.vision_enabled and self._mode == 'full' else 'inactive',
                               'top3': [], 'history': [], 'captured_at': None,
                               'error': self._error if self.vision_enabled and self._mode == 'full' else None}
                self._condition.notify_all()

    def _capture(self, capture):
        frame_id = 0
        window_start = None
        window_frames = 0
        while True:
            with self._condition:
                if self._closed:
                    return
                category, revision, mode = self._category, self._revision, self._mode
                flow_enabled = self._flow_enabled
                correct = self._undistort_enabled
            ok, original = capture.read()
            captured_at = time.monotonic()
            if not ok:
                raise RuntimeError(f"Camera {self.index} stopped returning frames")
            size = (original.shape[1], original.shape[0])
            with self._condition:
                if self._closed or revision != self._revision:
                    continue
                if size != self._capture_size and not correct:
                    self._capture_size = size
                    if self._intrinsics is not None:
                        try:
                            self._intrinsics.validate_size(size)
                            self._calibration_error = None
                        except ValueError as error:
                            self._calibration_error = str(error)

            # Only the capture thread prepares maps. Never hold the camera lock during remap.
            try:
                frame = self._intrinsics.apply(original) if correct else original
                preview = frame.copy()
                if correct:
                    self._intrinsics.draw_grid(preview)
            except (ValueError, cv2.error, ArithmeticError) as error:
                with self._condition:
                    if revision != self._revision:
                        continue
                    self._capture_size = size
                    self._calibration_error = str(error)
                    self._change_correction(False)
                    state = self._status()
                log.warning("Camera correction disabled: %s", error)
                if self.recorder is not None:
                    record_event(self.recorder, "camera_undistort", state)
                continue
            with self._condition:
                if self._closed or revision != self._revision:
                    continue
                frame_id += 1
                self._raw = (frame_id, captured_at, revision, category, frame)
                cached = self._detections
                self._condition.notify_all()
            detections = (cached[2] if cached and cached[0] == revision
                          and captured_at - cached[1] <= DETECTION_MAX_AGE_S else [])
            segmentation_masks = (cached[3] if cached and cached[0] == revision
                                  and captured_at - cached[1] <= DETECTION_MAX_AGE_S else None)
            draw_detections(preview, detections, category, categories=categories_for(mode),
                            colors=colors_for(mode), segmentation=mode == "full",
                            segmentation_masks=segmentation_masks)
            jpeg = _preview_jpeg(preview)
            with self._condition:
                if self._closed or revision != self._revision:
                    continue
                if window_start is None:
                    window_start = captured_at
                else:
                    window_frames += 1
                    if captured_at - window_start >= 1:
                        self._stream_fps = round(window_frames / (captured_at - window_start), 1)
                        window_start, window_frames = captured_at, 0
                self._frame_id = frame_id
                self._latest = _Preview(jpeg, frame if self.vision_enabled else None,
                                        self._intrinsics if correct else None)
                self._condition.notify_all()
            if self.recorder is not None:
                raw_jpeg = None
                if recording_active(self.recorder):
                    try:
                        ok, raw_encoded = cv2.imencode('.jpg', original, [cv2.IMWRITE_JPEG_QUALITY, 95])
                        if not ok:
                            raise ValueError('Could not encode clean camera image')
                        raw_jpeg = raw_encoded.tobytes()
                    except (cv2.error, ValueError) as error:
                        record_event(self.recorder, 'camera_recording_error', {
                            'frame': frame_id, 'captured_at': captured_at, 'error': str(error)})
                record_event(self.recorder, 'camera_frame', {
                    'frame': frame_id, 'captured_at': captured_at,
                    'revision': revision, 'category': category, 'mode': mode,
                    'scope_enabled': self.vision_enabled, 'undistort_enabled': correct,
                    'flow_enabled': flow_enabled,
                    'width': frame.shape[1], 'height': frame.shape[0],
                    'overlay_captured_at': cached[1] if detections or segmentation_masks else None,
                }, jpeg=jpeg, raw_jpeg=raw_jpeg)

    def _run_detection(self):
        detector, epoch, previous_id = None, -1, 0
        correction = -1
        box_refiner, box_refiner_category = None, None
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._error or
                    epoch != self._mode_revision or (detector is not None and
                    self._raw is not None and self._raw[0] != previous_id))
                if self._closed or self._error:
                    return
                changed = epoch != self._mode_revision
                mode, epoch = self._mode, self._mode_revision
                flow_enabled = self._flow_enabled
                reset_geometry = correction != self._correction_revision
                correction = self._correction_revision
                raw = self._raw
            try:
                if changed:
                    detector = None  # Release the previous model on its owning worker.
                    detector = (SurgicalDetector(self.surgical_model) if mode == "full"
                                else Detector(self.model_path))
                    box_refiner = TemporalBoxRefiner() if mode == "test" else None
                    box_refiner_category = None
                    with self._condition:
                        if epoch == self._mode_revision:
                            self._vision_state = "ready"
                            self._condition.notify_all()
                    continue
                frame_id, captured_at, revision, category, frame = raw
                previous_id = frame_id
                if reset_geometry:
                    if mode == "full":
                        detector.reset_flow()
                    else:
                        box_refiner.reset()
                if mode == "full":
                    detections = detector.detect(
                        frame, category, captured_at=captured_at, flow_enabled=flow_enabled
                    )
                    segmentation_masks = getattr(detector, "segmentation_masks", None)
                else:
                    detections = detector.detect(frame, category)
                    if box_refiner is not None:
                        if category != box_refiner_category:
                            box_refiner.reset()
                            box_refiner_category = category
                        if flow_enabled:
                            detections = box_refiner.refine(
                                frame, detections, captured_at=captured_at
                            )
                        else:
                            box_refiner.reset()
                    segmentation_masks = None
                target = select_target(detections, category, frame.shape)
                dx, dy, centered = target_error(target, frame.shape)
                height, width = frame.shape[:2]
                with self._condition:
                    if self._closed or self._error or revision != self._revision:
                        continue
                    # Capture time determines freshness, even if inference was slow.
                    self._observation = Observation(
                        frame_id, captured_at, revision, category, width, height,
                        target is not None, centered, dx, dy)
                    observation = self._observation
                    self._detections = (revision, captured_at, detections, segmentation_masks)
                    self._condition.notify_all()
                if self.recorder is not None:
                    record_event(self.recorder, 'yolo', {
                        'mode': mode, 'observation': observation, 'flow_enabled': flow_enabled,
                        'detections': detections, 'target': target})
            except Exception as error:
                log.exception("SCOPE inference failed; camera preview remains available")
                with self._condition:
                    if not changed and correction != self._correction_revision:
                        continue
                    detector = None
                    if epoch == self._mode_revision:
                        self._detection_error = str(error) or type(error).__name__
                        self._vision_state = "error"
                        self._observation = self._detections = None
                        self._condition.notify_all()

    def _run_stage(self):
        phase, epoch, last_sample = None, -1, None
        correction = -1
        active_stage, phase_started_at, phase_start_frame = None, None, None
        history = []
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._error or
                    epoch != self._mode_revision or (phase is not None and
                    self._raw is not None and
                    (correction != self._correction_revision or last_sample is None
                     or self._raw[1] - last_sample >= 1.0)))
                if self._closed or self._error:
                    return
                changed = epoch != self._mode_revision
                mode, epoch = self._mode, self._mode_revision
                reset_geometry = correction != self._correction_revision
                correction = self._correction_revision
                raw = self._raw
            try:
                if changed:
                    phase, last_sample, history = None, None, []
                    active_stage, phase_started_at, phase_start_frame = None, None, None
                    if mode == "full":
                        phase = load_phase(self.surgical_model, self.temporal_model)
                        with self._condition:
                            if epoch == self._mode_revision:
                                self._stage = {**self._stage, 'status': 'waiting'}
                                self._condition.notify_all()
                    continue
                frame_id, captured_at, revision, category, frame = raw
                # A discontinuity must not pretend that widely spaced tokens are 1 Hz.
                if reset_geometry or (last_sample is not None and captured_at - last_sample > 2.5):
                    phase.reset()
                    history = []
                    active_stage, phase_started_at, phase_start_frame = None, None, None
                last_sample = captured_at
                ranked = phase.step(frame_bgr=frame)
                top3 = ranked[:3]
                if top3[0]['id'] != active_stage:
                    active_stage, phase_started_at, phase_start_frame = top3[0]['id'], captured_at, frame_id
                history = (history + [{'captured_at': captured_at, 'id': top3[0]['id']}])[-120:]
                with self._condition:
                    if (self._closed or self._error or epoch != self._mode_revision
                            or correction != self._correction_revision):
                        continue
                    self._stage = {'status': 'ready', 'top3': top3, 'samples': phase.samples,
                                   'probabilities': {item['id']: item['prob'] for item in ranked},
                                   'phase_started_at': phase_started_at, 'phase_start_frame': phase_start_frame,
                                   'captured_at': captured_at, 'history': history, 'error': None}
                    self._condition.notify_all()
                if self.recorder is not None:
                    record_event(self.recorder, 'surgical_stage', {'mode_revision': epoch, 'revision': revision,
                        'frame': frame_id, 'captured_at': captured_at,
                        'phase_started_at': phase_started_at,
                        'top3': top3, 'samples': phase.samples})
            except Exception as error:
                log.exception("SCOPE stage recognition failed; segmentation remains available")
                with self._condition:
                    if not changed and correction != self._correction_revision:
                        continue
                    phase = None
                    if epoch == self._mode_revision:
                        self._stage = {'status': 'error', 'top3': [], 'samples': 0,
                                       'captured_at': None, 'history': [],
                                       'error': str(error) or type(error).__name__}
                        self._condition.notify_all()
