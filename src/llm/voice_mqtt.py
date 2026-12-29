"""Voice-only adapter for the deployed scrub-nurse v1 gateway."""
from collections import deque
from dataclasses import replace
import json
import threading
import time
from uuid import uuid4

import paho.mqtt.client as mqtt

from utilities.mqtt_broker.presence import valid_heartbeat
from utilities.mqtt_broker.protocol import TERMINAL_STATES, confirmed_grasp, confirmed_stop, previous_session_stop
from utilities.mqtt_broker.session import DEVICE, PREFIX, RELEASE_TIMEOUT, STOP_TIMEOUT, parse_message
from utilities.runtime.events import record_event
from .mapping import TOOLS, scrub_task
from .service import LLMService

# The deployed broker ACL still uses the independent voice-host identity.
HEARTBEAT = '/device/voice-host/v1/heartbeat'
HEARTBEAT_TIMEOUT = 90
REPLY_TIMEOUT = 15
PROGRESS_TIMEOUT = 60


def voice_config(path):
    from streamingcommand import StreamingConfig
    config = StreamingConfig.load(path)
    config.offline = True
    # Preserve competing endoscope intents so they can be recognized and rejected.
    pool = config.command.candidates or {}
    extra = {'I': ['grab', 'give', 'reset', 'stop'], 'T': [*TOOLS, 'scrub nurse', 'endoscope', 'none'],
             'P': ['none']}
    candidates = {key: list(dict.fromkeys([*pool.get(key, []), *values]))
                  for key, values in extra.items()}
    config.command = replace(config.command, candidates_file=None, candidates=candidates)
    return config


def command_body(slots):
    if slots.get('I') == 'stop':
        return {'action': 'stop', 'target': None}
    remote = scrub_task(slots)
    if remote is not None:
        index, target = remote
        return {'action': 'move_to_startup_pose' if index == 1 else 'grasp', 'target': target}
    raise ValueError(f'Unsupported scrub-nurse command: {slots}')


class VoiceService(LLMService):
    """Reuse the normal microphone, recording, LISTEN and Stop generation gates."""

    async def _dispatch(self, event, generation, expected_revision=None, *, scrub_revision=None, archive=None):
        with self.server.node.control_lock, self._lock:
            try:
                # request_stop already checked LISTEN and advanced the generation.
                accepted_stop = event['type'] == 'command.fast_stop' and event['slots']['I'] == 'stop'
                if not accepted_stop and (self._closed or not self._desired or self._generation != generation):
                    raise ValueError('Speech gate changed before dispatch.')
                slots = event['slots']
                packet = self.coordinator.send(command_body(slots), expected_revision, give=slots['I'] == 'give')
                result = {'type': 'mqtt.sent', 'packet': packet}
            except (ValueError, RuntimeError, OSError) as error:
                result = {'type': 'command.rejected', 'message': str(error)}
        self._publish({**result, 'segment_id': event.get('segment_id'), 'generation': generation,
                       'stop_id': event.get('stop_id'), 'stop_path': event.get('stop_path')}, archive=archive)


class VoiceCoordinator:
    """Track the original task and the latest priority Stop independently. Reconnects query its outcome, never repeat the action."""

    def __init__(self, settings, recorder):
        self.settings = settings
        self.recorder = recorder
        self.control_lock = threading.RLock()
        self.client = None
        self.connected = False
        self.revision = self.sequence = self.pulse = 0
        self.pending = None
        self.give_request = None
        self.unresolved = None
        self.stop = None
        self.stop_unconfirmed = False
        self.peer_until = 0
        self.history = deque(maxlen=60)
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, name='voice-mqtt', daemon=True)

    def snapshot(self):
        with self.control_lock:
            now = time.monotonic()
            self._expire(now)
            return {'id': 0, 'revision': self.revision, 'connected': self.connected,
                    'peer_online': self.connected and now < self.peer_until,
                    'unresolved': self.unresolved, 'stop': self.stop,
                    'stop_unconfirmed': self.stop_unconfirmed,
                    'broker': f'{self.settings.broker_host}:{self.settings.broker_port}',
                    'pending': self.pending, 'events': list(self.history)}

    def invalidate(self):
        with self.control_lock:
            self.revision += 1

    def _log(self, topic, packet):
        row = {'topic': topic, 'packet': packet}
        self.history.appendleft(row)
        record_event(self.recorder, 'mqtt', row)

    def _expire(self, now):
        if now >= self.peer_until:
            self.give_request = None
        if self.stop and not self.stop_unconfirmed and now >= self.stop_deadline:
            self._unconfirmed('Stop confirmation timed out.')
        if self.pending and now >= self.deadline:
            self._unknown('No fresh response before timeout.')

    def _unconfirmed(self, reason):
        if not self.stop_unconfirmed:
            self.stop_unconfirmed = True
            self.invalidate()
            self._log('local', {'type': 'Stop unconfirmed', 'data': self.stop['data'],
                                'body': {'action': 'stop', 'message': reason}})

    def _unknown(self, reason):
        if self.pending:
            self.give_request = None
            self.unresolved, self.pending = self.pending, None
            self.invalidate()
            self._log('local', {'type': 'Outcome unknown', 'data': self.unresolved['data'],
                                'body': {'message': reason}})

    def confirm_idle(self, request_id):
        with self.control_lock:
            if not self.unresolved or request_id != self.unresolved['data']['requestId']:
                raise ValueError('Request changed. Refresh the task status.')
            self._log('local', {'type': 'Operator verified idle', 'data': self.unresolved['data'],
                                'body': self.unresolved['body']})
            self.unresolved = None
            self.invalidate()

    def send(self, body, revision, *, give=False):
        with self.control_lock:
            if not self.connected or self.closed.is_set():
                raise ValueError('MQTT disconnected. Command discarded.')
            now = time.monotonic()
            self._expire(now)
            action = body['action']
            task_id = {'stop': 0, 'move_to_startup_pose': 1, 'grasp': 18 if give else 17, 'deliver': 18}[action]
            stopping = action == 'stop'
            if not stopping:
                if self.stop:
                    raise ValueError('Stop not confirmed. Motion blocked.')
                if self.unresolved:
                    raise ValueError('Previous outcome unknown. Verify remote status first.')
                if now >= self.peer_until:
                    raise ValueError('No recent scrub-nurse heartbeat. Command discarded.')
                if self.pending or revision != self.revision:
                    raise ValueError('Previous task pending or changed during speech. Check its outcome.')
            self.give_request = None
            self.sequence = (self.sequence + 1) % 2**32
            packet = {'Device': DEVICE, 'type': 'Command', 'timestamp': time.time_ns() // 1000000,
                      'sequenceId': self.sequence, 'data': {'requestId': str(uuid4()), 'ttlMs': 5000, 'taskId': task_id},
                      'body': body}
            if stopping:
                self.invalidate()
                self.stop = packet
                self.stop_event_seq = 0
                self.stop_unconfirmed = False
                self.stop_deadline = self.stop_next_query = now + STOP_TIMEOUT
                if self.unresolved:
                    self.next_query = now
                try:
                    self._publish('command', packet)
                except (ValueError, RuntimeError, OSError):
                    self._unconfirmed('Stop publication failed.')
                    raise
                return packet
            self._publish('command', packet)
            self.pending = packet
            if give and action == 'grasp':
                self.give_request = packet['data']['requestId']
            self.event_seq = 0
            self.next_query = now + 4
            self.deadline = now + REPLY_TIMEOUT
            self.invalidate()
            return packet

    def _finish_grasp(self, cmd, body):
        # Called under control_lock. The original request can authorize only one delivery.
        if not confirmed_grasp(body, cmd['body']['target']):
            reason = 'Delivery withheld. Verify instrument and grasp confirmation.'
        else:
            try:
                self.send({'action': 'deliver', 'target': None,
                           'params': {'expectedTarget': cmd['body']['target']}}, self.revision)
                return
            except (ValueError, RuntimeError, OSError) as exc:
                reason = f'Delivery not confirmed. Check the remote controller. {exc}'
        self._log('local', {'type': 'Give interrupted', 'data': cmd['data'],
                            'body': {'action': 'deliver', 'message': reason}})

    def _publish(self, suffix, packet):
        topic = PREFIX + suffix
        info = self.client.publish(topic, json.dumps(packet), qos=1, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ValueError(mqtt.error_string(info.rc))
        self._log(topic, packet)

    def _message(self, client, userdata, msg):
        if msg.retain:
            return
        packet = parse_message(msg.payload)
        if packet is None:
            return
        if msg.topic == PREFIX + 'heartbeat' and valid_heartbeat(packet, DEVICE):
            with self.control_lock:
                now = time.monotonic()
                if now >= self.peer_until or packet['sequenceId'] == 0:
                    self.give_request = None
                    self.invalidate()
                self.peer_until = now + HEARTBEAT_TIMEOUT
            return
        if msg.topic != PREFIX + 'response':
            return
        body = packet['body']
        request_id = packet['data'].get('requestId')
        correlation = getattr(getattr(msg, 'properties', None), 'CorrelationData', None)
        if not isinstance(request_id, str) or (correlation is not None and request_id.encode() != correlation):
            return
        with self.control_lock:
            self._expire(time.monotonic())
            stopping = self.stop is not None and request_id == self.stop['data']['requestId']
            cmd = self.stop if stopping else (self.pending or self.unresolved)
            if not cmd or request_id != cmd['data']['requestId'] or packet['sequenceId'] != cmd['sequenceId']:
                return
            if packet.get('type') == 'Error':
                self._log(msg.topic, packet)
                if stopping and body.get('code') != 'PENDING':
                    self._unconfirmed('Gateway could not verify Stop.')
                elif not stopping and body.get('code') != 'PENDING':
                    self._unknown('Gateway cannot verify the request.')
                return  # A query error cannot prove that the robot stopped.
            seq, state = body.get('eventSeq'), body.get('state')
            previous = self.stop_event_seq if stopping else self.event_seq
            if (packet.get('type') != 'Response' or type(seq) is not int or seq <= previous
                    or body.get('action') != cmd['body']['action']
                    or state not in (*TERMINAL_STATES, 'ACCEPTED', 'RUNNING', 'UNKNOWN')):
                return
            self._log(msg.topic, packet)
            if stopping:
                self.stop_event_seq = seq
                if confirmed_stop(body) or previous_session_stop(body):
                    self.stop = None
                    self.stop_unconfirmed = False
                    self.invalidate()
                elif state == 'RUNNING' and body.get('code') == 'RELEASING' and not self.stop_unconfirmed:
                    self.stop_deadline = self.stop_next_query = time.monotonic() + RELEASE_TIMEOUT
                elif state in TERMINAL_STATES or state == 'UNKNOWN':
                    self._unconfirmed('Remote standstill or release not confirmed.')
                return
            self.event_seq = seq
            if state in TERMINAL_STATES:
                follow_up = self.give_request == request_id
                self.give_request = self.pending = self.unresolved = None
                self.invalidate()
                if follow_up:
                    self._finish_grasp(cmd, body)
            elif state == 'UNKNOWN':
                self._unknown('Gateway cannot confirm the outcome.')
            else:
                self.pending, self.unresolved = cmd, None
                self.deadline = time.monotonic() + PROGRESS_TIMEOUT

    def _connected(self, client, userdata, flags, reason, properties):
        if not reason.is_failure:
            client.subscribe([(PREFIX + suffix, mqtt.SubscribeOptions(
                qos=qos, retainAsPublished=True, retainHandling=2))
                for suffix, qos in [('response', 1), ('heartbeat', 0)]])

    def _subscribed(self, client, userdata, mid, reasons, properties):
        with self.control_lock:
            self.connected = len(reasons) == 2 and not any(r.is_failure for r in reasons)
            self.next_pulse = 0
            self.invalidate()

    def _tick(self):
        with self.control_lock:
            now = time.monotonic()
            self._expire(now)
            if not self.connected:
                return
            if now >= self.next_pulse:
                pulse = {'Device': 'voice-host', 'type': 'Heartbeat', 'sequenceId': self.pulse,
                         'timestamp': time.time_ns() // 1000000, 'data': {}, 'body': {}}
                self.client.publish(HEARTBEAT, json.dumps(pulse), qos=0, retain=False)
                self.pulse = (self.pulse + 1) % 2**32
                self.next_pulse = now + self.settings.heartbeat_interval_s
            if self.stop and now >= self.stop_next_query:
                self.stop_next_query = now + 5
                self._publish('query', {**self.stop, 'type': 'Query', 'body': {},
                                        'timestamp': time.time_ns() // 1000000})
            original = self.pending or (self.unresolved if self.stop else None)
            if original and now >= self.next_query:
                self.next_query = now + 5
                self._publish('query', {**original, 'type': 'Query', 'body': {},
                                        'timestamp': time.time_ns() // 1000000})

    def _run(self):
        while not self.closed.is_set():
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
            client.on_connect = self._connected
            client.on_subscribe = self._subscribed
            client.on_message = self._message
            client.connect_timeout = 3
            self.client = client
            try:
                client.connect(self.settings.broker_host, self.settings.broker_port, keepalive=15)
                while not self.closed.is_set() and client.loop(timeout=0.25) == mqtt.MQTT_ERR_SUCCESS:
                    self._tick()
            except (OSError, ValueError) as error:
                with self.control_lock:
                    self._log('connection', {'type': 'Error', 'body': {'message': str(error)}})
            finally:
                with self.control_lock:
                    self.connected = False
                    self.give_request = None
                    self.peer_until = 0
                    self._expire(time.monotonic())
                    self.invalidate()
                client.disconnect()
            self.closed.wait(3)

    def close(self):
        self.closed.set()
        self.thread.join(timeout=5)
