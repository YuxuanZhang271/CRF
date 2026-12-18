"""Windows task and STOP request state for the sn_mqtt v1 gateway."""

from collections import deque
import json
from threading import Event, RLock
import time
from uuid import uuid4

from .presence import valid_heartbeat

DEVICE = 'scrub-nurse'
PREFIX = f'/device/{DEVICE}/v1/'
HEARTBEAT = PREFIX + 'heartbeat'
RESPONSE = PREFIX + 'response'
COMMAND = PREFIX + 'command'
QUERY = PREFIX + 'query'
TOOLS = ('clip', 'curved_grasper', 'forceps', 'gauze', 'laparoscopic_scissors',
         'mayo_scissors', 'needle_holder', 'straight_grasper')
TERMINAL = {'SUCCEEDED', 'FAILED', 'REJECTED', 'CANCELED'}
OUTCOMES = {'RELEASED', 'ARRIVED_HOLDING', 'ARRIVED_NO_RELEASE'}
TTL_MS = 5000
FIRST_REPLY_S = 6
RELEASE_REPLY_S = 12  # Gateway allows 11 seconds after RELEASING.
STOP_QUERY_INTERVAL_S = 5
STOP_QUERY_LIMIT = 3
EXECUTION_S = 120


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('Duplicate JSON key')
    return obj


def parse_message(payload):
    if len(payload) > 16384:
        return None
    try:
        msg = json.loads(payload.decode('utf-8'), object_pairs_hook=unique_object)
        if (isinstance(msg, dict) and msg.get('Device') == DEVICE
                and type(msg.get('timestamp')) is int and 0 < msg['timestamp'] < 2**63
                and type(msg.get('sequenceId')) is int and 0 <= msg['sequenceId'] < 2**32
                and isinstance(msg.get('data'), dict) and isinstance(msg.get('body'), dict)):
            msg_str = json.dumps(msg, ensure_ascii=False, allow_nan=False)
            msg_str.encode('utf-8')  # Reject unpaired surrogates before serving HTTP.
            return msg
    except (ValueError, RecursionError):
        pass
    return None


class RemoteTasks:
    """One active operation. Only the network worker publishes, never the UI thread."""

    def __init__(self, interval=30, clock=time.monotonic):
        self.lock = RLock()
        self.clock = clock
        self.timeout = 3 * interval
        self.connection = 'Starting'
        self.reason = ''
        self.heartbeat = None
        self.revision = uuid4().hex
        self.sequence = 0
        self.task = None
        self.pending = None
        self.samples = deque(maxlen=120)
        self.stop_status = None
        self.stop_id = None
        self.stop_queries_left = 0
        # This event bounds shutdown waiting. Only a verified reply confirms STOP.
        self.stop_done = Event()
        self.stop_done.set()

    def _unknown(self, reason):
        self.task.update(state='UNKNOWN', message=reason, continue_give=False)
        self.query_at = self.clock()

    def _lost(self, reason):
        self.heartbeat = None
        self.samples.clear()
        if not self.stop_done.is_set():
            self._end_stop('UNKNOWN', 'Connection lost')
        self.revision = uuid4().hex
        if self.pending and not self._missing_task():
            self._unknown(reason)
        elif self.task and self.task['state'] == 'QUEUED':
            self.task.update(state='CANCELED', message=reason, continue_give=False)

    def link(self, state, reason=''):
        with self.lock:
            self._lost('Connection lost. Check the remote robot.')
            self.connection, self.reason = state, reason

    def _expire(self):
        now = self.clock()
        if self.heartbeat is not None and now - self.heartbeat >= self.timeout:
            self._lost('Heartbeat expired.')
            self.connection = 'Offline'
        if not self.stop_done.is_set() and now >= self.stop_deadline:
            self._end_stop('UNKNOWN', 'No confirmation before timeout')
        if self.pending and self.task['state'] != 'UNKNOWN' and now >= self.deadline:
            self._unknown('Response timeout. Checking the original request.')
        if self._queued() and now >= self.deadline:
            self.task.update(state='CANCELED', message='Dispatch timed out.', continue_give=False)

    def _queued(self):
        return self.task is not None and self.task['state'] == 'QUEUED'

    def snapshot(self):
        with self.lock:
            self._expire()
            age = None if self.heartbeat is None else round(self.clock() - self.heartbeat, 1)
            return dict(connection=self.connection, reason=self.reason, heartbeat_age_s=age,
                        revision=self.revision, busy=self._busy(), task_busy=bool(self.pending or self._queued()),
                        stop=self.stop_status.copy() if self.stop_status else None,
                        task=self.task.copy() if self.task else None)

    def latency(self):
        with self.lock:
            self._expire()
            now = self.clock()
            return [{'age_s': round(now - at, 3), 'ms': ms} for at, ms in self.samples if now - at < 60]

    def _missing_task(self):
        return self.pending and self.task['state'] == 'UNKNOWN' and self.task['code'] == 'NOT_FOUND'

    def _stop_held(self):
        return self.stop_status and self.stop_status['state'] not in ('SUCCEEDED', 'OFFLINE')

    def _busy(self):
        return bool(self.pending or self._queued() or self._stop_held())

    def reserve(self, index, target, revision):
        if type(index) is not int or index not in (1, 17, 18):
            raise ValueError('Expected Scrub Nurse task 1, 17 or 18.')
        if (index == 1 and target is not None) or (index != 1 and target not in TOOLS):
            raise ValueError('Reset takes no instrument. Grab and Give require a supported instrument.')
        with self.lock:
            self._expire()
            if self.connection != 'Online':
                raise RuntimeError('Waiting for Scrub Nurse handshake.')
            if revision != self.revision or self._busy():
                raise RuntimeError('Remote task changed or is still pending.')
            self.revision = uuid4().hex
            self.stop_status = None
            self.task = dict(index=index, target=target, step=1, state='QUEUED',
                             continue_give=index == 18, message='', code='', outcome=None)
            self.deadline = self.clock() + TTL_MS / 1000

    def interrupt(self):
        """Withdraw unsent work without generating a network command on cleanup."""
        with self.lock:
            self.revision = uuid4().hex
            if self.task:
                self.task['continue_give'] = False
                if self._queued():
                    self.task.update(state='CANCELED', message='Not sent. Check remote instrument state.')

    def request_stop(self):
        """Prioritize Task 0 independently of any action already in flight."""
        with self.lock:
            self._expire()
            self.interrupt()
            if self.connection != 'Online':
                if not self._stop_held():
                    self.stop_status = dict(state='OFFLINE', message='No gateway handshake')
                return
            if not self.stop_done.is_set() and self.stop_status['state'] == 'QUEUED':
                return
            self.stop_id = None
            self.stop_queries_left = 0
            self.stop_status = dict(state='QUEUED', message='')
            self.stop_deadline = self.clock() + TTL_MS / 1000
            self.stop_done.clear()

    def _end_stop(self, state, message):
        self.stop_status.update(state=state, message=message)
        self.stop_done.set()
        if state in TERMINAL:
            self.stop_id = None
        if state != 'UNKNOWN':
            self.stop_queries_left = 0
        if state == 'SUCCEEDED':
            self.revision = uuid4().hex
            self._retire_missing_task()

    def _retire_missing_task(self):
        # No task can be reserved between STOP and confirmation. Keep the
        # interrupted task's outcome UNKNOWN, and never resume its Give chain.
        if self._missing_task() and self.stop_status and self.stop_status['state'] == 'SUCCEEDED':
            self.pending = None

    def _receive_stop(self, packet):
        body = packet['body']
        code, message = body.get('code'), body.get('message')
        if not isinstance(code, str) or not isinstance(message, str):
            return
        if packet.get('type') == 'Error':
            if code != 'PENDING':
                self._end_stop('ERROR', code)
            return
        seq, state = body.get('eventSeq'), body.get('state')
        if (packet.get('type') != 'Response' or body.get('action') != 'stop'
                or type(seq) is not int or seq <= self.stop_event_seq
                or not isinstance(body.get('result'), dict)
                or not isinstance(state, str) or state not in TERMINAL | {'ACCEPTED', 'RUNNING', 'UNKNOWN'}):
            return
        self.stop_event_seq = seq
        if state == 'SUCCEEDED' and code == 'OK':
            result = body['result']
            stamp = result.get('releaseStampNs')
            # Older v1 replies only have the explicit stopped flag. Reject
            # contradictory motion feedback whenever the controller supplies it.
            if (result.get('stopped') is True
                    and ('motion_state' not in result or result['motion_state'] == 'STOPPED')
                    and result.get('gripperReleased') is True
                    and result.get('releaseAck') == 'RELEASE_DONE' and type(stamp) is int and stamp > 0):
                self._end_stop('SUCCEEDED', message)
            elif not self.stop_done.is_set():
                self._end_stop('UNKNOWN', 'Missing standstill or release confirmation')
        elif state in ('ACCEPTED', 'RUNNING'):
            if not self.stop_done.is_set():
                self.stop_status.update(state=state, message=message)
            if state == 'RUNNING' and code == 'RELEASING':
                self.stop_deadline = self.stop_query_at = self.clock() + RELEASE_REPLY_S
        else:
            self._end_stop('UNKNOWN' if state == 'SUCCEEDED' else state, code)

    def pump(self, publish):
        """Called only in the MQTT loop. publish enqueues a packet without waiting for ACK."""
        with self.lock:
            self._expire()
            if self.connection != 'Online':
                return
            now = self.clock()
            if not self.stop_done.is_set() and self.stop_status['state'] == 'QUEUED':
                self.sequence = (self.sequence + 1) % 2**32
                self.stop_id = str(uuid4())
                self.stop_sequence = self.sequence
                self.stop_event_seq = 0
                self.stop_status.update(state='PENDING', request_id=self.stop_id)
                self.stop_deadline = self.stop_query_at = now + FIRST_REPLY_S
                self.stop_queries_left = STOP_QUERY_LIMIT
                publish(COMMAND, dict(Device=DEVICE, type='Command', timestamp=time.time_ns() // 1_000_000,
                                      sequenceId=self.stop_sequence, data=dict(requestId=self.stop_id, ttlMs=TTL_MS),
                                      body=dict(action='stop', target=None)))
                return
            if self.stop_queries_left and now >= self.stop_query_at:
                self.stop_queries_left -= 1
                self.stop_query_at = now + STOP_QUERY_INTERVAL_S
                publish(QUERY, dict(Device=DEVICE, type='Query', timestamp=time.time_ns() // 1_000_000,
                                    sequenceId=self.stop_sequence, data=dict(requestId=self.stop_id, ttlMs=TTL_MS),
                                    body={}))
                return
            if self._queued():
                action = ('move_to_startup_pose' if self.task['index'] == 1 else
                          'deliver' if self.task['step'] == 2 else 'grasp')
                target = self.task['target'] if action == 'grasp' else None
                self.sequence = (self.sequence + 1) % 2**32
                self.pending_sequence = self.sequence
                self.pending = str(uuid4())
                self.event_seq = 0
                self.task.update(state='PENDING', action=action, request_id=self.pending,
                                 code='', message='')
                self.sent = now
                self.deadline = now + FIRST_REPLY_S
                kind, topic, body = 'Command', COMMAND, {'action': action, 'target': target}
                if action == 'deliver':
                    body['params'] = {'expectedTarget': self.task['target']}
            elif (self.pending and self.task['state'] == 'UNKNOWN' and not self._missing_task()
                  and now >= self.query_at):
                kind, topic, body = 'Query', QUERY, {}
                self.query_at = now + 10
            else:
                return
            publish(topic, dict(Device=DEVICE, type=kind, timestamp=time.time_ns() // 1_000_000,
                                sequenceId=self.pending_sequence, data=dict(requestId=self.pending, ttlMs=TTL_MS),
                                body=body))

    def receive(self, topic, packet):
        with self.lock:
            self._expire()
            if topic == HEARTBEAT and valid_heartbeat(packet, DEVICE):
                if self.connection in ('Waiting', 'Online', 'Offline'):
                    if packet['sequenceId'] == 0 and self.heartbeat is not None:
                        self._lost('Gateway reconnected. Check the remote robot.')
                    self.connection = 'Online'
                    self.heartbeat = self.clock()
                return
            if topic != RESPONSE or self.connection != 'Online':
                return
            key = packet['data'].get('requestId')
            if self.stop_id and key == self.stop_id and packet['sequenceId'] == self.stop_sequence:
                self._receive_stop(packet)
                return
            if not self.pending or key != self.pending or packet['sequenceId'] != self.pending_sequence:
                return
            body = packet['body']
            code, message = body.get('code'), body.get('message')
            if not isinstance(code, str) or not isinstance(message, str):
                return
            if packet.get('type') == 'Error':
                if self._missing_task():
                    return
                if self.task['state'] == 'PENDING':
                    self._sample()
                self.task.update(code=code)
                self._unknown(message)
                self.query_at += 10
                self._retire_missing_task()
                return
            seq, state, result = body.get('eventSeq'), body.get('state'), body.get('result')
            if (packet.get('type') != 'Response' or body.get('action') != self.task['action']
                    or type(seq) is not int or seq <= self.event_seq or not isinstance(result, dict)
                    or not isinstance(state, str) or state not in TERMINAL | {'ACCEPTED', 'RUNNING', 'UNKNOWN'}):
                return
            self.event_seq = seq
            if self.task['state'] == 'PENDING' and state in ('ACCEPTED', 'REJECTED'):
                self._sample()
            self.task.update(state=state, message=message, code=code)
            if state == 'UNKNOWN':
                self._unknown(message)
                self.query_at += 10
            elif state in TERMINAL:
                self._finish(state, result)
            else:
                self.deadline = self.clock() + EXECUTION_S

    def _sample(self):
        now = self.clock()
        self.samples.append((now, round((now - self.sent) * 1000, 2)))

    def _finish(self, state, result):
        task = self.task
        self.pending = None
        if state != 'SUCCEEDED':
            task['continue_give'] = False
            return
        if task['action'] == 'grasp':
            if (task['code'] != 'OK' or result.get('target') != task['target']
                    or result.get('gripConfirmation') != 'ACTUATOR_ACK'):
                task.update(state='FAILED', message='Unexpected grasp result. Verify instrument.')
            elif task['continue_give']:
                task.update(step=2, state='QUEUED', grasp_request_id=task['request_id'])
                self.deadline = self.clock() + TTL_MS / 1000
            elif task['index'] == 18:
                task.update(state='CANCELED', message='Grasp succeeded. Delivery withheld.')
        elif task['action'] == 'deliver':
            outcome = result.get('outcome')
            if isinstance(outcome, str) and outcome in OUTCOMES:
                task['outcome'] = outcome
            else:
                task.update(state='FAILED', message='Unrecognized delivery result. Verify instrument.')
        task['continue_give'] = False
