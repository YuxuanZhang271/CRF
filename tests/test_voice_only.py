"""No device, microphone or LAN access. The integration broker binds loopback only."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
from queue import Queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from utilities.mqtt_broker.standalone.broker import prepare_config, mosquitto_runtime
from utilities.mqtt_broker.standalone.console import Console
from utilities.mqtt_broker.protocol import ProtocolError, decode, response, heartbeat, reply
from llm.voice_mqtt import DEVICE, PREFIX, TOOLS, command_body, mqtt, voice_config
from voice_only import VoiceServer, load_flex_endo_settings

BROKER = ROOT / 'src/utilities' / 'mqtt_broker/.runtime/mosquitto.exe'


def wait_for(check):
    end = time.monotonic() + 6
    while not check():
        if time.monotonic() >= end:
            raise AssertionError('Timed out waiting for MQTT')
        time.sleep(.03)


class VoiceOnly(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        profile = replace(load_flex_endo_settings(), web_host='127.0.0.1', web_port=0,
                          broker_host='127.0.0.1', broker_port=self.port, recordings_dir=Path(directory))
        self.server = self.enterContext(VoiceServer(profile))
        self.link = self.server.coordinator
        self.service = self.server.llm
        self.addCleanup(self.server.recorder.close)

    def test_candidates_and_mapping(self):
        pool = voice_config(self.service.config).command.candidates
        self.assertTrue({'give', 'grab', 'reset', 'stop'} <= set(pool['I']))
        self.assertIn('scissor', pool['T'])
        for intent in ('grab', 'give'):
            for name in ('scissor', 'scissors', 'none', None, 'grasper', 'endoscope'):
                with self.assertRaises(ValueError):
                    command_body({'I': intent, 'T': name, 'P': 'none'})
            for tool, target in TOOLS.items():
                self.assertIn(tool, pool['T'])
                self.assertEqual(command_body({'I': intent, 'T': tool, 'P': 'none'}),
                                 {'action': 'grasp', 'target': target})
        self.assertEqual(command_body({'I': 'reset', 'T': 'scrub nurse'})['action'], 'move_to_startup_pose')
        for intent, tool in [('reset', 'endoscope'), ('track', 'forceps'), ('grab', 'grasper'),
                             ('reset', 'none'), ('grab', 'none')]:
            with self.assertRaises(ValueError):
                command_body({'I': intent, 'T': tool})

    def speak(self, intent, target, **extra):
        async def stream(source):
            await anext(source)
            yield {'type': 'command.final', 'segment_id': 1, 'revision': 1,
                   'status': 'EXECUTE', 'resolved': True, 'execute': True,
                   'slots': {'I': intent, 'T': target, 'P': 'none'}, **extra}

        async def mic(device):
            # The capture clock backdates the first 320 samples by 20 ms.
            if self.server.recorder.status()['active']:
                await asyncio.sleep(.020)
            yield b'\x01\x00' * 320

        session = SimpleNamespace(stream=stream, record_application_event=lambda event: None)
        with patch('streamingcommand.audio.microphone', mic):
            asyncio.run(self.service._listen_session(session))

    def test_manual_interrupt_with_listen_off(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        url = f'http://127.0.0.1:{self.server.server_port}'
        with urlopen(url + '/static/keyboard.js') as r:
            self.assertIn(b'KeyI', r.read())
        self.link.connected = True
        with patch.object(self.link, '_publish') as publish:
            with urlopen(Request(url + '/api/cmd/interrupt', b'{}', {'Content-Type': 'application/json'})) as r:
                packet = json.load(r)
            publish.assert_called_once_with('command', packet)
        self.assertEqual(packet['body'], {'action': 'stop', 'target': None})
        self.assertFalse(self.service.snapshot()['enabled'])

    def test_gates_web_and_recording(self):
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        url = f'http://127.0.0.1:{self.server.server_port}'
        with urlopen(url) as page:
            self.assertIn(b'Voice Only', page.read())
        with self.post(url, 'start') as r:
            self.assertTrue(json.load(r)['active'])
        self.speak('give', 'forceps')
        self.assertEqual(self.service.snapshot()['events'][-1]['type'], 'command.suppressed')
        self.service._desired = True
        self.speak('grab', 'forceps', clarification_required=True)
        self.speak('give', 'forceps')
        self.assertIn('disconnected', self.service.snapshot()['events'][-1]['message'])
        self.speak('stop', 'none', source='acoustic_stop')
        self.assertIn('disconnected', self.service.snapshot()['events'][-1]['message'])
        self.assertFalse(self.link.pending)
        with self.post(url, 'stop') as r:
            state = json.load(r)
        self.assertIsNone(state['error'])
        session = Path(state['session'])
        self.assertTrue(list(session.rglob('microphone.wav')))
        self.assertIn(b'\x01\x00' * 100, self.server.archive.audio(session.name, 0, 1)[44:])

    def post(self, url, action):
        return urlopen(Request(url + '/api/recording/' + action, b'{"confirmed":true}',
                               {'Content-Type': 'application/json'}), timeout=4)

    def test_confirm_idle_requires_listen_off_and_matching_request(self):
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        url = f'http://127.0.0.1:{self.server.server_port}/api/voice/confirm-idle'
        self.link.unresolved = {'data': {'requestId': 'current'}, 'body': {'action': 'deliver'}}

        def confirm(key):
            data = json.dumps({'requestId': key, 'verified': True}).encode()
            return urlopen(Request(url, data, {'Content-Type': 'application/json'}), timeout=4)

        for enabled, key in [(True, 'current'), (False, 'stale')]:
            self.service._desired = enabled
            with self.assertRaises(HTTPError) as error:
                confirm(key)
            self.assertEqual(error.exception.code, 409)
            error.exception.close()
            self.assertIsNotNone(self.link.unresolved)
        with confirm('current') as result:
            self.assertTrue(json.load(result)['ok'])
        self.assertIsNone(self.link.unresolved)

    def test_console_stop_requires_matching_standstill(self):
        console = Console(SimpleNamespace(mqtt_host='127.0.0.1', mqtt_port=self.port, mqtt_tls=False))
        console.connected = True
        with patch.object(console, 'client') as client:
            client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
            stop = console.submit({'device': DEVICE, 'action': 'stop'})['packet']
            self.assertEqual(stop['body'], {'action': 'stop', 'target': None})
            self.assertEqual(decode(client.publish.call_args.args[1].encode(), DEVICE, 'Command'), stop)
            bad = {**stop, 'body': {'action': 'stop', 'target': 'forceps'}}
            with self.assertRaises(ProtocolError):
                decode(json.dumps(bad).encode(), DEVICE, 'Command')
            def receive(cmd, event, result):
                packet = response(cmd, event, 'SUCCEEDED', 'OK', '', result)
                console.on_message(None, None, SimpleNamespace(topic=PREFIX + 'response', retain=False,
                                   qos=1, payload=json.dumps(packet).encode()))
            confirmed = dict(stopped=True, motion_state='STOPPED', gripperReleased=True, releaseAck='RELEASE_DONE', releaseStampNs=1)
            receive({**stop, 'sequenceId': 999}, 1, confirmed)
            receive(stop, 2, {})
            receive(stop, 1, confirmed)
            with self.assertRaises(ValueError):
                console.submit({'device': DEVICE, 'action': 'deliver'})
            receive(stop, 3, confirmed)
            self.assertIsNone(console.stop_request)

    def test_accepted_stop_survives_listen_off(self):
        self.link.connected = True
        self.service._desired = False
        event = {'type': 'command.fast_stop', 'slots': {'I': 'stop'}, 'stop_path': 'text'}
        with patch.object(self.link, '_publish') as publish:
            asyncio.run(self.service._dispatch(event, self.service._generation - 1))
            publish.assert_called_once_with('command', self.link.stop)

    def test_prior_gateway_stop_ends_polling(self):
        link = self.link
        link.connected = True
        link.peer_until = time.monotonic() + 90
        with patch.object(link, '_publish'):
            stop = link.send(dict(action='stop', target=None), link.revision)
            packet = response(stop, 1, 'UNKNOWN', 'STOP_SESSION_ENDED', 'Gateway restarted')
            link._message(None, None, SimpleNamespace(topic=PREFIX + 'response', retain=False,
                                                      payload=json.dumps(packet).encode()))
            self.assertIsNone(link.stop)
            link.send(dict(action='move_to_startup_pose', target=None), link.revision)

    def test_stop_priority_and_separate_confirmation(self):
        link = self.link
        link.connected = True
        link.next_pulse = link.peer_until = time.monotonic() + 90
        action = command_body({'I': 'grab', 'T': 'forceps'})
        def receive(cmd, seq, state, result=None, code='OK'):
            packet = response(cmd, seq, state, code, '', result)
            link._message(None, None, SimpleNamespace(topic=PREFIX + 'response', retain=False,
                                                      payload=json.dumps(packet).encode()))
        with patch.object(link, '_publish') as publish:
            self.speak('stop', 'none', source='acoustic_stop')
            publish.assert_not_called()
            cmd = link.send(action, link.revision)
            link.peer_until = 0
            self.service._desired = True
            self.speak('stop', 'none', source='acoustic_stop')
            stop = link.stop
            self.assertEqual(stop['body'], {'action': 'stop', 'target': None})
            self.assertEqual(stop['data']['ttlMs'], 5000)
            self.assertNotEqual(stop['data']['requestId'], cmd['data']['requestId'])
            receive(stop, 1, 'ACCEPTED')
            receive(stop, 2, 'RUNNING', code='RELEASING')
            self.assertGreater(link.stop_deadline, time.monotonic() + 10)
            link.next_query = link.stop_next_query = link.stop_deadline = 0
            link._tick()
            self.assertTrue(link.stop_unconfirmed)
            self.assertEqual([c.args[1]['data'] for c in publish.call_args_list if c.args[0] == 'query'],
                             [stop['data'], cmd['data']])
            receive(cmd, 1, 'CANCELED')
            self.assertIsNone(link.pending)
            receive(stop, 3, 'UNKNOWN', {'stopped': None}, 'STOP_UNCONFIRMED')
            link.peer_until = time.monotonic() + 90
            with self.assertRaisesRegex(ValueError, 'Stop not confirmed'):
                link.send(action, link.revision)
            confirmed = dict(stopped=True, motion_state='STOPPED', gripperReleased=True, releaseAck='RELEASE_DONE', releaseStampNs=1)
            receive(stop, 2, 'SUCCEEDED', confirmed)
            receive(stop, 4, 'SUCCEEDED', {})
            self.assertEqual(link.stop, stop)
            receive(stop, 5, 'SUCCEEDED', confirmed)
            self.assertIsNone(link.stop)
            cmd = link.send(action, link.revision)
            link.deadline = 0
            self.speak('stop', 'none')
            first = link.stop
            self.speak('stop', 'none')
            second = link.stop
            self.assertNotEqual(first['data'], second['data'])
            receive(first, 1, 'SUCCEEDED', confirmed)
            self.assertEqual(link.stop, second)
            self.assertEqual(link.unresolved, cmd)

    def test_give_never_continues_after_interruption_or_invalid_grasp(self):
        for case in ('stop', 'timeout', 'heartbeat', 'restart', 'wrong_tool', 'bad_grip',
                     'failed', 'bad_code', 'unknown', 'rejected', 'closed', 'grab'):
            with self.subTest(case=case), patch.object(self.link, '_publish') as publish:
                link = self.link
                link.connected = self.service._desired = True
                link.peer_until = time.monotonic() + 90
                self.speak('grab' if case == 'grab' else 'give', 'surgical clip')
                cmd = link.pending
                self.assertEqual(cmd['body'], {'action': 'grasp', 'target': 'clip'})

                def receive(packet, topic='response'):
                    link._message(None, None, SimpleNamespace(topic=PREFIX + topic, retain=False,
                                                              payload=json.dumps(packet).encode()))

                if case == 'stop':
                    stop = link.send({'action': 'stop', 'target': None}, None)
                    receive(response(stop, 1, 'SUCCEEDED', 'OK', 'stopped',
                                     dict(stopped=True, motion_state='STOPPED', gripperReleased=True, releaseAck='RELEASE_DONE', releaseStampNs=1)))
                elif case == 'timeout':
                    link.deadline = 0
                elif case == 'heartbeat':
                    link.peer_until = 0
                    receive(heartbeat(DEVICE, 10), 'heartbeat')
                elif case == 'restart':
                    receive(heartbeat(DEVICE, 0), 'heartbeat')
                elif case == 'unknown':
                    receive(response(cmd, 1, 'UNKNOWN', 'UNKNOWN', 'unknown'))
                elif case == 'closed':
                    link.closed.set()
                    self.addCleanup(link.closed.clear)
                result = {'target': 'gauze' if case == 'wrong_tool' else 'clip',
                          'gripConfirmation': 'UNKNOWN' if case == 'bad_grip' else 'ACTUATOR_ACK'}
                state = case.upper() if case in ('failed', 'rejected') else 'SUCCEEDED'
                receive(response(cmd, 2, state, 'ERROR' if case == 'bad_code' else 'OK', '', result))
                receive(response(cmd, 3, 'SUCCEEDED', 'OK', '', {'target': 'clip', 'gripConfirmation': 'ACTUATOR_ACK'}))
                link.closed.clear()
                self.assertIsNone(link.pending)
                self.assertNotIn('deliver', [call.args[1]['body']['action'] for call in publish.call_args_list])

    def test_timeout_and_late_response(self):
        link = self.link
        link.connected = True
        link.peer_until = time.monotonic() + 90
        link.next_pulse = link.peer_until
        body = command_body({'I': 'grab', 'T': 'forceps'})
        def receive(packet):
            link._message(None, None, SimpleNamespace(topic=PREFIX + 'response', retain=False,
                                                      payload=json.dumps(packet).encode()))
        with patch.object(link, '_publish') as publish:
            cmd = link.send(body, link.revision)
            link.deadline = link.next_query = 0
            link._tick()
            self.assertEqual(publish.call_count, 1)
            self.assertIsNone(link.pending)
            self.assertEqual(link.unresolved, cmd)
            with self.assertRaisesRegex(ValueError, 'unknown'):
                link.send(body, link.revision)
            receive(response(cmd, 1, 'SUCCEEDED', 'OK', 'late'))
            self.assertIsNone(link.unresolved)
            cmd = link.send(body, link.revision)
            receive(reply(cmd, 'Error', {'code': 'NOT_FOUND'}))
            self.assertEqual(link.unresolved, cmd)
            with self.assertRaises(ValueError):
                link.confirm_idle('wrong')
            link.confirm_idle(cmd['data']['requestId'])
            self.assertIsNone(link.unresolved)
            self.assertEqual(publish.call_count, 2)

    @unittest.skipUnless(BROKER.exists(), 'Local Mosquitto test binary unavailable')
    def test_loopback_gateway(self):
        directory = self.server.archive.root
        prepare_config(SimpleNamespace(bind='127.0.0.1', port=self.port, tls_cert=None), directory)
        broker, env = mosquitto_runtime()
        proc = subprocess.Popen([broker, '-c', 'mosquitto.conf'], cwd=directory, env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)
        def ready():
            with socket.socket() as sock:
                sock.settimeout(.2)
                return sock.connect_ex(('127.0.0.1', self.port)) == 0
        wait_for(ready)
        self.assertIsNone(proc.poll())
        inbox = Queue()
        peer = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        peer.on_message = lambda client, data, msg: inbox.put(msg)
        peer.connect('127.0.0.1', self.port)
        peer.subscribe([(PREFIX + 'command', 1), (PREFIX + 'query', 1)])
        peer.loop_start()
        self.addCleanup(peer.loop_stop)
        self.addCleanup(peer.disconnect)
        self.link.thread.start()
        self.addCleanup(self.link.close)
        wait_for(lambda: self.link.connected)
        self.service._desired = True
        self.speak('give', 'forceps')
        self.assertIsNone(self.link.pending)
        self.assertIn('heartbeat', self.service.snapshot()['events'][-1]['message'])
        peer.publish(PREFIX + 'heartbeat', json.dumps(heartbeat(DEVICE, 1)))
        wait_for(lambda: self.link.snapshot()['peer_online'])
        for intent, target, action, task in [('grab', 'forceps', 'grasp', 17),
                                             ('give', 'mayo scissors', 'grasp', 18),
                                             ('reset', 'scrub nurse', 'move_to_startup_pose', 1)]:
            self.speak(intent, target)
            msg = inbox.get(timeout=4)
            self.assertEqual((msg.topic, msg.qos, msg.retain), (PREFIX + 'command', 1, False))
            cmd = decode(msg.payload, DEVICE, 'Command')
            self.assertEqual(cmd['body']['action'], action)
            self.assertEqual(json.loads(msg.payload)['data']['taskId'], task)
            self.assertEqual(cmd['body']['target'], TOOLS.get(target))
            def send(packet):
                peer.publish(PREFIX + 'response', json.dumps(packet), qos=1)
            send(response(cmd, 1, 'ACCEPTED', 'OK', 'accepted'))
            wait_for(lambda: self.link.event_seq == 1)
            self.speak('give', 'forceps')
            self.assertIn('pending', self.service.snapshot()['events'][-1]['message'])
            send(response(cmd, 1, 'SUCCEEDED', 'OK', 'stale'))
            send(response({**cmd, 'sequenceId': 999}, 2, 'SUCCEEDED', 'OK', 'wrong'))
            self.link.next_query = 0
            query = decode(inbox.get(timeout=4).payload, DEVICE, 'Query')
            self.assertEqual(query['data'], cmd['data'])
            if task == 18:
                ack = response(cmd, 2, 'SUCCEEDED', 'OK', 'grasped',
                               {'target': 'mayo_scissors', 'gripConfirmation': 'TOOL_CONFIRMED'})
                send(ack)
                send(ack)
                delivery = inbox.get(timeout=4)
                self.assertEqual(delivery.topic, PREFIX + 'command')
                self.assertEqual(json.loads(delivery.payload)['data']['taskId'], 18)
                second = decode(delivery.payload, DEVICE, 'Command')
                self.assertNotEqual(second['data']['requestId'], cmd['data']['requestId'])
                self.assertNotEqual(second['sequenceId'], cmd['sequenceId'])
                self.assertEqual(second['body'], {'action': 'deliver', 'target': None,
                                                  'params': {'expectedTarget': 'mayo_scissors'}})
                cmd = second
            send(response(cmd, 2, 'SUCCEEDED', 'OK', 'done'))
            wait_for(lambda: self.link.pending is None)
            self.assertEqual(self.link.history[0]['packet']['body']['message'], 'done')

        self.speak('stop', 'none', source='acoustic_stop')
        msg = inbox.get(timeout=4)
        self.assertEqual((msg.topic, msg.qos, msg.retain), (PREFIX + 'command', 1, False))
        self.assertEqual(json.loads(msg.payload)['data']['taskId'], 0)
        stop = decode(msg.payload, DEVICE, 'Command')
        self.assertEqual(stop['body'], {'action': 'stop', 'target': None})
        send(response(stop, 1, 'SUCCEEDED', 'OK', 'confirmed',
                      dict(stopped=True, motion_state='STOPPED', gripperReleased=True, releaseAck='RELEASE_DONE', releaseStampNs=1)))
        wait_for(lambda: self.link.stop is None)
