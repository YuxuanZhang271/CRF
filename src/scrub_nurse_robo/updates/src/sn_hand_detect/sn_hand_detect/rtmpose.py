"""RTMDet-Nano + RTMPose-M Hand5. Only the handedness head uses the task bundle."""

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import cv2
import numpy as np


@dataclass(frozen=True)
class RTMPoseThresholds:
    min_detection_score: float = .30
    min_presence_score: float = .60
    min_handedness_score: float = .60

    def __post_init__(self):
        for name, lower in (('min_detection_score', 0.), ('min_presence_score', 0.),
                            ('min_handedness_score', .5)):
            if not lower <= getattr(self, name) <= 1.:
                raise ValueError(f'rtmpose_{name} must be between {lower} and 1.0')


class _Session:
    def __init__(self, ort, path, provider):
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), sess_options=options, providers=[provider])
        if self.session.get_providers()[0] != provider:
            raise RuntimeError(f'{path.name} failed to initialize {provider}')
        self.session.disable_fallback()
        self.input_name = self.session.get_inputs()[0].name

    def __call__(self, image):
        tensor = np.ascontiguousarray(image.transpose(2, 0, 1)[None], dtype=np.float32)
        return self.session.run(None, {self.input_name: tensor})


class _HandSide:
    """Read presence and handedness on an upright RTMPose crop, with no palm detector."""

    def __init__(self, interpreter, task, thresholds):
        self.thresholds = thresholds
        with ZipFile(task) as bundle:
            model = bundle.read('hand_landmarks_detector.tflite')
        self.net = interpreter(model_content=model, num_threads=2)
        self.net.allocate_tensors()
        inp, = self.net.get_input_details()
        _, presence, right, _ = self.net.get_output_details()
        if (tuple(inp['shape']) != (1, 224, 224, 3)
                or tuple(presence['shape']) != (1, 1) or tuple(right['shape']) != (1, 1)):
            raise ValueError('Unexpected hand_landmarker.task tensor layout')
        self.input = inp['index']
        self.presence = presence['index']
        self.right = right['index']
        self.net.set_tensor(self.input, np.zeros((1, 224, 224, 3), np.float32))
        self.net.invoke()

    def __call__(self, image, points):
        # Align wrist -> finger bases with the upward axis without mirroring.
        direction = points[[5, 9, 13, 17]].mean(axis=0) - points[0]
        if np.linalg.norm(direction) < 2.:
            return None
        angle = np.degrees(np.arctan2(direction[1], direction[0])) + 90.
        affine = cv2.getRotationMatrix2D((0, 0), angle, 1.)
        upright = points @ affine[:, :2].T
        center = (upright.max(axis=0) + upright.min(axis=0)) / 2
        scale = 224. / (np.ptp(upright, axis=0).max() * 1.6)
        affine[:, :2] *= scale
        affine[:, 2] = 112. - center * scale
        crop = cv2.warpAffine(image, affine, (224, 224))
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        self.net.set_tensor(self.input, rgb[None].astype(np.float32) / 255.)
        self.net.invoke()
        presence = float(self.net.get_tensor(self.presence)[0, 0])
        right = float(self.net.get_tensor(self.right)[0, 0])
        if not (self.thresholds.min_presence_score <= presence <= 1. and 0. <= right <= 1.):
            return None
        if right == .5 or max(right, 1. - right) < self.thresholds.min_handedness_score:
            return None
        return 'Right' if right > .5 else 'Left'


class RTMPose:
    def __init__(self, models, device, thresholds=RTMPoseThresholds()):
        self.thresholds = thresholds
        try:
            if device == 'gpu':
                import torch  # noqa: F401  Preload CUDA and cuDNN from the project wheel.
            import onnxruntime as ort
            from tflite_runtime.interpreter import Interpreter
        except ImportError as exc:
            raise RuntimeError('Install requirements-rtmpose.txt to use rtmpose_m') from exc

        provider = 'CUDAExecutionProvider' if device == 'gpu' else 'CPUExecutionProvider'
        if provider not in ort.get_available_providers():
            raise RuntimeError(f'ONNX Runtime has no {provider}')
        directory = Path(models)
        self.detector = _Session(ort, directory / 'rtmdet.onnx', provider)
        self.pose = _Session(ort, directory / 'rtmpose.onnx', provider)
        self.classify = _HandSide(Interpreter, directory / 'hand_landmarker.task', thresholds)
        self.mean = np.array([103.53, 116.28, 123.675], np.float32)
        self.std = np.array([57.375, 57.12, 58.395], np.float32)

        # Warm up both networks even if the first live frame contains no hand.
        if device == 'gpu':
            self.detector(np.zeros((320, 320, 3), np.float32))
            self.pose(np.zeros((256, 256, 3), np.float32))

    def _boxes(self, frame):
        height, width = frame.shape[:2]
        scale = 320. / max(height, width)
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
        square = np.full((320, 320, 3), 114, np.uint8)
        square[:h, :w] = cv2.resize(frame, (w, h))
        boxes = self.detector((square - self.mean) / self.std)[0][0]
        boxes = boxes[np.isfinite(boxes).all(axis=1) & (boxes[:, 4] >= self.thresholds.min_detection_score)]
        return boxes[np.argsort(-boxes[:, 4])[:2], :4] / scale

    def _keypoints(self, frame, box):
        side = 1.25 * max(box[2:] - box[:2])
        origin = (box[:2] + box[2:] - side) * .5
        scale = 256. / side
        affine = np.array([[scale, 0., -scale * origin[0]], [0., scale, -scale * origin[1]]])
        patch = cv2.warpAffine(frame, affine, (256, 256))
        x, y = self.pose(((patch - self.mean) / self.std)[:, :, ::-1])
        # Hand5 SimCC bins have twice the input resolution. Preserve off-screen coordinates.
        coords = np.stack((x[0].argmax(1), y[0].argmax(1)), axis=1)
        scores = np.minimum(x[0].max(1), y[0].max(1))
        return coords * (side / 512.) + origin, scores

    def detect(self, frame):
        height, width = frame.shape[:2]
        hands = {}
        for box in self._boxes(frame):
            if np.any(box[2:] <= box[:2]):
                continue
            points, scores = self._keypoints(frame, box)
            if not np.isfinite(points).all() or not np.isfinite(scores).all():
                continue
            label = self.classify(frame, points)
            if label is None:
                continue
            if label in hands:
                # Do not choose between two spatially distinct hands with the same label.
                distance = np.median(np.linalg.norm(points - hands[label][0], axis=1))
                if distance > .1 * np.ptp(points, axis=0).max():
                    del hands[label]
                continue
            hands[label] = (points, scores)

        result = SimpleNamespace(hand_landmarks=[], handedness=[], hand_world_landmarks=[])
        for label, (points, scores) in hands.items():
            result.hand_landmarks.append([
                SimpleNamespace(x=x / width, y=y / height, z=0., score=score)
                for (x, y), score in zip(points, scores)
            ])
            result.handedness.append([SimpleNamespace(category_name=label)])
        return result

    def close(self):
        self.detector = self.pose = self.classify = None
