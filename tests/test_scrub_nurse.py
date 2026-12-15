"""Offline gateway compatibility, including an isolated Mosquitto smoke test."""

from copy import deepcopy
import json
from types import SimpleNamespace as NS
from uuid import uuid4
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from queue import Queue

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from utilities.mqtt_broker.client import ScrubNurse
from utilities.scrub_stream.receiver import Receiver
from utilities.scrub_stream.wire import decode as decode_data
from utilities.mqtt_broker.broker import mosquitto_runtime
from utilities.mqtt_broker.session import COMMAND, DEVICE, HEARTBEAT, QUERY, RESPONSE, RemoteTasks, parse_message


def heartbeat(device, sequence):
    return dict(Device=device, type='Heartbeat', timestamp=1, sequenceId=sequence, data={}, body={})


def decode(payload, device, kind):
    from uuid import UUID
    request = json.loads(payload)
    assert request['Device'] == device and request['type'] == kind
    assert request['timestamp'] > 0 and request['data']['ttlMs'] == 5000
    assert str(UUID(request['data']['requestId'])) == request['data']['requestId']
    if kind == 'Query':
        assert request['body'] == {}
    return request


def packet(request, kind, body):
    return dict(Device=DEVICE, type=kind, timestamp=1, sequenceId=request['sequenceId'],
                data=dict(requestId=request['data']['requestId']), body=body)


def reply(request, state='SUCCEEDED', seq=2, **result):
    return packet(request, 'Response', dict(action=request['body']['action'], eventSeq=seq,
                                            state=state, code='OK', message='test', result=result))


def grasp(request):
    return reply(request, target='forceps', gripConfirmation='ACTUATOR_ACK')


def data_examples():
    # Keep both subscribers compatible with the published v1 wire examples.
    spec = ROOT / 'src/scrub_nurse_robo/ros2_ws/communication_protocol.md'
    packets = {}
    for block in spec.read_text(encoding='utf-8').split('```json')[1:]:
        raw = block.split('```')[0]
        if '"type": "Data"' in raw:
            packet = json.loads(raw)
            packets[packet['data']['stream']] = packet
    return packets


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.remote = Receiver(None, None)
        self.remote.cache.clock = lambda: self.now
        self.examples = data_examples()
        self.state = 'robot'
        self.perception = 'perception'

    def test_examples_and_freshness_are_independent_of_control(self):
        self.assertEqual(set(self.examples), {'robot.state', 'robot.gripper',
                                             'perception.hand', 'perception.instrument'})
        for stream, packet in self.examples.items():
            topic = self.state if stream.startswith('robot.') else self.perception
            self.remote.cache.accept(topic, packet)
        snapshot = self.remote.snapshot()
        self.assertEqual(len(snapshot['telemetry']), 4)
        self.now = .51
        samples = self.remote.snapshot()['telemetry']
        self.assertTrue(samples['robot.state']['stale'])
        self.assertFalse(samples['perception.hand']['stale'])
        self.now = 3
        samples = self.remote.snapshot()['telemetry']
        self.assertIsNone(samples['perception.hand']['body']['pose'])
        self.assertFalse(samples['robot.gripper']['stale'])
        self.assertFalse(samples['perception.instrument']['stale'])
        for channel in ('robot', 'perception'):
            self.remote.cache.clear(channel)
        self.assertFalse(self.remote.snapshot()['telemetry'])
        self.remote.cache.accept(self.state, self.examples['robot.state'])
        self.assertTrue(self.remote.snapshot()['telemetry'])
        self.remote.cache.clear('robot')
        self.assertFalse(self.remote.snapshot()['telemetry'])

    def test_replay_reordering_and_gaps(self):
        packet = self.examples['robot.state']
        self.remote.cache.accept(self.state, packet)
        self.now = 1
        later = deepcopy(packet)
        later['data']['source']['sourceSequence'] += 4
        self.remote.cache.accept(self.state, later)  # Duplicate messageId, even with a new counter.
        self.assertTrue(self.remote.snapshot()['telemetry']['robot.state']['stale'])
        later['data']['messageId'] = str(uuid4())
        self.remote.cache.accept(self.state, later)
        early = deepcopy(packet)
        early['data']['messageId'] = str(uuid4())
        self.remote.cache.accept(self.state, early)
        snapshot = self.remote.snapshot()
        self.assertEqual(snapshot['telemetry']['robot.state']['gaps'], 3)
        self.assertEqual(snapshot['telemetry']['robot.state']['data'], later['data'])

    def test_reject_wrong_topic_schema_and_invalid_body(self):
        packet = self.examples['robot.state']
        self.remote.cache.accept(self.perception, packet)
        for key, value in [('schemaVersion', True), ('messageId', 'bad'), ('stream', []),
                           ('requestId', 0), ('dropped', -1), ('source', {})]:
            self.remote.cache.accept(self.state, dict(packet, data=dict(packet['data'], **{key: value})))
        for key, value in [('jointNames', [None] * 6), ('velocityRadS', [True] * 6),
                           ('positionRad', [0]), ('tcp', {})]:
            self.remote.cache.accept(self.state, dict(packet, body=dict(packet['body'], **{key: value})))
        hand = self.examples['perception.hand']
        self.remote.cache.accept(self.perception, dict(hand, body=dict(hand['body'], visible=False)))
        self.assertFalse(self.remote.snapshot()['telemetry'])

    def test_limits_and_console(self):
        packet = self.examples['robot.state']
        raw = json.dumps(packet).encode().ljust(65536)
        self.assertIsNone(parse_message(raw))
        self.assertEqual(decode_data(raw.decode()), packet)
        with self.assertRaises(ValueError):
            decode_data(raw.decode() + ' ')
        console = offline_console()
        msg = NS(topic='/device/scrub-nurse/v1/telemetry/state', retain=False, qos=1, payload=raw)
        console.on_message(None, None, msg)
        self.assertFalse(console.snapshot(0)['samples'])
        self.assertTrue(console.streams.receive('robot', raw.decode()))
        self.assertFalse(console.streams.receive('robot', raw.decode()))
        self.assertEqual(console.snapshot(0)['samples']['robot.state']['body'], packet['body'])
        console.set_connection(False, 'offline')
        self.assertTrue(console.snapshot(0)['samples'])  # Separate transports.


def offline_console():
    from utilities.mqtt_broker.standalone.console import Console
    console = Console(NS(mqtt_host='127.0.0.1', mqtt_port=1883, mqtt_tls=False))
    console.connected = True
    console.client = NS(is_connected=lambda: True, publish=lambda *args, **kwargs: NS(rc=0))
    return console


class ConsoleTests(unittest.TestCase):
    def test_give_delivers_once_and_never_resumes_after_interruption(self):
        for case in ('success', 'stop', 'timeout', 'disconnect', 'wrong_tool', 'no_ack',
                     'FAILED', 'UNKNOWN', 'CANCELED', 'REJECTED'):
            with self.subTest(case=case):
                console = offline_console()
                sent = []
                console.client.publish = lambda topic, raw, **kw: sent.append(json.loads(raw)) or NS(rc=0)
                console.submit(dict(device=DEVICE, action='give', target='forceps'))
                response = grasp(sent[0])
                body = response['body']
                if case == 'stop':
                    console.submit(dict(device=DEVICE, action='stop'))
                elif case == 'timeout':
                    console.chain['deadline'] = 0
                elif case == 'disconnect':
                    console.set_connection(False, 'offline')
                    console.set_connection(True, 'online')
                elif case == 'wrong_tool':
                    body['result']['target'] = 'clip'
                elif case == 'no_ack':
                    body['result'].pop('gripConfirmation')
                elif case != 'success':
                    body['state'] = case
                for reply_packet in (response, grasp(sent[0]), reply(sent[0], seq=3, target='forceps',
                                                                     gripConfirmation='ACTUATOR_ACK')):
                    console.on_message(None, None, NS(topic=RESPONSE, retain=False, qos=1,
                                                     payload=json.dumps(reply_packet).encode()))
                deliveries = [p for p in sent if p['body']['action'] == 'deliver']
                self.assertEqual(len(deliveries), int(case == 'success'))
                if deliveries:
                    self.assertNotEqual(sent[0]['data']['requestId'], deliveries[0]['data']['requestId'])
                    self.assertNotEqual(sent[0]['sequenceId'], deliveries[0]['sequenceId'])
                    self.assertIsNone(deliveries[0]['body']['target'])


class RemoteTaskTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.remote = RemoteTasks(clock=lambda: self.now)
        self.remote.link('Waiting')
        self.sent = []

    def pulse(self, seq=0):
        self.remote.receive(HEARTBEAT, heartbeat(DEVICE, seq))

    def pump(self):
        def publish(topic, msg):
            kind = 'Command' if topic == COMMAND else 'Query'
            self.sent.append(decode(json.dumps(msg).encode(), DEVICE, kind))
        self.remote.pump(publish)

    def submit(self, index=18, target='forceps'):
        self.remote.reserve(index, target, self.remote.snapshot()['revision'])
        self.pump()
        return self.sent[-1]

    def test_offline_and_invalid(self):
        for data in [b'{', b'{"a":1,"a":2}', b'[]', b'x'*16385]:
            self.assertIsNone(parse_message(data))
        self.remote.receive(HEARTBEAT, heartbeat('other', 0))
        with self.assertRaises(RuntimeError):
            self.submit()
        self.pulse()
        for index, tool in [(0, None), (True, None), (1, 'clip'), (17, None), (18, 'invalid')]:
            with self.assertRaises(ValueError):
                self.submit(index, tool)
        old = self.remote.snapshot()['revision']
        request = self.submit(1, None)
        self.assertEqual(request['body'], {'action': 'move_to_startup_pose', 'target': None})
        self.remote.receive(RESPONSE, reply(request, preset='startup_pose'))
        with self.assertRaises(RuntimeError):
            self.remote.reserve(1, None, old)
        self.now = 90
        self.assertEqual(self.remote.snapshot()['connection'], 'Offline')

    def test_comm_separates_broker_heartbeat_and_correlated_task_events(self):
        self.assertTrue(self.remote.snapshot()['broker_connected'])
        self.assertIsNone(self.remote.snapshot()['heartbeat_age_s'])
        self.pulse()
        first = self.submit()
        self.now += .1
        self.remote.receive(RESPONSE, reply(first, 'ACCEPTED', 1))
        self.remote.receive(RESPONSE, grasp(first))
        self.assertNotIn('duration_s', self.remote.snapshot()['task'])
        self.pump()
        self.now += .4
        last = reply(self.sent[-1], seq=3, outcome='RELEASED')
        self.remote.receive(RESPONSE, last)
        self.remote.receive(RESPONSE, last)
        state = self.remote.snapshot()
        self.assertEqual(state['event_gaps'], 2)
        self.assertEqual(state['task']['duration_s'], .5)
        self.assertEqual(state['heartbeat_age_s'], .5)
        self.now += 90
        self.assertEqual(self.remote.snapshot()['connection'], 'Offline')
        self.assertTrue(self.remote.snapshot()['broker_connected'])
        self.remote.link('Reconnecting')
        self.assertFalse(self.remote.snapshot()['broker_connected'])

    def test_give_once_and_latency(self):
        for outcome in ('RELEASED', 'ARRIVED_HOLDING', 'ARRIVED_NO_RELEASE'):
            self.pulse()
            a = self.submit()
            with self.assertRaises(RuntimeError):
                self.submit()
            self.now += .04
            self.remote.receive(RESPONSE, reply(a, 'ACCEPTED', 1))
            self.remote.receive(RESPONSE, reply(a, 'ACCEPTED', 1))
            self.assertEqual(self.remote.latency(), [{'age_s': 0, 'ms': 40}])
            self.remote.receive(RESPONSE, grasp(a))
            self.pump()
            b = self.sent[-1]
            self.assertNotEqual(a['data']['requestId'], b['data']['requestId'])
            self.assertEqual(b['body'], dict(action='deliver', target=None))
            self.remote.receive(RESPONSE, grasp(a))
            self.remote.receive(RESPONSE, reply(b, outcome=outcome))
            self.pump()
            self.assertEqual(self.remote.snapshot()['task']['outcome'], outcome)
            self.assertFalse(self.remote.snapshot()['busy'])
        self.assertEqual(len(self.sent), 6)
        self.now += 61
        self.assertFalse(self.remote.latency())

    def test_no_followup_on_stop_timeout_disconnect_or_wrong_result(self):
        for cause in ('interrupt', 'timeout', 'disconnect', 'wrong', 'grab', 'late_interrupt', 'failure'):
            with self.subTest(cause=cause):
                self.setUp()
                self.pulse()
                a = self.submit(17 if cause == 'grab' else 18)
                if cause == 'interrupt':
                    self.remote.interrupt()
                if cause == 'timeout':
                    self.now += 7
                if cause == 'disconnect':
                    self.remote.link('Waiting')
                    self.pulse()
                    self.pump()
                    self.assertEqual(self.sent[-1]['type'], 'Query')
                    self.assertEqual(a['data']['requestId'], self.sent[-1]['data']['requestId'])
                result = grasp(a)
                if cause == 'wrong':
                    result['body']['result']['target'] = 'gauze'
                if cause == 'failure':
                    result = reply(a, 'FAILED')
                self.remote.receive(RESPONSE, result)
                if cause == 'late_interrupt':
                    self.remote.interrupt()
                self.pump()
                self.assertEqual(sum(m['type'] == 'Command' for m in self.sent), 1)

    def test_stop_has_priority_and_preserves_inflight_correlation(self):
        self.pulse()
        action = self.submit()
        self.remote.request_stop()
        self.pump()
        stop = self.sent[-1]
        self.assertEqual(stop['body'], dict(action='stop', target=None))
        self.assertNotEqual(stop['sequenceId'], action['sequenceId'])
        self.assertNotEqual(stop['data']['requestId'], action['data']['requestId'])
        self.remote.receive(RESPONSE, reply(stop, 'ACCEPTED', 1))
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'ACCEPTED')
        self.remote.receive(RESPONSE, reply(stop, stopped=True, motion_state='STOPPED'))
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'SUCCEEDED')
        self.assertTrue(self.remote.snapshot()['busy'])
        self.now = 7
        self.pump()
        self.assertEqual(self.sent[-1]['type'], 'Query')
        self.assertEqual(self.sent[-1]['sequenceId'], action['sequenceId'])
        self.remote.receive(RESPONSE, grasp(action))
        self.pump()
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.remote.snapshot()['task']['state'], 'CANCELED')

    def test_stop_rejection_cannot_resume_give(self):
        self.pulse()
        action = self.submit()
        self.remote.request_stop()
        self.pump()
        stop = self.sent[-1]
        bad = reply(stop)
        bad['body']['action'] = 'grasp'
        self.remote.receive(RESPONSE, bad)
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'PENDING')
        rejection = reply(stop, 'REJECTED', 1)
        rejection['body']['code'] = 'BUSY'
        self.remote.receive(RESPONSE, rejection)
        self.remote.receive(RESPONSE, reply(stop))
        self.remote.receive(RESPONSE, grasp(action))
        self.pump()
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'REJECTED')
        self.assertEqual(self.remote.snapshot()['stop']['message'], 'BUSY')
        self.assertEqual(len(self.sent), 2)

    def test_stop_without_heartbeat_queries_until_verified_even_after_reconnect(self):
        self.remote.request_stop()
        self.pump()
        stop, = self.sent
        self.assertEqual(stop['body']['action'], 'stop')
        self.remote.receive(RESPONSE, reply(stop, stopped=1, motion_state='STOPPED'))
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'UNKNOWN')
        self.remote.link('Reconnecting')
        self.now = 4
        self.pump()
        self.assertEqual(self.sent, [stop])
        self.remote.link('Waiting')
        self.pump()
        self.assertEqual(self.sent[-1]['type'], 'Query')
        self.assertEqual(self.sent[-1]['data'], stop['data'])
        self.assertEqual(self.sent[-1]['sequenceId'], stop['sequenceId'])
        self.pulse()
        self.remote.receive(RESPONSE, reply(stop, stopped=True, motion_state='STOPPED'))
        self.remote.receive(RESPONSE, reply(stop, seq=3, stopped=True, motion_state='MOVING'))
        with self.assertRaises(RuntimeError):
            self.submit()
        self.now = 9
        self.pump()
        self.assertEqual([p['type'] for p in self.sent], ['Command', 'Query', 'Query'])
        self.remote.receive(RESPONSE, reply(stop, seq=4, stopped=True, motion_state='STOPPED'))
        self.assertFalse(self.remote.snapshot()['busy'])
        self.submit()

    def test_timeout_and_superseded_stop(self):
        self.pulse()
        self.remote.request_stop()
        self.pump()
        self.now = 4
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'UNKNOWN')
        self.remote.request_stop()
        self.pump()
        first, latest = self.sent
        self.remote.receive(RESPONSE, reply(first, stopped=True, motion_state='STOPPED'))
        self.assertTrue(self.remote.snapshot()['busy'])
        self.remote.receive(RESPONSE, reply(latest, stopped=True, motion_state='STOPPED'))
        self.assertFalse(self.remote.snapshot()['busy'])

    def test_stop_not_replayed_after_offline_timeout_or_disconnect(self):
        self.remote.link('Reconnecting')
        self.remote.request_stop()
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'OFFLINE')
        self.remote.link('Waiting')
        self.pulse()
        self.pump()
        self.assertFalse(self.sent)
        self.remote.request_stop()
        self.pump()
        self.now = 7
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'UNKNOWN')
        self.remote.request_stop()
        self.remote.link('Waiting')
        self.pulse()
        self.pump()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.remote.snapshot()['stop']['state'], 'UNKNOWN')

    def test_grab_is_one_command(self):
        self.pulse()
        request = self.submit(17, 'forceps')
        self.assertEqual(request['body'], {'action': 'grasp', 'target': 'forceps'})
        self.remote.receive(RESPONSE, grasp(request))
        self.pump()
        self.assertEqual(self.remote.snapshot()['task']['state'], 'SUCCEEDED')
        self.assertEqual(self.sent, [request])

    def test_reconnect_only_queries_and_withholds_delivery(self):
        self.pulse()
        request = self.submit()
        self.remote.link('Reconnecting')
        self.remote.link('Waiting')
        self.pump()
        self.assertEqual(len(self.sent), 1)
        self.pulse()
        self.pump()
        self.assertEqual(self.sent[-1]['type'], 'Query')
        self.assertEqual(self.sent[-1]['data']['requestId'], request['data']['requestId'])
        self.remote.receive(RESPONSE, grasp(request))
        self.pump()
        self.assertEqual(self.remote.snapshot()['task']['state'], 'CANCELED')
        self.assertEqual(len(self.sent), 2)

    def test_handshake_invalidates_old_ui_and_unsent_request(self):
        self.pulse()
        token = self.remote.snapshot()['revision']
        self.remote.reserve(18, 'forceps', token)
        self.remote.link('Reconnecting')
        self.remote.link('Waiting')
        self.pulse()
        self.pump()
        self.assertFalse(self.sent)
        with self.assertRaises(RuntimeError):
            self.remote.reserve(18, 'forceps', token)

    def test_failed_query_does_not_retry_or_count_as_first_reply(self):
        self.pulse()
        request = self.submit()
        self.now = 7
        self.pump()
        error = packet(request, 'Error', {'code': 'NOT_FOUND', 'message': 'check device'})
        self.remote.receive(RESPONSE, error)
        self.assertEqual(self.remote.snapshot()['task']['state'], 'UNKNOWN')
        self.assertTrue(self.remote.snapshot()['busy'])
        self.assertFalse(self.remote.latency())
        self.remote.receive(RESPONSE, grasp(request))
        self.pump()
        self.assertEqual([m['type'] for m in self.sent], ['Command', 'Query'])

    def test_bad_and_unrelated_responses_are_ignored(self):
        self.pulse()
        request = self.submit()
        for field, value in [('sequenceId', 7), ('data', {}), ('type', 'Data')]:
            packet = grasp(request)
            packet[field] = value
            self.remote.receive(RESPONSE, packet)
        for field, value in [('state', []), ('eventSeq', True), ('action', 'deliver'), ('result', None)]:
            packet = grasp(request)
            packet['body'][field] = value
            self.remote.receive(RESPONSE, packet)
        self.pump()
        self.assertEqual(self.remote.snapshot()['task']['state'], 'PENDING')
        self.assertEqual(len(self.sent), 1)


class CoordinatorTests(unittest.TestCase):
    def test_task_zero_checks_voice_gate_then_requests_both_stops(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from utilities.runtime.tasks import TaskCoordinator, TaskState
        remote = RemoteTasks()
        remote.link('Waiting')
        remote.receive(HEARTBEAT, heartbeat(DEVICE, 0))
        node = Mock(control_lock=threading.RLock(), flex=None, flex_stop_delivered=False)
        node.cmd_interrupt.return_value = None
        server = SimpleNamespace(tasks=TaskState(), scrub=remote, stopping=False, interrupting=False,
                                 relay=None, node=node, executor=Mock(), recorder=Mock())
        coordinator = TaskCoordinator(server)
        self.assertEqual(coordinator.select(0, valid=lambda: False)[1], 409)
        node.cmd_interrupt.assert_not_called()
        self.assertIsNone(remote.snapshot()['stop'])
        self.assertEqual(coordinator.select(0, valid=lambda: True)[1], 200)
        node.cmd_interrupt.assert_called_once()
        sent = []
        remote.pump(lambda topic, msg: sent.append(msg['body']['action']))
        self.assertEqual(sent, ['stop'])
        self.assertEqual(remote.snapshot()['stop']['state'], 'PENDING')

    def test_scrub_is_separate_and_never_changes_local_task_id(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from utilities.runtime.tasks import TaskCoordinator, TaskState
        remote = RemoteTasks()
        remote.link('Waiting')
        remote.receive(HEARTBEAT, heartbeat(DEVICE, 0))
        state = TaskState()
        server = SimpleNamespace(tasks=state, scrub=remote, stopping=False, interrupting=False,
                                 relay=Mock(), node=Mock(control_lock=threading.RLock()), executor=Mock())
        coordinator = TaskCoordinator(server)
        token = remote.snapshot()['revision']
        server.relay.freedrive_busy.return_value = True
        self.assertEqual(coordinator.select_scrub(1, None, token)[1], 409)
        server.relay.freedrive_busy.return_value = False
        self.assertEqual(coordinator.select_scrub(1, None, token)[1], 202)
        self.assertEqual(coordinator.select_scrub(1, None, token)[1], 409)
        self.assertEqual(state.snapshot()['id'], 0)
        coordinator.begin_session_stop()
        commands = []
        remote.pump(lambda topic, msg: commands.append(msg['body']['action']))
        self.assertEqual(commands, ['stop'])
        self.assertEqual(remote.snapshot()['task']['state'], 'CANCELED')


class BrokerTests(unittest.TestCase):
    def test_occupied_port_does_not_attach_or_terminate_listener(self):
        with tempfile.TemporaryDirectory() as folder, socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            with patch('utilities.mqtt_broker.broker.mosquitto_runtime', return_value='unused'), \
                    patch('utilities.mqtt_broker.broker.subprocess.Popen') as spawn:
                remote = ScrubNurse('127.0.0.1', port, 30, state_dir=Path(folder)).start()
                remote.worker.join(timeout=2)
                remote.close()
                self.assertEqual(remote.snapshot()['connection'], 'Error')
                spawn.assert_not_called()
            with socket.create_connection(listener.getsockname(), timeout=1):
                self.assertTrue(listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN))

    def test_loopback(self):
        for allow_anonymous, use_password in ((False, True), (True, False), (True, True)):
            with self.subTest(allow_anonymous=allow_anonymous, use_password=use_password):
                self.check_gateway(allow_anonymous, use_password)

    def check_gateway(self, allow_anonymous, use_password):
        try:
            mosquitto_runtime()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        import paho.mqtt.client as mqtt
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {'SN_MQTT_PASSWORD': 'local-test'}):
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            remote = ScrubNurse('127.0.0.1', port, 30, state_dir=Path(folder),
                                allow_anonymous=allow_anonymous).start()
            peer = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
            if use_password:
                peer.username_pw_set(DEVICE, 'local-test')
            messages = Queue()
            subscribed = threading.Event()
            peer.on_message = lambda c, u, m: messages.put(m)
            peer.on_subscribe = lambda *args: subscribed.set()
            def wait(predicate):
                end = time.monotonic() + 6
                while not predicate(remote.snapshot()):
                    if time.monotonic() >= end:
                        self.fail(str(remote.snapshot()))
                    time.sleep(.02)
            try:
                wait(lambda s: s['connection'] == 'Waiting')
                if not allow_anonymous:
                    guest = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
                    results = Queue()
                    guest.on_connect = lambda c, u, flags, reason, props: results.put(reason)
                    guest.connect('127.0.0.1', port)
                    guest.loop_start()
                    try:
                        self.assertTrue(results.get(timeout=3).is_failure)
                    finally:
                        guest.disconnect()
                        guest.loop_stop()
                peer.connect('127.0.0.1', port)
                peer.loop_start()
                peer.subscribe([(COMMAND, 1), (QUERY, 1)])
                self.assertTrue(subscribed.wait(3))
                acks = Queue()
                peer.on_publish = lambda c, u, mid, reason, props: acks.put(reason)
                for topic in (COMMAND, QUERY):
                    peer.publish(topic, b'{}', qos=1)
                    self.assertEqual(acks.get(timeout=3).value, 0x87)  # Not authorized
                for group in ('state', 'perception'):
                    peer.publish(f'/device/scrub-nurse/v1/telemetry/{group}', b'{}', qos=1)
                    self.assertEqual(acks.get(timeout=3).value, 0x87)
                peer.publish(HEARTBEAT, json.dumps(heartbeat(DEVICE, 0)))
                wait(lambda s: s['connection'] == 'Online')
                remote.reserve(18, 'forceps', remote.snapshot()['revision'])
                for action in ('grasp', 'deliver'):
                    message = messages.get(timeout=3)
                    request = decode(message.payload, DEVICE, 'Command')
                    self.assertEqual(message.topic, COMMAND)
                    self.assertEqual(request['body']['action'], action)
                    self.assertEqual(message.properties.ResponseTopic, RESPONSE)
                    self.assertEqual(message.properties.CorrelationData, request['data']['requestId'].encode())
                    peer.publish(RESPONSE, json.dumps(reply(request, 'ACCEPTED', 1)), qos=1)
                    done = grasp(request) if action == 'grasp' else reply(request, outcome='RELEASED')
                    peer.publish(RESPONSE, json.dumps(done), qos=1)
                wait(lambda s: not s['busy'])
                self.assertEqual(remote.snapshot()['task']['outcome'], 'RELEASED')
                self.assertEqual(len(remote.latency()), 2)
                remote.request_stop()
                message = messages.get(timeout=3)
                stop = decode(message.payload, DEVICE, 'Command')
                self.assertEqual(message.topic, COMMAND)
                self.assertEqual(message.qos, 1)
                self.assertFalse(message.retain)
                self.assertEqual(stop['body'], {'action': 'stop', 'target': None})
                rejected = reply(stop, 'REJECTED', 1)
                rejected['body']['code'] = 'UNSUPPORTED_ACTION'
                peer.publish(RESPONSE, json.dumps(rejected), qos=1)
                wait(lambda s: s['stop']['state'] == 'REJECTED')
                self.assertEqual(remote.snapshot()['task']['outcome'], 'RELEASED')
            finally:
                peer.disconnect()
                peer.loop_stop()
                remote.close()
            self.assertFalse(remote.worker.is_alive())
            with socket.socket() as probe:
                self.assertNotEqual(probe.connect_ex(('127.0.0.1', port)), 0)
