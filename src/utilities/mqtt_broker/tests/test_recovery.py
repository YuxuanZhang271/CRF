"""Windows MQTT recovery using a simulated clock and gateway. No ROS imports."""

import unittest

from utilities.mqtt_broker.session import COMMAND, DEVICE, HEARTBEAT, QUERY, RESPONSE, RemoteTasks


def packet(kind, sequence, data, body):
    return dict(Device=DEVICE, type=kind, timestamp=1, sequenceId=sequence, data=data, body=body)


def heartbeat(sequence):
    return packet('Heartbeat', sequence, {}, {})


def response(command, state='SUCCEEDED', event=2, code='OK', **result):
    body = dict(action=command['body']['action'], eventSeq=event, state=state,
                code=code, message=code, result=result)
    return packet('Response', command['sequenceId'], {'requestId': command['data']['requestId']}, body)


def error(command, code):
    return packet('Error', command['sequenceId'], {'requestId': command['data']['requestId']},
                  dict(code=code, message=code))


def confirmed(command, event=2):
    return response(command, event=event, stopped=True, motion_state='STOPPED',
                    gripperReleased=True, releaseAck='RELEASE_DONE', releaseStampNs=42)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.remote = RemoteTasks(clock=lambda: self.now)
        self.sent = []
        self.connect()

    def connect(self):
        self.remote.link('Waiting')
        self.remote.receive(HEARTBEAT, heartbeat(0))

    def pump(self, seconds=0):
        self.now += seconds
        self.remote.pump(lambda topic, msg: self.sent.append((topic, msg)))

    def stop(self):
        self.remote.request_stop()
        self.pump()
        self.assertEqual(self.sent[-1][0], COMMAND)
        return self.sent[-1][1]

    def assert_blocked(self):
        snapshot = self.remote.snapshot()
        self.assertTrue(snapshot['busy'])
        with self.assertRaises(RuntimeError):
            self.remote.reserve(1, None, snapshot['revision'])

    def test_timeout_only_queries_original_stop_and_accepts_late_confirmation(self):
        stop = self.stop()
        self.pump(7)
        self.assert_blocked()
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'UNKNOWN')
        topic, query = self.sent[-1]
        self.assertEqual((topic, query['type'], query['body']), (QUERY, 'Query', {}))
        self.assertEqual(query['data'], stop['data'])
        self.assertEqual(query['sequenceId'], stop['sequenceId'])
        self.remote.receive(RESPONSE, error(stop, 'PENDING'))
        self.remote.receive(RESPONSE, confirmed(stop))
        self.pump(20)
        self.assertFalse(self.remote.snapshot()['busy'])
        self.assertEqual(len(self.sent), 2)

    def test_missing_stop_record_stops_polling_but_does_not_confirm(self):
        stop = self.stop()
        self.pump(7)
        self.remote.receive(RESPONSE, error(stop, 'NOT_FOUND'))
        self.connect()
        for _ in range(6):
            self.pump(10)
        self.assertEqual([topic for topic, _ in self.sent], [COMMAND, QUERY])
        self.assert_blocked()
        self.assertIn('NOT_FOUND', self.remote.snapshot()['stop']['message'])
        newer = self.stop()
        self.assertNotEqual(stop['data'], newer['data'])
        self.remote.receive(RESPONSE, confirmed(stop))
        self.assert_blocked()
        self.remote.receive(RESPONSE, confirmed(newer))
        self.assertFalse(self.remote.snapshot()['busy'])

    def test_reconnect_queries_are_bounded_and_never_replay_stop(self):
        stop = self.stop()
        self.remote.link('Reconnecting')
        self.remote.request_stop()  # Offline clicks cannot clear an outstanding STOP.
        self.connect()
        for _ in range(9):
            self.pump(7)
        self.assertEqual([topic for topic, _ in self.sent], [COMMAND, QUERY, QUERY, QUERY])
        self.assert_blocked()
        self.remote.receive(RESPONSE, confirmed(stop))
        self.assertFalse(self.remote.snapshot()['busy'])

    def test_invalid_or_stale_confirmation_never_unlocks(self):
        stop = self.stop()
        self.remote.receive(RESPONSE, response(stop, 'RUNNING', 2, 'RELEASING'))
        self.pump(8)
        self.assertEqual(len(self.sent), 1)
        self.remote.receive(RESPONSE, confirmed(stop, 2))
        wrong = confirmed(stop, 3)
        wrong['sequenceId'] += 1
        self.remote.receive(RESPONSE, wrong)
        self.assert_blocked()
        for event, invalid in enumerate([dict(motion_state='MOVING'), dict(releaseStampNs=True),
                                         dict(gripperReleased=False), dict(stopped=False)], 3):
            bad = confirmed(stop, event)
            bad['body']['result'].update(invalid)
            self.remote.receive(RESPONSE, bad)
            self.assert_blocked()
        self.remote.receive(RESPONSE, confirmed(stop, 7))
        self.assertFalse(self.remote.snapshot()['busy'])

    def test_rejection_cannot_be_cleared_by_heartbeat(self):
        stop = self.stop()
        self.remote.receive(RESPONSE, response(stop, 'REJECTED', 1, 'BUSY'))
        self.remote.receive(HEARTBEAT, heartbeat(1))
        self.remote.receive(RESPONSE, confirmed(stop))
        self.pump(10)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'REJECTED')
        self.assert_blocked()

    def test_missing_action_after_stop_confirmation_cannot_stall_session(self):
        self.remote.reserve(1, None, self.remote.snapshot()['revision'])
        self.pump()
        action = self.sent[-1][1]
        stop = self.stop()
        self.remote.receive(RESPONSE, confirmed(stop))
        self.assert_blocked()  # Original action is still being tracked.
        self.pump(7)
        self.assertEqual(self.sent[-1][1]['data'], action['data'])
        self.remote.receive(RESPONSE, error(action, 'NOT_FOUND'))
        self.pump(15)
        self.assertEqual(len(self.sent), 3)
        self.assertFalse(self.remote.snapshot()['busy'])
        self.assertEqual(self.remote.snapshot()['task']['state'], 'UNKNOWN')

    def test_confirmation_after_not_found_requires_the_same_stop(self):
        stop = self.stop()
        self.pump(7)
        self.remote.receive(RESPONSE, error(stop, 'NOT_FOUND'))
        wrong = confirmed(stop)
        wrong['data']['requestId'] = 'unrelated'
        self.remote.receive(RESPONSE, wrong)
        self.assert_blocked()
        self.remote.receive(RESPONSE, confirmed(stop))
        self.assertFalse(self.remote.snapshot()['busy'])

    def test_missing_give_never_resumes_and_needs_confirmed_stop(self):
        self.remote.reserve(18, 'forceps', self.remote.snapshot()['revision'])
        self.pump()
        action = self.sent[-1][1]
        self.pump(7)
        self.remote.receive(RESPONSE, error(action, 'NOT_FOUND'))
        self.connect()
        self.pump(15)
        self.assertEqual([topic for topic, _ in self.sent], [COMMAND, QUERY])
        self.assert_blocked()
        stop = self.stop()
        self.remote.receive(RESPONSE, confirmed(stop))
        self.remote.receive(RESPONSE, response(action, target='forceps', gripConfirmation='ACTUATOR_ACK'))
        self.pump(10)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.remote.snapshot()['task']['state'], 'UNKNOWN')
        self.assertFalse(self.remote.snapshot()['busy'])
