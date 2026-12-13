#!/usr/bin/env python3
"""Estimate intrinsics from clean video of a GP700-50-12x9 chessboard."""

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

import cv2
import numpy as np

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scope.intrinsics import Intrinsics
from utilities.config import load_flex_endo_settings


def object_points(columns=11, rows=8, square_mm=50.):
    points = np.zeros((columns * rows, 3), np.float32)
    points[:, :2] = np.mgrid[:columns, :rows].T.reshape(-1, 2) * square_mm
    return points


def solve(corners, size, *, columns=11, rows=8, square_mm=50., model='pinhole'):
    objects = [object_points(columns, rows, square_mm) for _ in corners]
    if model == 'fisheye':
        objects = [p.astype(np.float64).reshape(1, -1, 3) for p in objects]
        corners = [p.astype(np.float64).reshape(1, -1, 2) for p in corners]
        # OpenCV 5 moved fisheye calibration flags to the top-level module.
        flags = cv2.fisheye if hasattr(cv2.fisheye, 'CALIB_FIX_SKEW') else cv2
        rms, matrix, distortion, rotations, translations = cv2.fisheye.calibrate(
            objects, corners, size, np.eye(3), np.zeros((4, 1)),
            flags=flags.CALIB_RECOMPUTE_EXTRINSIC | flags.CALIB_FIX_SKEW,
            criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 100, 1e-7))
        project = cv2.fisheye.projectPoints
    else:
        rms, matrix, distortion, rotations, translations = cv2.calibrateCamera(
            objects, corners, size, None, None)
        project = cv2.projectPoints
    errors = []
    for points, detected, rotation, translation in zip(objects, corners, rotations, translations):
        predicted, _ = project(points, rotation, translation, matrix, distortion)
        delta = predicted.reshape(-1, 2) - detected.reshape(-1, 2)
        errors.append(float(np.sqrt(np.mean(np.sum(delta * delta, axis=1)))))
    if not (np.isfinite(rms) and np.isfinite(matrix).all() and np.isfinite(distortion).all()):
        raise ValueError('Calibration failed to produce finite parameters. Record more varied views.')
    return rms, matrix, distortion, errors


def calibrate(video, *, columns=11, rows=8, square_mm=50., model='pinhole',
              sample_seconds=.5, min_views=15, max_views=80, max_error=1.5):
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        capture.release()
        raise ValueError(f'Could not open calibration video: {video}')
    views, indices = [], []
    size = None
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError('Video has no valid frame rate.')
        stride = max(1, round(fps * sample_seconds))
        frame_index = 0
        while len(views) < max_views:
            ok, frame = capture.read()
            if not ok:
                break
            current_size = (frame.shape[1], frame.shape[0])
            if size is not None and current_size != size:
                raise ValueError('Video resolution changed during calibration.')
            size = current_size
            frame_index += 1
            if (frame_index - 1) % stride:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            found, corners = cv2.findChessboardCornersSB(
                gray, (columns, rows), flags=cv2.CALIB_CB_NORMALIZE_IMAGE)
            if not found:
                continue
            # Reject near-identical views, including a reversed board ordering.
            points = corners.reshape(-1, 2)
            threshold = .015 * math.hypot(*size)
            if any(min(np.sqrt(np.mean(np.sum((points - old.reshape(-1, 2)) ** 2, axis=1))),
                       np.sqrt(np.mean(np.sum((points[::-1] - old.reshape(-1, 2)) ** 2, axis=1))))
                   < threshold for old in views):
                continue
            views.append(corners)
            indices.append(frame_index - 1)
            print(f'Accepted view {len(views)}/{max_views} at frame {frame_index - 1}', flush=True)
    finally:
        capture.release()
    if len(views) < min_views:
        raise ValueError(f'Found only {len(views)} distinct complete boards; need {min_views}. '
                         'Record more positions/tilts and check --columns/--rows (inner corners).')
    rejected = []
    while True:
        rms, matrix, distortion, errors = solve(views, size, columns=columns, rows=rows,
                                               square_mm=square_mm, model=model)
        worst = int(np.argmax(errors))
        if errors[worst] <= max_error:
            break
        if len(views) <= min_views:
            raise ValueError(f'View reprojection error {errors[worst]:.3f}px exceeds {max_error:g}px. '
                             'Record sharper, more varied views or choose the appropriate lens model.')
        rejected.append({'frame': indices.pop(worst), 'rms_px': errors[worst]})
        views.pop(worst)
    if matrix[0, 0] <= 0 or matrix[1, 1] <= 0:
        raise ValueError('Invalid focal length; record more varied board poses.')
    return {'schema_version': 1, 'created_utc': datetime.now(timezone.utc).isoformat(),
            'model': model, 'image_size': list(size), 'camera_matrix': matrix.tolist(),
            'dist_coeffs': distortion.reshape(-1).tolist(), 'rms_px': float(rms),
            'board': {'name': 'GP700-50-12x9', 'inner_corners': [columns, rows],
                      'square_size_mm': square_mm},
            'source_video': str(Path(video).resolve()), 'views_used': len(views),
            'per_view_errors': [{'frame': i, 'rms_px': e} for i, e in zip(indices, errors)],
            'rejected_views': rejected}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--output', type=Path, help='Default: camera.intrinsics_path in the active profile')
    parser.add_argument('--columns', type=int, default=11, help='Inner corner columns (12 squares → 11)')
    parser.add_argument('--rows', type=int, default=8, help='Inner corner rows (9 squares → 8)')
    parser.add_argument('--square-mm', type=float, default=50.)
    parser.add_argument('--model', choices=('pinhole', 'fisheye'), default='pinhole')
    parser.add_argument('--sample-seconds', type=float, default=.5)
    parser.add_argument('--min-views', type=int, default=15)
    parser.add_argument('--max-views', type=int, default=80)
    parser.add_argument('--max-error', type=float, default=1.5, help='Maximum per-view RMS error in pixels')
    args = parser.parse_args(argv)
    if (args.columns < 3 or args.rows < 3 or args.min_views < 10 or args.max_views < args.min_views or
            any(not math.isfinite(n) or n <= 0 for n in
                (args.square_mm, args.sample_seconds, args.max_error))):
        parser.error('Use positive finite sizes/interval/error, at least 3x3 corners, and 10 <= min-views <= max-views.')
    if args.output is None:
        try:
            args.output = load_flex_endo_settings().camera_intrinsics_path
        except ValueError as error:
            parser.error(str(error))
    if args.output.resolve() in (args.video.resolve(), args.video.with_suffix('.json').resolve()):
        parser.error('--output must differ from the input video and its metadata JSON')
    try:
        data = calibrate(args.video, columns=args.columns, rows=args.rows, square_mm=args.square_mm,
                         model=args.model, sample_seconds=args.sample_seconds, min_views=args.min_views,
                         max_views=args.max_views, max_error=args.max_error)
        sidecar = args.video.with_suffix('.json')
        if sidecar.is_file():
            data['capture'] = json.loads(sidecar.read_text(encoding='utf-8'))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        # Validate an independent candidate and close it before replacement on Windows.
        candidate = NamedTemporaryFile(mode='w', encoding='utf-8', dir=args.output.parent,
                                      suffix='.json.tmp', delete=False)
        temporary = Path(candidate.name)
        try:
            with candidate:
                json.dump(data, candidate, indent=2, allow_nan=False)
                candidate.write('\n')
            Intrinsics(temporary).prepare()
            temporary.replace(args.output)
        finally:
            temporary.unlink(missing_ok=True)
        print(f'Saved {data["views_used"]} views, RMS {data["rms_px"]:.3f}px → {args.output}')
        print('Restart CRF, then click ORIGINAL at the camera view to enable correction. '
              'Inspect straight lines and edges before using the calibration.')
    except (OSError, ValueError, cv2.error) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
