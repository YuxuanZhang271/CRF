"""Recording-only regressions using synthetic packets and a private loopback broker."""
from collections import Counter
from email.message import Message
import io
import json
from pathlib import Path
from queue import Queue
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from utilities.mqtt_broker.broker import mosquitto_runtime
from utilities.mqtt_broker.client import ScrubNurse
from utilities.mqtt_broker.session import COMMAND, HEARTBEAT, PREFIX, RESPONSE
from utilities.recording.mqtt import RecordingTelemetry
from utilities.recording.server import RecordingArchive
from utilities.runtime.status import Recorder, scrub_readings
from utilities.scrub_stream.receiver import Receiver
from utilities.scrub_stream.wire import observation


def source():
    return SimpleNamespace(snapshot=lambda: dict(config={'nested': {'password': 'omit-me'}},
                                                 robot={}, camera={}))


def sample(seq):
    return observation('robot.gripper', dict(state='ACTUATOR_ACK', command='RESET'),
                       seq, 123456789, '/gripper/state', simulated=True)


def rows(folder):
    return [json.loads(line) for file in sorted(folder.glob('*/events.jsonl'))
            for line in file.read_text(encoding='utf-8').splitlines()]


class IntegratedRecording(unittest.TestCase):
    def test_dashboard_request_and_result_preserve_coordinator_response(self):
        from app import _Handler
        handler = object.__new__(_Handler)
        handler.path = '/api/scrub-nurse/task'
        handler.headers = Message()
        handler.headers['Content-Type'] = 'application/json'
        body = dict(index=17, target='forceps', revision='test')
        payload = json.dumps(body).encode()
        handler.rfile = io.BytesIO(payload)
        handler.headers['Content-Length'] = str(len(payload))
        handler.server = SimpleNamespace(recorder=Mock(), coordinator=Mock())
        handler.server.coordinator.select_scrub.return_value = ({'error': 'offline'}, 409)
        handler._send = Mock()
        handler.do_POST()
        handler.server.coordinator.select_scrub.assert_called_once_with(17, 'forceps', 'test')
        self.assertEqual(handler._send.call_args.args[0], 409)
        request, result = handler.server.recorder.event.call_args_list
        self.assertEqual(request.args[0], 'command')
        self.assertEqual(request.args[1]['body'], body)
        self.assertEqual(result.args[0], 'command_result')
        self.assertEqual(result.args[1]['id'], request.args[1]['id'])
        self.assertEqual(result.args[1]['http_status'], 409)

    def test_independent_sequences_redaction_and_loss_accounting(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = Recorder(source(), folder)
            receiver = Receiver(None, None, recorder)
            telemetry = RecordingTelemetry(recorder)
            try:
                session = Path(recorder.start()['session'])
                for sequence in (1, 4):
                    packet = sample(sequence)
                    packet['body']['accessToken'] = 'omit-me'
                    raw = json.dumps(packet)
                    self.assertTrue(receiver.receive('robot', raw))
                    self.assertFalse(receiver.receive('robot', raw))
                    message = SimpleNamespace(topic=PREFIX + 'telemetry/state', payload=raw.encode(),
                                              qos=1, retain=False)
                    telemetry.receive(None, None, message)
                    telemetry.receive(None, None, message)
                    message.topic = PREFIX + 'telemetry/perception'
                    telemetry.receive(None, None, message)
                cached = scrub_readings(None, receiver, initial=True)['cached_at_start']
                self.assertEqual(cached['robot.gripper']['sequenceId'], 4)
                self.assertNotIn('cached_at_start', scrub_readings(None, receiver))
            finally:
                recorder.close()
            self.assertIsNone(recorder.status()['error'])
            timeline = rows(session)
            self.assertNotIn('omit-me', json.dumps(timeline))
            manifest = json.loads((session / 'manifest.json').read_text())
            self.assertEqual(manifest['event_counts'], Counter(row['type'] for row in timeline))
            self.assertEqual(sum(manifest['rejected'].values()), 6)
            self.assertFalse(manifest['dropped'])
            for transport in ('MQTT', 'WebSocket'):
                key = transport + '/robot.gripper'
                self.assertEqual(manifest['streams'][key]['count'], 2)
                self.assertEqual(manifest['missing_sequences'][key], 2)
            for row in timeline:
                if row['type'] in ('mqtt_data', 'scrub_data'):
                    self.assertLessEqual(row['data']['received_monotonic_s'], row['monotonic_s'])
                    self.assertEqual(row['data']['data']['source']['stamp']['nanosec'], 123456789)
            self.assertTrue(RecordingArchive(folder).window(session.name, 0, 5)['ended'])

    def test_bulk_overflow_leaves_room_for_control(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = Recorder(source(), folder, queue_bytes=32768)
            try:
                session = Path(recorder.start()['session'])
                recorder.event('mqtt_data', dict(sample(1), transport='MQTT', wire_bytes=32000))
                recorder.event('mqtt', {'direction': 'tx', 'topic': COMMAND})
            finally:
                recorder.close()
            summary = json.loads((session / 'manifest.json').read_text())
            self.assertEqual(summary['stream_drops'], {'MQTT/robot.gripper': 1})
            self.assertEqual(summary['event_counts']['mqtt'], 1)

    @patch.dict('os.environ', {'SN_MQTT_PASSWORD': 'loopback-only-secret'})
    def test_recording_owns_telemetry_but_never_publishes_or_changes_live_state(self):
        try:
            mosquitto_runtime()
        except RuntimeError as error:
            self.skipTest(str(error))
        import paho.mqtt.client as mqtt

        def wait(check):
            deadline = time.monotonic() + 6
            while not check():
                if time.monotonic() >= deadline:
                    self.fail('Loopback peer timed out')
                time.sleep(.02)

        with tempfile.TemporaryDirectory() as folder:
            host = '127.0.0.1'
            with socket.socket() as sock:
                sock.bind((host, 0))
                port = sock.getsockname()[1]
            remote = ScrubNurse(host, port, 30, state_dir=Path(folder) / 'broker', allow_anonymous=False)
            recorder = remote.recorder = Recorder(source(), folder, mqtt_source=remote)
            peer = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
            peer.username_pw_set('scrub-nurse', 'loopback-only-secret')
            subscribed, received = threading.Event(), Queue()
            peer.on_subscribe = lambda *_: subscribed.set()
            peer.on_message = lambda c, u, msg: received.put(json.loads(msg.payload))
            remote.start()
            try:
                wait(lambda: remote.snapshot()['connection'] == 'Waiting')
                factory = remote.recording_client = Mock(wraps=remote.recording_client)
                peer.connect(host, port)
                peer.loop_start()
                peer.subscribe(COMMAND, 1)
                self.assertTrue(subscribed.wait(3))
                factory.assert_not_called()
                for n in (1, 2):
                    revision = remote.snapshot()['revision']
                    with patch.object(recorder, 'event', wraps=recorder.event) as events:
                        def recorded(kind, **fields):
                            return any(k == kind and fields.items() <= data.items()
                                       for (k, data), _ in events.call_args_list)

                        folder_path = Path(recorder.start()['session'])
                        wait(lambda: recorded('mqtt', client='telemetry', state='Connected'))
                        self.assertEqual(factory.call_count, n)
                        peer.publish(PREFIX + 'telemetry/state', json.dumps(sample(n)), qos=1)
                        wait(lambda: recorded('mqtt_data'))
                        self.assertEqual(remote.snapshot()['revision'], revision)
                        self.assertNotIn('telemetry', remote.snapshot())
                        self.assertTrue(received.empty())
                        peer.publish(HEARTBEAT, json.dumps(dict(Device='scrub-nurse', type='Heartbeat',
                                     timestamp=1, sequenceId=n, data={}, body={})))
                        wait(lambda: recorded('mqtt', topic=HEARTBEAT))
                        wait(lambda: remote.snapshot()['connection'] == 'Online')
                        if n == 1:
                            remote.reserve(1, None, revision)
                        else:
                            remote.request_stop()
                        request = received.get(timeout=3)
                        action = request['body']['action']
                        self.assertEqual(action, 'move_to_startup_pose' if n == 1 else 'stop')
                        response = dict(request, type='Response', body=dict(
                            action=action, state='REJECTED', eventSeq=1, code='BUSY', message='test', result={}))
                        peer.publish(RESPONSE, json.dumps(response), qos=1)
                        wait(lambda: recorded('mqtt', event='PUBACK'))
                        wait(lambda: (remote.snapshot()['task' if n == 1 else 'stop'] or {}).get('state') == 'REJECTED')
                        self.assertIsNone(recorder.stop()['error'])
                    self.assertFalse(recorder._mqtt_worker.is_alive())
                    self.assertEqual(remote.snapshot()['connection'], 'Online')
                    timeline = rows(folder_path)
                    self.assertNotIn('loopback-only-secret', json.dumps(timeline))
                    packets = [r['data'] for r in timeline if r['type'] == 'mqtt']
                    self.assertEqual([p['packet'] for p in packets if p.get('direction') == 'tx'], [request])
                    self.assertIn(response, [p.get('packet') for p in packets])
                    if n == 1:
                        self.assertTrue(any(p.get('event') == 'first_reply' for p in packets))
                    self.assertEqual(sum(r['type'] == 'mqtt_data' for r in timeline), 1)
            finally:
                recorder.close()
                peer.disconnect()
                peer.loop_stop()
                remote.close()
