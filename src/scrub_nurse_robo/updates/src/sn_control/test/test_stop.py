from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from rclpy.task import Future

from sn_control.stop import StopRelease, StopWindow


def test_no_stopped_result_from_stale_motion_or_repeated_sample():
    w = StopWindow()
    feedback = NS(cfg=dict(stop_settle_sec=.2, feedback_timeout_sec=.25),
                  joint_velocities=[0.]*6, joint_stamp=0, actual_stopped=lambda now: True)
    assert not w.sample(feedback, 0.)
    assert not w.sample(feedback, 1.)
    feedback.joint_stamp = 500_000_000
    assert not w.sample(feedback, 1.5)
    feedback.actual_stopped = lambda now: False
    assert not w.sample(feedback, 1.6)
    feedback.actual_stopped = lambda now: True
    feedback.joint_stamp = 700_000_000
    assert not w.sample(feedback, 1.7)
    feedback.joint_stamp = 910_000_000
    assert w.sample(feedback, 1.91)


def test_inflight_goal_and_cancel_rejection_block_success(monkeypatch):
    from threading import Event, Lock
    from sn_control.stop import CommandIngress
    import sn_control.stop as stop

    ingress = object.__new__(CommandIngress)
    ingress.blocked = Event()
    ingress.blocked.set()
    ingress.lock = Lock()
    ingress.window = StopWindow()
    ingress.release = StopRelease('req')
    ingress.active_goals = {b'goal'}
    ingress.terminal = []
    ingress.request_stamp = 0
    reply = NS(return_code=1, goals_canceling=[NS(goal_id=NS(uuid=b'goal'))])
    future = NS(done=lambda: True, exception=lambda: None, result=lambda: reply)
    ingress.pending = {'req': (NS(request_id='req'), future, 0.)}
    sent = []
    release = Future()
    client = NS(service_is_ready=lambda: True, call_async=Mock(return_value=release))
    feedback = NS(cfg=dict(stop_settle_sec=.2, feedback_timeout_sec=.25, release_service_timeout_sec=10.),
                  active=False, release_client=client,
                  joint_velocities=[0.]*6, joint_stamp=1, actual_stopped=lambda now: True)
    ingress.robot = NS(interrupt_workflow=lambda: None, delivery_tracker=feedback,
                       grasp_motion=NS(active=False), EXECUTING='', motion_uncertain=False,
                       held_tool='forceps', get_clock=lambda: NS(now=lambda: NS(nanoseconds=feedback.joint_stamp)),
                       interrupted_id='old', publish_arm_task_event=lambda *event: sent.append(event))
    clock = [0.]
    monkeypatch.setattr(stop, 'monotonic', lambda: clock[0])

    def step():
        feedback.joint_stamp += 210000000
        clock[0] += .21
        ingress.poll()

    step()
    step()
    reply.return_code = 0
    step()
    step()
    assert not sent
    ingress.active_goals.clear()
    ingress.terminal.append(b'goal')
    step()
    assert not sent
    client.call_async.assert_not_called()
    step()
    step()
    assert ingress.blocked.is_set() and ingress.robot.held_tool == 'forceps'
    assert [e[2] for e in sent] == ['RELEASING']
    release.set_result(NS(success=True, message='RELEASE_DONE'))
    step()
    client.call_async.assert_called_once()
    assert not ingress.blocked.is_set()
    assert ingress.robot.held_tool is None
    assert sent[-1][1] == 'SUCCEEDED' and sent[-1][-1]['canceledRequestId'] == 'old'
    assert sent[-1][-1]['gripperReleased'] is True and sent[-1][-1]['releaseAck'] == 'RELEASE_DONE'


def release_rig():
    client = NS(service_is_ready=lambda: True, call_async=Mock(side_effect=lambda req: Future()))
    return NS(held_tool='clip', get_clock=lambda: NS(now=lambda: NS(nanoseconds=123)),
              delivery_tracker=NS(cfg=dict(release_service_timeout_sec=10.), release_client=client))


@pytest.mark.parametrize('failure', ['timeout', 'unavailable', 'error', 'wrong_ack', 'exception'])
def test_unconfirmed_release_keeps_hold_record_and_does_not_repeat(failure):
    robot = release_rig()
    release = StopRelease('stop')
    client = robot.delivery_tracker.release_client
    if failure == 'unavailable':
        client.service_is_ready = lambda: False
    release.poll(robot, 1.)
    if failure == 'error':
        release.future.set_result(NS(success=False, message='serial error'))
    if failure == 'wrong_ack':
        release.future.set_result(NS(success=True, message='RESET_DONE'))
    if failure == 'exception':
        release.future.set_exception(RuntimeError('lost'))
    release.poll(robot, 11.)
    release.poll(robot, 12.)
    assert release.error and release.stamp is None and robot.held_tool == 'clip'
    assert client.call_async.call_count == (0 if failure == 'unavailable' else 1)


def test_busy_before_serial_write_retries_and_releases_even_without_hold_record():
    robot = release_rig()
    robot.held_tool = None
    release = StopRelease('stop')
    release.poll(robot, 1.)
    release.future.set_result(NS(success=False, message='Gripper is busy'))
    release.poll(robot, 1.05)
    release.poll(robot, 1.25)
    release.future.set_result(NS(success=True, message='RELEASE_DONE'))
    release.poll(robot, 1.3)
    assert release.stamp == 123 and robot.delivery_tracker.release_client.call_async.call_count == 2


def test_stop_reuses_release_already_started_by_delivery():
    robot = release_rig()
    future = Future()
    release = StopRelease('stop', future)
    release.poll(robot, 1.)
    future.set_result(NS(success=True, message='RELEASE_DONE'))
    release.poll(robot, 1.5)
    assert release.stamp == 123 and robot.held_tool is None
    robot.delivery_tracker.release_client.call_async.assert_not_called()


def test_late_release_ack_resolves_timeout_without_another_command():
    robot = release_rig()
    release = StopRelease('stop')
    release.poll(robot, 1.)
    release.poll(robot, 12.)
    assert release.error and robot.held_tool == 'clip'
    release.future.set_result(NS(success=True, message='RELEASE_DONE'))
    release.poll(robot, 13.)
    assert not release.error and release.stamp == 123 and robot.held_tool is None
    robot.delivery_tracker.release_client.call_async.assert_called_once()
