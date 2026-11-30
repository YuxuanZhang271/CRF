"""Hardware-free checks for platform-specific camera backend selection."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from scope import camera


class CameraBackendTests(unittest.TestCase):
    def test_backend_matches_platform(self):
        self.assertEqual(camera._camera_backend("win32"),
                         (camera.cv2.CAP_DSHOW, "DirectShow"))
        self.assertEqual(camera._camera_backend("linux"),
                         (camera.cv2.CAP_V4L2, "Video4Linux2"))
        self.assertEqual(camera._camera_backend("darwin"),
                         (camera.cv2.CAP_AVFOUNDATION, "AVFoundation"))
        self.assertEqual(camera._camera_backend("freebsd"),
                         (camera.cv2.CAP_ANY, "automatic"))

    def test_uses_selected_backend_and_configures_camera(self):
        capture = Mock()
        capture.isOpened.return_value = True
        capture.get.side_effect = [1280., 720., 30.]
        with patch.object(camera, "_camera_backend",
                          return_value=(camera.cv2.CAP_V4L2, "Video4Linux2")), \
                patch.object(camera.cv2, "VideoCapture", return_value=capture) as open_capture:
            result = camera.open_camera(2)

        self.assertIs(result, capture)
        open_capture.assert_called_once_with(2, camera.cv2.CAP_V4L2)
        self.assertEqual(capture.set.call_count, 4)

    def test_releases_camera_and_names_backend_on_open_failure(self):
        capture = SimpleNamespace(isOpened=lambda: False, release=Mock())
        with patch.object(camera, "_camera_backend",
                          return_value=(camera.cv2.CAP_V4L2, "Video4Linux2")), \
                patch.object(camera.cv2, "VideoCapture", return_value=capture):
            with self.assertRaisesRegex(RuntimeError, r"camera 1 \(Video4Linux2\)"):
                camera.open_camera(1)

        capture.release.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
