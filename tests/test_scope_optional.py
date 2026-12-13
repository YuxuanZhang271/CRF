from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from scope.camera import CameraFeed


class ScopeDisabledTests(unittest.TestCase):
    def setUp(self):
        self.camera = CameraFeed(vision_enabled=False)

    def test_camera_status_keeps_preview_but_reports_vision_disabled(self):
        state = self.camera.status()

        self.assertFalse(state['scope_enabled'])
        self.assertEqual(state['vision_status'], 'disabled')
        self.assertEqual(state['categories'], [])
        self.assertEqual(state['stage']['status'], 'inactive')

    def test_vision_operations_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'SCOPE vision is disabled'):
            self.camera.select_mode('full')
        with self.assertRaisesRegex(ValueError, 'SCOPE vision is disabled'):
            self.camera.select_category(0)
        with self.assertRaisesRegex(ValueError, 'SCOPE vision is disabled'):
            self.camera.select_flow(False)
        with self.assertRaisesRegex(ValueError, 'Tracking requires SCOPE vision'):
            self.camera.wait_for_observation(0, 0)

    def test_enter_starts_capture_without_inference_workers(self):
        self.camera._capture_worker.start = Mock()
        self.camera._worker.start = Mock()
        self.camera._stage_worker.start = Mock()

        self.camera.__enter__()

        self.camera._capture_worker.start.assert_called_once_with()
        self.camera._worker.start.assert_not_called()
        self.camera._stage_worker.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
