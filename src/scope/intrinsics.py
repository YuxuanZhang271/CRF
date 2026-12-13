"""Load calibration JSON and cache full-size undistortion maps."""

import json
from pathlib import Path

import cv2
import numpy as np


class Intrinsics:
    def __init__(self, path):
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('schema_version', 1) != 1:
            raise ValueError('Unsupported camera calibration format.')
        self.model = data['model']
        if self.model not in ('pinhole', 'fisheye'):
            raise ValueError('Calibration model must be pinhole or fisheye.')
        self.size = tuple(data['image_size'])
        if (len(self.size) != 2 or any(type(n) is not int or n <= 0 for n in self.size)):
            raise ValueError('Calibration image_size must contain positive width and height.')
        self.matrix = np.asarray(data['camera_matrix'], dtype=np.float64)
        self.distortion = np.asarray(data['dist_coeffs'], dtype=np.float64).reshape(-1)
        counts = (4,) if self.model == 'fisheye' else (4, 5, 8, 12, 14)
        if (self.matrix.shape != (3, 3) or self.distortion.size not in counts or
                not np.isfinite(self.matrix).all() or not np.isfinite(self.distortion).all() or
                self.matrix[0, 0] <= 0 or self.matrix[1, 1] <= 0 or
                not np.allclose(self.matrix[[0, 1], [1, 0]], 0) or
                not np.allclose(self.matrix[2], [0, 0, 1])):
            raise ValueError('Invalid calibration camera matrix or distortion coefficients.')
        self._maps = None
        self.output_matrix = None
        self._grid_pixels = None
        self._grid_alpha = None

    def validate_size(self, size):
        if tuple(size) != self.size:
            raise ValueError(f'Calibration is for {self.size[0]}x{self.size[1]}, '
                             f'camera is {size[0]}x{size[1]}. Recalibrate at this resolution.')

    def _ideal_points(self, points):
        criteria = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 1000, 1e-7)
        points = np.asarray(points, np.float64).reshape(-1, 1, 2)
        if self.model == 'fisheye':
            ideal = cv2.fisheye.undistortPoints(points, self.matrix, self.distortion,
                                              P=self.matrix, criteria=criteria)
            project = cv2.fisheye.projectPoints
        else:
            # OpenCV 5 merged undistortPointsIter into undistortPoints.
            if hasattr(cv2, 'undistortPointsIter'):
                ideal = cv2.undistortPointsIter(points, self.matrix, self.distortion,
                                                None, self.matrix, criteria)
            else:
                ideal = cv2.undistortPoints(points, self.matrix, self.distortion,
                                           P=self.matrix, criteria=criteria)
            project = cv2.projectPoints
        ideal = ideal.reshape(-1, 2)
        rays = np.c_[ideal, np.ones(len(ideal))] @ np.linalg.inv(self.matrix).T
        projected, _ = project(rays.reshape(1, -1, 3), np.zeros(3), np.zeros(3),
                               self.matrix, self.distortion)
        error = np.linalg.norm(projected.reshape(-1, 2) - points.reshape(-1, 2), axis=1)
        if not np.isfinite(ideal).all() or not np.isfinite(error).all() or np.max(error) > .25:
            raise ValueError('Calibration cannot reliably map the complete image boundary. '
                             'Recalibrate with board views near the image edges.')
        return ideal

    def prepare(self):
        """Validate the full field of view and cache maps once for this lens."""
        if self._maps is not None:
            return
        width, height = self.size
        # Sample every boundary pixel, plus the interior grid. Fit without cropping,
        # retaining the optical center and the calibrated pixel aspect ratio.
        x, y = np.arange(width), np.arange(height)
        boundary = np.concatenate((np.c_[x, np.zeros(width)], np.c_[x, np.full(width, height - 1)],
                                   np.c_[np.zeros(height), y], np.c_[np.full(height, width - 1), y]))
        lines = []
        for column in np.linspace(0, width - 1, 13):
            lines.append(np.c_[np.full(max(257, height // 2), column),
                               np.linspace(0, height - 1, max(257, height // 2))])
        for row in np.linspace(0, height - 1, 13):
            lines.append(np.c_[np.linspace(0, width - 1, max(257, width // 2)),
                               np.full(max(257, width // 2), row)])
        ideal = self._ideal_points(np.concatenate([boundary, *lines]))
        center = self.matrix[:2, 2]
        self.output_matrix = self.matrix.copy()
        scale = 1.
        if self.model != 'pinhole' or np.any(self.distortion):
            if not (2 < center[0] < width - 3 and 2 < center[1] < height - 3):
                raise ValueError('Calibration optical center is outside the usable image.')
            low, high = (ideal - center).min(axis=0), (ideal - center).max(axis=0)
            limits = []
            for axis, extent in enumerate((width, height)):
                if low[axis] < 0:
                    limits.append((center[axis] - 2) / -low[axis])
                if high[axis] > 0:
                    limits.append((extent - 3 - center[axis]) / high[axis])
            scale = min(1., *limits)
            self.output_matrix[:2, :2] *= scale
        initialize = (cv2.fisheye.initUndistortRectifyMap if self.model == 'fisheye'
                      else cv2.initUndistortRectifyMap)
        maps = initialize(self.matrix, self.distortion, np.eye(3), self.output_matrix,
                          self.size, cv2.CV_32FC1)
        if not all(np.isfinite(component).all() for component in maps):
            raise ValueError("Calibration produced non-finite remap coordinates.")
        # A regular grid in the original image becomes curved after correction.
        mask = np.zeros((height, width), np.uint8)
        offset = len(boundary)
        for line in lines:
            transformed = center + scale * (ideal[offset:offset + len(line)] - center)
            cv2.polylines(mask, [np.rint(transformed).astype(np.int32)], False, 255, 1, cv2.LINE_AA)
            offset += len(line)
        self._grid_pixels = np.nonzero(mask)
        self._grid_alpha = (mask[self._grid_pixels].astype(np.float32) / 255 * .32)[:, None]

        self._maps = maps

    def apply(self, frame):
        self.validate_size((frame.shape[1], frame.shape[0]))
        self.prepare()
        return cv2.remap(frame, *self._maps, interpolation=cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))

    def draw_grid(self, preview):
        """Blend a translucent cyan distortion grid into the preview only."""
        self.prepare()
        pixels = preview[self._grid_pixels]
        preview[self._grid_pixels] = np.rint(
            pixels * (1 - self._grid_alpha) + np.array([255, 220, 80]) * self._grid_alpha
        ).astype(np.uint8)
