"""Quality-gated optical-flow refinement for consecutive surgical masks."""

import time

import cv2
import numpy as np


def _estimate_flow_maps(previous, current, forward_backward_error_px):
    parameters = (0.5, 3, 21, 3, 5, 1.2, 0)
    current_to_previous = cv2.calcOpticalFlowFarneback(
        current, previous, None, *parameters
    )
    previous_to_current = cv2.calcOpticalFlowFarneback(
        previous, current, None, *parameters
    )
    height, width = current.shape
    grid_x, grid_y = np.meshgrid(
        np.arange(width, dtype=np.float32),
        np.arange(height, dtype=np.float32),
    )
    map_x = grid_x + current_to_previous[..., 0]
    map_y = grid_y + current_to_previous[..., 1]
    inverse_sample = cv2.remap(
        previous_to_current,
        map_x,
        map_y,
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    error = np.linalg.norm(current_to_previous + inverse_sample, axis=2)
    return map_x, map_y, error < forward_backward_error_px


def _warp_binary_mask(mask, maps):
    map_x, map_y, valid = maps
    if not np.any(mask):
        return np.zeros_like(mask), 0.0
    warped = cv2.remap(
        mask.astype(np.float32),
        map_x,
        map_y,
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    support = float(valid[mask > 0].mean())
    warped[~valid] = 0
    return (warped >= 0.5).astype(np.uint8), support


class TemporalMaskRefiner:
    """Warp recent YOLO masks forward when image flow and mask agreement support it.

    Masks and grayscale frames are kept at a bounded working resolution. Current
    YOLO masks remain authoritative; flow only adds nearby, quality-gated pixels
    or briefly bridges a detector dropout. The returned masks are display masks,
    not detections, so propagated pixels cannot become tracking targets.
    """

    def __init__(
        self,
        *,
        max_side=512,
        max_gap_s=0.5,
        forward_backward_error_px=5.0,
        min_valid_support=0.5,
        min_mask_iou=0.05,
        max_propagation_steps=2,
        area_ratio_min=0.05,
        area_ratio_max=20.0,
        boundary_radius=2,
        confidence_threshold=0.6,
    ):
        self.max_side = max(8, int(max_side))
        self.max_gap_s = float(max_gap_s)
        self.forward_backward_error_px = float(forward_backward_error_px)
        self.min_valid_support = float(min_valid_support)
        self.min_mask_iou = float(min_mask_iou)
        self.max_propagation_steps = max(0, int(max_propagation_steps))
        self.area_ratio_min = float(area_ratio_min)
        self.area_ratio_max = float(area_ratio_max)
        self.boundary_radius = max(0, int(boundary_radius))
        self.confidence_threshold = float(np.clip(confidence_threshold, 0.0, 1.0))
        self.reset()

    def reset(self):
        self._previous_gray = None
        self._previous_raw = {}
        self._previous_refined = {}
        self._previous_confidence = {}
        self._propagation_steps = {}
        self._previous_at = None
        self._frame_shape = None

    def refine(self, frame, detections, *, captured_at=None):
        """Return low-resolution refined class masks, or None for raw YOLO drawing.

        The first frame after initialization, a time gap, or a flow failure uses
        the original YOLO polygons unchanged and starts a fresh temporal context.
        """
        captured_at = time.monotonic() if captured_at is None else float(captured_at)
        height, width = frame.shape[:2]
        scale = min(1.0, self.max_side / max(height, width))
        flow_width = max(8, int(round(width * scale)))
        flow_height = max(8, int(round(height * scale)))
        flow_shape = (flow_height, flow_width)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if gray.shape != flow_shape:
            gray = cv2.resize(gray, (flow_width, flow_height), interpolation=cv2.INTER_AREA)

        raw = self._rasterize(detections, width, height, flow_width, flow_height)
        confidence_by_class = {}
        for detection in detections:
            if len(detection.polygon) >= 3:
                confidence_by_class[detection.class_id] = max(
                    confidence_by_class.get(detection.class_id, 0.0),
                    detection.confidence,
                )
        gap = None if self._previous_at is None else captured_at - self._previous_at
        if (
            self._previous_gray is None
            or self._frame_shape != (height, width)
            or gap is None
            or gap <= 0
            or gap > self.max_gap_s
        ):
            self._propagation_steps = {}
            self._store(
                gray, raw, raw, captured_at, (height, width), confidence_by_class
            )
            return None

        if not self._previous_refined:
            self._store(
                gray, raw, raw, captured_at, (height, width), confidence_by_class
            )
            return None

        try:
            maps = self._flow_maps(self._previous_gray, gray)
        except cv2.error:
            # Segmentation must remain available if OpenCV cannot estimate flow.
            self._propagation_steps = {}
            self._store(
                gray, raw, raw, captured_at, (height, width), confidence_by_class
            )
            return None

        refined = {}
        classes = set(raw) | set(self._previous_raw) | set(self._previous_refined)
        empty = np.zeros(flow_shape, dtype=np.uint8)
        next_steps = {}
        for class_id in classes:
            current = raw.get(class_id, empty)
            previous_raw = self._previous_raw.get(class_id, empty)
            previous_refined = self._previous_refined.get(class_id, empty)
            warped, support = self._warp(previous_refined, maps)
            warped_raw, _ = self._warp(previous_raw, maps)
            previous_area = int(np.count_nonzero(previous_refined))
            warped_area = int(np.count_nonzero(warped))
            area_ratio = warped_area / previous_area if previous_area else 0.0

            if np.any(current):
                confidence = confidence_by_class.get(class_id, 1.0)
                agreement = self._iou(current, warped_raw)
                if confidence >= self.confidence_threshold:
                    output = current.copy()
                elif support >= self.min_valid_support and agreement >= self.min_mask_iou:
                    radius = self.boundary_radius
                    size = max(1, 2 * radius + 1)
                    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
                    allowed = cv2.dilate(current, kernel)
                    output = np.maximum(current, warped * allowed)
                else:
                    output = current.copy()
                next_steps[class_id] = 0
            else:
                steps = self._propagation_steps.get(class_id, 0)
                can_propagate = (
                    previous_area > 0
                    and warped_area > 0
                    and self._previous_confidence.get(class_id, 1.0)
                    < self.confidence_threshold
                    and support >= self.min_valid_support
                    and self.area_ratio_min <= area_ratio <= self.area_ratio_max
                    and steps < self.max_propagation_steps
                )
                output = warped if can_propagate else empty.copy()
                next_steps[class_id] = steps + 1 if can_propagate else 0

            if np.any(output):
                refined[class_id] = output.astype(np.uint8, copy=False)

        next_confidence = {
            class_id: confidence_by_class.get(
                class_id, self._previous_confidence.get(class_id, 1.0)
            )
            for class_id in refined
        }
        self._store(
            gray, raw, refined, captured_at, (height, width), next_confidence
        )
        self._propagation_steps = next_steps
        return refined

    @staticmethod
    def _rasterize(detections, width, height, flow_width, flow_height):
        masks = {}
        scale_x, scale_y = flow_width / width, flow_height / height
        for detection in detections:
            if len(detection.polygon) < 3:
                continue
            polygon = np.asarray(detection.polygon, dtype=np.float32)
            polygon[:, 0] *= scale_x
            polygon[:, 1] *= scale_y
            polygon = np.rint(polygon).astype(np.int32)
            mask = masks.setdefault(
                detection.class_id, np.zeros((flow_height, flow_width), dtype=np.uint8)
            )
            cv2.fillPoly(mask, [polygon], 1)
        return masks

    def _flow_maps(self, previous, current):
        return _estimate_flow_maps(
            previous, current, self.forward_backward_error_px
        )

    @staticmethod
    def _warp(mask, maps):
        return _warp_binary_mask(mask, maps)

    @staticmethod
    def _iou(left, right):
        union = np.count_nonzero((left > 0) | (right > 0))
        return float(np.count_nonzero((left > 0) & (right > 0)) / union) if union else 1.0

    def _store(self, gray, raw, refined, captured_at, frame_shape, confidence):
        self._previous_gray = gray
        self._previous_raw = {key: value.copy() for key, value in raw.items() if np.any(value)}
        self._previous_refined = {
            key: value.copy() for key, value in refined.items() if np.any(value)
        }
        self._previous_confidence = {
            key: value for key, value in confidence.items()
            if key in self._previous_refined
        }
        self._previous_at = captured_at
        self._frame_shape = frame_shape
        self._propagation_steps = {
            key: self._propagation_steps.get(key, 0)
            for key in self._previous_refined
        }


class TemporalBoxRefiner:
    """Stabilize current YOLO boxes using flow-warped previous detections.

    Only boxes matched to a current YOLO detection are adjusted. Missing
    detections are never propagated, so stale boxes cannot keep tracking active.
    """

    def __init__(
        self,
        *,
        max_side=512,
        max_gap_s=0.5,
        forward_backward_error_px=5.0,
        min_valid_support=0.5,
        min_match_iou=0.1,
        area_ratio_min=0.25,
        area_ratio_max=4.0,
        flow_weight=0.35,
        confidence_threshold=0.6,
    ):
        self.max_side = max(8, int(max_side))
        self.max_gap_s = float(max_gap_s)
        self.forward_backward_error_px = float(forward_backward_error_px)
        self.min_valid_support = float(min_valid_support)
        self.min_match_iou = float(min_match_iou)
        self.area_ratio_min = float(area_ratio_min)
        self.area_ratio_max = float(area_ratio_max)
        self.flow_weight = float(np.clip(flow_weight, 0.0, 1.0))
        self.confidence_threshold = float(np.clip(confidence_threshold, 0.0, 1.0))
        self.reset()

    def reset(self):
        self._previous_gray = None
        self._previous_boxes = []
        self._previous_at = None
        self._frame_shape = None

    def refine(self, frame, detections, *, captured_at=None):
        captured_at = time.monotonic() if captured_at is None else float(captured_at)
        height, width = frame.shape[:2]
        scale = min(1.0, self.max_side / max(height, width))
        flow_width = max(8, int(round(width * scale)))
        flow_height = max(8, int(round(height * scale)))
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if gray.shape != (flow_height, flow_width):
            gray = cv2.resize(gray, (flow_width, flow_height), interpolation=cv2.INTER_AREA)

        gap = None if self._previous_at is None else captured_at - self._previous_at
        if (
            self._previous_gray is None
            or self._frame_shape != (height, width)
            or gap is None
            or gap <= 0
            or gap > self.max_gap_s
        ):
            self._store(gray, detections, captured_at, (height, width))
            return detections

        previous_classes = {class_id for class_id, _ in self._previous_boxes}
        current_classes = {detection.class_id for detection in detections}
        if not previous_classes.intersection(current_classes):
            self._store(gray, detections, captured_at, (height, width))
            return detections

        try:
            maps = _estimate_flow_maps(
                self._previous_gray, gray, self.forward_backward_error_px
            )
        except cv2.error:
            self._store(gray, detections, captured_at, (height, width))
            return detections

        scale_x, scale_y = flow_width / width, flow_height / height
        warped_previous = []
        for class_id, bounds in self._previous_boxes:
            previous_mask = self._box_mask(bounds, flow_width, flow_height, scale_x, scale_y)
            warped, support = _warp_binary_mask(previous_mask, maps)
            previous_area = int(np.count_nonzero(previous_mask))
            warped_area = int(np.count_nonzero(warped))
            area_ratio = warped_area / previous_area if previous_area else 0.0
            if (
                support < self.min_valid_support
                or not self.area_ratio_min <= area_ratio <= self.area_ratio_max
            ):
                continue
            x, y, box_width, box_height = cv2.boundingRect(warped)
            if box_width and box_height:
                warped_previous.append(
                    (class_id, (x, y, x + box_width, y + box_height))
                )

        candidates = []
        for current_index, detection in enumerate(detections):
            current_bounds = self._to_flow_bounds(
                detection.bounds, width, height, flow_width, flow_height
            )
            for previous_index, (class_id, previous_bounds) in enumerate(warped_previous):
                if class_id != detection.class_id:
                    continue
                overlap = self._box_iou(current_bounds, previous_bounds)
                if overlap >= self.min_match_iou:
                    candidates.append((overlap, current_index, previous_index, previous_bounds))

        matched_current, matched_previous = set(), set()
        flow_bounds_by_detection = {}
        for overlap, current_index, previous_index, flow_bounds in sorted(
            candidates, reverse=True
        ):
            if current_index in matched_current or previous_index in matched_previous:
                continue
            matched_current.add(current_index)
            matched_previous.add(previous_index)
            flow_bounds_by_detection[current_index] = flow_bounds

        refined = []
        for index, detection in enumerate(detections):
            flow_bounds = flow_bounds_by_detection.get(index)
            if (
                flow_bounds is None
                or detection.confidence >= self.confidence_threshold
                or self.flow_weight == 0
            ):
                refined.append(detection)
                continue
            flow_in_frame = (
                flow_bounds[0] / scale_x,
                flow_bounds[1] / scale_y,
                flow_bounds[2] / scale_x,
                flow_bounds[3] / scale_y,
            )
            weight = self.flow_weight
            bounds = tuple(
                int(round((1.0 - weight) * current + weight * flowed))
                for current, flowed in zip(detection.bounds, flow_in_frame)
            )
            x1 = max(0, min(width - 1, bounds[0]))
            y1 = max(0, min(height - 1, bounds[1]))
            x2 = max(x1 + 1, min(width, bounds[2]))
            y2 = max(y1 + 1, min(height, bounds[3]))
            refined.append(
                type(detection)(
                    detection.class_id,
                    detection.confidence,
                    (x1, y1, x2, y2),
                    detection.polygon,
                )
            )

        self._store(gray, detections, captured_at, (height, width))
        return refined

    @staticmethod
    def _box_mask(bounds, width, height, scale_x, scale_y):
        x1, y1, x2, y2 = bounds
        x1 = max(0, min(width - 1, int(round(x1 * scale_x))))
        y1 = max(0, min(height - 1, int(round(y1 * scale_y))))
        x2 = max(x1, min(width - 1, int(round(x2 * scale_x))))
        y2 = max(y1, min(height - 1, int(round(y2 * scale_y))))
        mask = np.zeros((height, width), dtype=np.uint8)
        cv2.rectangle(mask, (x1, y1), (x2, y2), 1, thickness=cv2.FILLED)
        return mask

    @staticmethod
    def _to_flow_bounds(bounds, width, height, flow_width, flow_height):
        scale_x, scale_y = flow_width / width, flow_height / height
        return (
            int(round(bounds[0] * scale_x)),
            int(round(bounds[1] * scale_y)),
            int(round(bounds[2] * scale_x)),
            int(round(bounds[3] * scale_y)),
        )

    @staticmethod
    def _box_iou(left, right):
        intersection_width = max(0, min(left[2], right[2]) - max(left[0], right[0]))
        intersection_height = max(0, min(left[3], right[3]) - max(left[1], right[1]))
        intersection = intersection_width * intersection_height
        left_area = max(0, left[2] - left[0]) * max(0, left[3] - left[1])
        right_area = max(0, right[2] - right[0]) * max(0, right[3] - right[1])
        union = left_area + right_area - intersection
        return float(intersection / union) if union else 0.0

    def _store(self, gray, detections, captured_at, frame_shape):
        self._previous_gray = gray
        self._previous_boxes = [
            (detection.class_id, detection.bounds) for detection in detections
        ]
        self._previous_at = captured_at
        self._frame_shape = frame_shape
