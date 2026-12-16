"""Offline checks for the Ubuntu source overlay. No ROS imports or launches."""
import ast
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from scrub_nurse_robo.prepare_workspace import HERE, prepare
from scrub_nurse_robo.ros2_ws.install_streaming import integrate


class ObserverLaunchTest(unittest.TestCase):
    def test_snapshot_and_checkpoint_preservation(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            root = repo / 'src/scrub_nurse_robo'
            for layer in ('ros2_ws', 'updates'):
                package = root / layer / 'src/sn_control'
                package.mkdir(parents=True)
                (package / 'node.py').write_text(layer)
            for name in ('vision', 'streaming', 'rtmpose'):
                (root / 'ros2_ws' / f'requirements-{name}.txt').touch()
            (root / 'ros2_ws/src/sn_control/package.xml').touch()
            (root / 'ros2_ws/src/sn_hand_detect').mkdir()
            model = repo / 'models/scrub-nurse/hand_landmarker.task'
            model.parent.mkdir(parents=True)
            model.write_bytes(b'local')
            workspace = prepare(root)
            self.assertEqual((workspace / 'src/sn_control/node.py').read_text(), 'updates')
            self.assertTrue((workspace / 'src/sn_control/package.xml').is_file())
            self.assertEqual((root / 'ros2_ws/src/sn_control/node.py').read_text(), 'ros2_ws')
            self.assertEqual((workspace / 'src/sn_hand_detect/models' / model.name).read_bytes(), b'local')
            with self.assertRaises(FileExistsError):
                prepare(root)

    def test_single_observer_and_legacy_installer_guard(self):
        source = (HERE / 'updates/src/sn_bringup/bringup/full_system.launch.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        observers = [call for call in ast.walk(tree) if isinstance(call, ast.Call)
                     and isinstance(call.func, ast.Name) and call.func.id == 'ExecuteProcess'
                     and 'utilities.scrub_stream.ros_observer' in ast.unparse(call)]
        self.assertEqual(len(observers), 1)
        for key in ('start_stream', 'align_depth', 'mqtt_host', 'mqtt_port', 'mqtt_tls',
                    'mqtt_ca_file', 'start_mqtt'):
            self.assertIn(f"LaunchConfiguration('{key}')", ast.unparse(observers[0]))
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            launch = workspace / 'install/share/sn_bringup/bringup/full_system.launch.py'
            launch.parent.mkdir(parents=True)
            launch.write_text(source, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'already includes'):
                integrate(workspace, ROOT)
            self.assertEqual(launch.read_text(encoding='utf-8'), source)
