"""Exercise MQTT task dispatch without starting a ROS node or any hardware."""

import json
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from scipy.spatial.transform import Rotation

from sn_control.sn_control_node_mag import RBT
from sn_control_interfaces.msg import ArmCommand


@pytest.fixture
def arm():
    node = object.__new__(RBT)
    node.stopping = lambda: False
    node.workflow_busy = node.motion_uncertain = False
    node.grasp_motion = NS(active=False)
    node.delivery_tracker = NS(active=False, actual_stopped=lambda now: True,
                               request_start=Mock(return_value=True))
    node.arm_task = None
    node.held_tool = 'forceps'
    node.held_world_rotation = Rotation.from_euler('xyz', [176, 0, 12], degrees=True)
    node.operation_mode = 'release'
    node.supported_targets = {'clip', 'forceps'}
    node.events = []
    node.arm_task_events = NS(publish=node.events.append)
    node.start_grasp = Mock()
    return node


def dispatch(arm, action, target='', ttl=5000):
    arm.arm_task_callback(ArmCommand(request_id=str(len(arm.events)), action=action, target=target,
                                     expires_at_ms=time.time_ns() // 1_000_000 + ttl))
    return arm.events[-1]


@pytest.mark.parametrize('mode', ['release', 'test'])
def test_plain_delivery_uses_current_instrument(arm, mode):
    arm.operation_mode = mode
    assert dispatch(arm, 'deliver').state == 'ACCEPTED'
    arm.delivery_tracker.request_start.assert_called_once_with(release_tool=True, world_rotation=arm.held_world_rotation)
    arm.start_grasp.assert_not_called()


def test_same_instrument_skips_grasp_then_delivers(arm):
    event = dispatch(arm, 'grasp_or_reuse', 'forceps')
    assert [e.state for e in arm.events] == ['ACCEPTED', 'SUCCEEDED']
    assert json.loads(event.result_json) == {'target': 'forceps', 'gripConfirmation': 'HELD_RECORD'}
    assert arm.arm_task is None and not arm.workflow_busy and arm.held_tool == 'forceps'
    arm.start_grasp.assert_not_called()
    arm.delivery_tracker.request_start.assert_not_called()
    assert dispatch(arm, 'deliver', 'forceps').state == 'ACCEPTED'
    arm.delivery_tracker.request_start.assert_called_once_with(release_tool=True, world_rotation=arm.held_world_rotation)


@pytest.mark.parametrize('held', [None, 'clip'])
def test_tool_change_between_steps_blocks_delivery_even_in_test_mode(arm, held):
    arm.operation_mode = 'test'
    assert dispatch(arm, 'grasp_or_reuse', 'forceps').state == 'SUCCEEDED'
    arm.held_tool = held
    assert dispatch(arm, 'deliver', 'forceps').code == 'PRECONDITION_FAILED'
    arm.delivery_tracker.request_start.assert_not_called()


def test_empty_gripper_needs_grasp_before_delivery(arm):
    arm.held_tool = arm.held_world_rotation = None
    assert dispatch(arm, 'deliver').code == 'PRECONDITION_FAILED'
    assert dispatch(arm, 'grasp_or_reuse', 'forceps').state == 'ACCEPTED'
    arm.start_grasp.assert_called_once_with('forceps')
    arm.delivery_tracker.request_start.assert_not_called()


def test_empty_test_delivery_keeps_gripper_unchanged(arm):
    arm.operation_mode = 'test'
    arm.held_tool = arm.held_world_rotation = None
    assert dispatch(arm, 'deliver').state == 'ACCEPTED'
    arm.delivery_tracker.request_start.assert_called_once_with(release_tool=False, world_rotation=None)


def test_mismatch_and_plain_grasp_do_not_replace_held_tool(arm):
    for action, target in [('grasp_or_reuse', 'clip'), ('grasp', 'forceps')]:
        event = dispatch(arm, action, target)
        assert (event.state, event.code) == ('REJECTED', 'PRECONDITION_FAILED')
        assert json.loads(event.result_json)['heldTarget'] == 'forceps'
    arm.start_grasp.assert_not_called()
    arm.delivery_tracker.request_start.assert_not_called()


@pytest.mark.parametrize('action,target', [('grasp_or_reuse', 'forceps'), ('deliver', '')])
def test_held_record_does_not_override_motion_guards(arm, action, target):
    assert dispatch(arm, action, target, ttl=-1).code == 'EXPIRED'
    arm.motion_uncertain = True
    assert dispatch(arm, action, target).code == 'NOT_READY'
    arm.workflow_busy = True
    assert dispatch(arm, action, target).code == 'BUSY'
    arm.stopping = lambda: True
    assert dispatch(arm, action, target).state == 'CANCELED'
    arm.start_grasp.assert_not_called()
    arm.delivery_tracker.request_start.assert_not_called()


@pytest.mark.parametrize('target', ['clip', 'needle_holder', 'curved_grasper'])
@pytest.mark.parametrize('combined', [False, True])
def test_gripper_ack_waits_for_lift_and_restore_before_delivery_or_completion(arm, target, combined):
    arm.pick_target = target
    arm.held_tool = arm.held_world_rotation = None
    arm.pending_delivery_angle = 0. if combined else None
    arm.magnet_targets = {'needle_holder'}
    arm.gripper_servo_targets = {'curved_grasper'}
    arm.get_logger = Mock()
    arm.GripperClient = Mock()
    arm.GripperClient.grasp.return_value = arm.GripperClient.gripper_servo.return_value = {'Success': True}
    arm.execute_delivery = Mock(return_value=True)
    arm.complete_grasp = Mock()
    arm.grasp_motion = NS(phase='approach', start_lift=Mock(return_value=True),
                          startup_rotation=Rotation.from_euler('x', 176, degrees=True))
    arm.grasp_motion_finished(True, 'at pick')
    assert arm.held_tool == target and arm.held_world_rotation is None
    arm.grasp_motion.start_lift.assert_called_once_with()
    arm.execute_delivery.assert_not_called()
    arm.complete_grasp.assert_not_called()
    arm.grasp_motion.phase = 'lift'
    arm.grasp_motion_finished(True, 'lifted and restored')
    assert arm.held_world_rotation is arm.grasp_motion.startup_rotation
    assert arm.GripperClient.grasp.call_count == int(target == 'clip')
    assert arm.GripperClient.gripper_servo.call_count == int(target == 'curved_grasper')
    if combined:
        arm.execute_delivery.assert_called_once_with(0.)
        arm.complete_grasp.assert_not_called()
    else:
        arm.complete_grasp.assert_called_once_with()
        arm.execute_delivery.assert_not_called()


def test_failed_recovery_keeps_held_record_but_cannot_skip_to_tracking(arm):
    arm.held_world_rotation = None
    arm.get_logger = Mock()
    arm.grasp_motion_finished(False, 'lift failed')
    assert arm.held_tool == 'forceps'
    assert dispatch(arm, 'deliver').code == 'NOT_READY'
    assert dispatch(arm, 'grasp_or_reuse', 'forceps').code == 'NOT_READY'
    arm.delivery_tracker.request_start.assert_not_called()
