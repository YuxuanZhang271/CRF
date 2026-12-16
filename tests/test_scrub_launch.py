"""Inspect launch actions without executing any driver, node or controller."""
from pathlib import Path
import os
import runpy
import tempfile
import unittest
from unittest.mock import patch

try:
    from launch import LaunchContext
    from launch.actions import DeclareLaunchArgument, ExecuteProcess
    from launch.utilities import perform_substitutions
except ImportError:
    LaunchContext = None


@unittest.skipUnless(LaunchContext, 'Requires a sourced ROS 2 environment')
class ObserverLaunchTest(unittest.TestCase):
    def test_observer_follows_camera_and_gateway(self):
        ws = Path(__file__).resolve().parents[1] / 'src/scrub_nurse_robo/ros2_ws'
        script = ws / 'src/sn_bringup/bringup/full_system.launch.py'
        with tempfile.TemporaryDirectory() as logs, patch.dict(
                os.environ, SN_WORKSPACE_DIR=str(ws), ROS_LOG_DIR=logs):
            def share(name):
                self.assertNotEqual(name, 'wheeltec_mic_aiui')
                return str(ws / 'install' / name / 'share' / name)

            with patch('ament_index_python.packages.get_package_share_directory', side_effect=share):
                desc = runpy.run_path(str(script))['generate_launch_description']()
            context = LaunchContext()
            for action in desc.entities:
                if isinstance(action, DeclareLaunchArgument):
                    action.execute(context)
            self.assertEqual(context.launch_configurations['start_stream'], 'true')
            context.launch_configurations.update(align_depth='true', mqtt_host='192.0.2.42',
                                                 mqtt_port='1884', start_mqtt='false', start_mic='false')
            observers = []
            for action in desc.entities:
                if type(action) is ExecuteProcess:
                    cmd = [perform_substitutions(context, arg) for arg in action.cmd]
                    if 'utilities.scrub_stream.ros_observer' in cmd:
                        observers.append(action)
                        self.assertIn('align_depth:=true', cmd)
                        self.assertIn('mqtt_host:=192.0.2.42', cmd)
                        self.assertIn('mqtt_port:=1884', cmd)
                        self.assertIn('start_mqtt:=false', cmd)
                        self.assertEqual(perform_substitutions(context, action.cwd), str(ws.parents[1]))
            self.assertEqual(len(observers), 1)
            self.assertTrue(observers[0].condition.evaluate(context))
            context.launch_configurations['start_stream'] = 'false'
            self.assertFalse(observers[0].condition.evaluate(context))
