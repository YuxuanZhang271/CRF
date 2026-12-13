"""Shared OpenCV capture for the application and calibration recorder."""

import logging
import sys

import cv2


CAMERA_INDEX = 0
TARGET_WIDTH = 1504
TARGET_HEIGHT = 1504
TARGET_FPS = 30
FOURCC = "MJPG"

log = logging.getLogger("ScopeCamera")


def _camera_backend(platform_name=None):
    """Return the native OpenCV capture backend for the current platform."""
    platform_name = sys.platform if platform_name is None else platform_name
    if platform_name == "win32":
        return cv2.CAP_DSHOW, "DirectShow"
    if platform_name.startswith("linux"):
        return cv2.CAP_V4L2, "Video4Linux2"
    if platform_name == "darwin":
        return cv2.CAP_AVFOUNDATION, "AVFoundation"
    return cv2.CAP_ANY, "automatic"


def open_camera(index, width=TARGET_WIDTH, height=TARGET_HEIGHT, fps=TARGET_FPS, fourcc=FOURCC):
    backend, backend_name = _camera_backend()
    capture = cv2.VideoCapture(index, backend)
    if not capture.isOpened():
        capture.release()
        raise RuntimeError(f"Could not open camera {index} ({backend_name})")
    capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    capture.set(cv2.CAP_PROP_FPS, fps)
    log.info("Camera %d opened with %s at %.0fx%.0f, %.1f FPS", index, backend_name,
             capture.get(cv2.CAP_PROP_FRAME_WIDTH), capture.get(cv2.CAP_PROP_FRAME_HEIGHT),
             capture.get(cv2.CAP_PROP_FPS))
    return capture
