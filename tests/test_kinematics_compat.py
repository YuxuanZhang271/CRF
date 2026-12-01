"""Real KDL startup and speed-limit regressions, without robot connections."""

import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

import numpy as np
import PyKDL


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from flex_endo_robo.kinematics import (
    EndoscopeKinematics, JOINT_NAMES, _compatible_tree_parser,
)
from flex_endo_robo import ur5_rtde_server as relay


URDF = (ROOT / 'src/flex_endo_robo/ur5_endo_flex.urdf').read_text(encoding='utf-8')


class FixedJointCompatibility(unittest.TestCase):
    def test_modern_fixed_joints_keep_their_names_and_have_no_motion(self):
        # Deliberately expose only the modern enum, even on older test hosts.
        def joint_factory(*args):
            return PyKDL.Joint(*args)
        joint_factory.Fixed = PyKDL.Joint().getType()
        original = Mock()
        parser = SimpleNamespace(_toKdlJoint=original, treeFromString=Mock())
        self.assertIs(_compatible_tree_parser(SimpleNamespace(Joint=joint_factory), parser),
                      parser.treeFromString)
        for kind in ('fixed', 'floating', 'planar', 'unknown'):
            with self.subTest(kind=kind):
                joint = parser._toKdlJoint(SimpleNamespace(type=kind, name='mount'))
                self.assertEqual(joint.getName(), 'mount')
                self.assertEqual(joint.getTypeName(), 'Fixed')
                self.assertTrue(PyKDL.Equal(joint.pose(1.2), PyKDL.Frame.Identity()))
        original.assert_not_called()

    def test_moving_joints_are_delegated_to_the_original_converter(self):
        original = Mock()
        parser = SimpleNamespace(_toKdlJoint=original, treeFromString=Mock())
        modern = SimpleNamespace(Joint=SimpleNamespace(Fixed=object()))
        _compatible_tree_parser(modern, parser)
        for kind in ('revolute', 'continuous', 'prismatic'):
            with self.subTest(kind=kind):
                joint = SimpleNamespace(type=kind, name='moving')
                self.assertIs(parser._toKdlJoint(joint), original.return_value)
                original.assert_called_with(joint)

    def test_legacy_bindings_leave_the_converter_unchanged(self):
        legacy = SimpleNamespace(Joint=SimpleNamespace(**{'None': object()}))
        original = Mock()
        parser = SimpleNamespace(_toKdlJoint=original, treeFromString=Mock())
        _compatible_tree_parser(legacy, parser)
        self.assertIs(parser._toKdlJoint, original)


def reference_fk(joints):
    """Compose URDF transforms independently of the KDL parser and solvers."""
    robot = ET.fromstring(URDF)
    parents = {joint.find('child').attrib['link']: joint for joint in robot.findall('joint')}
    path = []
    child = 'endoscope_link'
    while child != 'base_link':
        joint = parents[child]
        path.append(joint)
        child = joint.find('parent').attrib['link']
    positions = dict(zip(JOINT_NAMES, joints))
    transform = np.eye(4)
    for joint in reversed(path):
        origin = joint.find('origin')
        xyz = np.fromstring(origin.get('xyz', '0 0 0'), sep=' ') if origin is not None else np.zeros(3)
        rpy = np.fromstring(origin.get('rpy', '0 0 0'), sep=' ') if origin is not None else np.zeros(3)
        cr, cp, cy = np.cos(rpy)
        sr, sp, sy = np.sin(rpy)
        fixed = np.eye(4)
        fixed[:3, :3] = [
            [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
            [-sp, cp * sr, cp * cr],
        ]
        fixed[:3, 3] = xyz
        transform = transform @ fixed
        if joint.get('type') in ('revolute', 'continuous'):
            axis = np.fromstring(joint.find('axis').get('xyz'), sep=' ')
            axis /= np.linalg.norm(axis)
            x, y, z = axis
            cross = np.array([[0., -z, y], [z, 0., -x], [-y, x, 0.]])
            angle = positions[joint.get('name')]
            moving = np.eye(4)
            moving[:3, :3] = (np.eye(3) + math.sin(angle) * cross
                              + (1. - math.cos(angle)) * (cross @ cross))
            transform = transform @ moving
    return transform


class RealKinematics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kin = EndoscopeKinematics('base_link', 'endoscope_link', (0., 0., -.30),
                                     (0., 0., .20195))
        if not cls.kin.setup_from_urdf(URDF):
            raise AssertionError('The actual CRF URDF must build successfully with installed PyKDL')

    def test_both_chains_keep_the_six_rtde_joints_in_order(self):
        for chain in (self.kin.chain, self.kin.flex_base_chain):
            self.assertEqual(chain.getNrOfJoints(), 6)
            names = [chain.getSegment(i).getJoint().getName()
                     for i in range(chain.getNrOfSegments())
                     if chain.getSegment(i).getJoint().getTypeName() != 'Fixed']
            self.assertEqual(names, JOINT_NAMES)

    def test_forward_kinematics_matches_independent_urdf_composition(self):
        for q in (np.zeros(6), np.array([0., -1.5, 1.2, -.8, -1.3, 0.]),
                  np.array([.2, -1.1, .7, -.8, .3, -.5])):
            with self.subTest(q=q):
                expected = reference_fk(q)
                rotation, position = self.kin.fk_matrix(q)
                np.testing.assert_allclose(rotation, expected[:3, :3], atol=1e-12)
                np.testing.assert_allclose(position, expected[:3, 3], atol=1e-12)

    def test_tip_speed_limit_remains_effective(self):
        rng = np.random.default_rng(8123)
        seconds, linear_limit = .008, .025
        for _ in range(12):
            start = rng.uniform(-math.pi, math.pi, 6)
            target = start + rng.uniform(-.2, .2, 6)
            limited = self.kin.limit_tip_step(start, target, seconds, linear_limit)
            def tip(q):
                rotation, position = self.kin.fk_matrix(q)
                return position + rotation @ self.kin.tip_local
            distance = np.linalg.norm(tip(limited) - tip(start))
            self.assertLessEqual(distance, linear_limit * seconds + 1e-10)
            self.assertLess(np.linalg.norm(limited - start), np.linalg.norm(target - start))

    def test_invalid_joint_order_prevents_any_robot_connection(self):
        bad_urdf = URDF.replace('name="shoulder_pan_joint"', 'name="wrong_joint"')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'invalid.urdf'
            path.write_text(bad_urdf, encoding='utf-8')
            with patch('rtde_control.RTDEControlInterface') as control, \
                    patch('rtde_receive.RTDEReceiveInterface') as receive, \
                    patch.object(relay.socket, 'socket') as socket:
                with self.assertRaisesRegex(RuntimeError, 'tip kinematics are required'):
                    with relay.open_relay('unused', '127.0.0.1', 0, urdf_path=path):
                        self.fail('Invalid kinematics must not open a relay')
                control.assert_not_called()
                receive.assert_not_called()
                socket.assert_not_called()


if __name__ == '__main__':
    unittest.main()
