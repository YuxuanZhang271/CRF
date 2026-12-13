#!/usr/bin/env python3
"""Record clean calibration video using the system's camera configuration."""

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import time

import cv2

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scope.capture import open_camera
from utilities.config import load_flex_endo_settings
from utilities.constants import PROJECT_ROOT


DEFAULT_DELAY = 5.
DEFAULT_SECONDS = 60.


def record(output, *, index=None, delay=DEFAULT_DELAY, seconds=DEFAULT_SECONDS, preview=True):
    settings = load_flex_endo_settings()
    if index is None:
        index = settings.camera_index
    output = Path(output)
    if output.exists() or output.with_suffix('.json').exists():
        raise ValueError(f'Refusing to overwrite recording: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    capture, writer = None, None
    frames = 0
    started = None
    try:
        capture = open_camera(index, settings.camera_width, settings.camera_height,
                              settings.camera_fps, settings.camera_fourcc)
        ok, frame = capture.read()
        if not ok:
            raise RuntimeError('Camera did not return an initial frame.')
        height, width = frame.shape[:2]
        fps = capture.get(cv2.CAP_PROP_FPS)
        fps = fps if math.isfinite(fps) and fps > 0 else settings.camera_fps
        ready_at = time.monotonic() + delay
        print(f'Camera {index}: {width}x{height}, {fps:g} FPS. '
              f'Recording starts in {delay:g}s, then stops after {seconds:g}s.', flush=True)
        print('Move and tilt the whole board across the image, including the edges. '
              'Keep it sharp and fully visible. Q/Esc or Ctrl+C stops recording.', flush=True)
        while True:
            if frame.shape[:2] != (height, width):
                raise RuntimeError('Camera resolution changed during recording.')
            now = time.monotonic()
            if started is None and now >= ready_at:
                writer = cv2.VideoWriter(str(output), cv2.VideoWriter_fourcc(*'MJPG'), fps, (width, height))
                if not writer.isOpened():
                    raise RuntimeError(f'Could not create MJPG video: {output}')
                started = now
                print(f'Recording for {seconds:g}s → {output}', flush=True)
            if started is not None:
                if now - started >= seconds:
                    break
                writer.write(frame)  # Save only clean frames after the countdown.
                frames += 1
            if preview:
                view = cv2.resize(frame, (min(width, 900), round(height * min(width, 900) / width)))
                label = (f'Starts in {max(0., ready_at - now):.1f}s' if started is None else
                         f'REC {seconds - (now - started):.1f}s left | {frames} frames')
                cv2.putText(view, f'{label} | Q/Esc to stop', (15, 30),
                            cv2.FONT_HERSHEY_SIMPLEX, .7, (0, 255, 0), 2)
                cv2.imshow('CRF calibration recording', view)
                if cv2.waitKey(1) & 0xff in (27, ord('q'), ord('Q')):
                    break
            ok, frame = capture.read()
            if not ok:
                raise RuntimeError('Camera stopped returning frames.')
    except KeyboardInterrupt:
        pass
    finally:
        if writer is not None:
            writer.release()
        if capture is not None:
            capture.release()
        if preview:
            cv2.destroyAllWindows()
        if frames:
            metadata = {'camera_index': index, 'image_size': [width, height], 'fps': fps,
                        'capture_fourcc': settings.camera_fourcc, 'video_fourcc': 'MJPG', 'frames': frames,
                        'delay_s': delay, 'requested_duration_s': seconds,
                        'elapsed_s': time.monotonic() - started,
                        'created_utc': datetime.now(timezone.utc).isoformat()}
            output.with_suffix('.json').write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
            print(f'Saved {frames} clean frames to {output}', flush=True)
    if not frames:
        raise RuntimeError('No frames were recorded.')
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=PROJECT_ROOT / 'calibration' / 'videos' /
                        f'calibration-{datetime.now():%Y%m%d-%H%M%S}.avi')
    parser.add_argument('--camera-index', type=int, help='Override the camera index in the active profile')
    parser.add_argument('--delay', type=float, default=DEFAULT_DELAY,
                        help='Countdown before saving frames (default: %(default)g seconds)')
    parser.add_argument('--seconds', type=float, default=DEFAULT_SECONDS,
                        help='Recording duration after countdown (default: %(default)g seconds)')
    parser.add_argument('--no-preview', action='store_true', help='Record without an OpenCV window')
    args = parser.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error('--seconds must be positive and finite')
    if not math.isfinite(args.delay) or args.delay < 0:
        parser.error('--delay must be nonnegative and finite')
    if args.output.suffix.lower() != '.avi':
        parser.error('--output must have an .avi extension (MJPG)')
    try:
        record(args.output, index=args.camera_index, delay=args.delay,
               seconds=args.seconds, preview=not args.no_preview)
    except (OSError, RuntimeError, ValueError, cv2.error) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
