"""Validate MQTT v1 envelopes and encode replies."""

import json
import time
from uuid import UUID


TERMINAL_STATES = {'SUCCEEDED', 'FAILED', 'REJECTED', 'CANCELED'}
TASK_STATES = TERMINAL_STATES | {'ACCEPTED', 'RUNNING', 'UNKNOWN'}
MAX_PACKET_BYTES = 16_384
HEARTBEAT_INTERVAL_SECONDS = 30


class ProtocolError(ValueError):
    def __init__(self, message, request=None, code='BAD_MESSAGE'):
        super().__init__(message)
        self.request = request
        self.code = code


def now_ms():
    return time.time_ns() // 1_000_000


def heartbeat(device, sequence):
    return {
        'Device': device, 'type': 'Heartbeat', 'timestamp': now_ms(),
        'sequenceId': sequence, 'data': {}, 'body': {},
    }


def request_key(request):
    return str(UUID(request['data']['requestId']))


def expires_at(request):
    return request['timestamp'] + request['data']['ttlMs']


def confirmed_grasp(body, target, *, reuse_held=False):
    result = body.get('result')
    return (body.get('action') == 'grasp' and body.get('state') == 'SUCCEEDED'
            and body.get('code') == 'OK' and isinstance(result, dict)
            and isinstance(target, str) and result.get('target') == target
            and (result.get('gripConfirmation') in ('ACTUATOR_ACK', 'TOOL_CONFIRMED')
                 or (reuse_held and result.get('gripConfirmation') == 'HELD_RECORD')))


def previous_session_stop(body):
    """Called only after matching the outstanding STOP and its event sequence."""
    return (body.get('action') == 'stop' and body.get('state') == 'UNKNOWN'
            and body.get('code') == 'STOP_SESSION_ENDED' and body.get('result') == {})


def confirmed_stop(body):
    result = body.get('result')
    return (body.get('action') == 'stop' and body.get('state') == 'SUCCEEDED'
            and body.get('code') == 'OK' and isinstance(result, dict)
            and result.get('stopped') is True and result.get('motion_state') == 'STOPPED'
            and result.get('gripperReleased') is True and result.get('releaseAck') == 'RELEASE_DONE'
            and type(result.get('releaseStampNs')) is int and result['releaseStampNs'] > 0)


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f'Duplicate JSON key: {key}')
        obj[key] = value
    return obj


def invalid_constant(value):
    raise ValueError(f'Invalid JSON constant: {value}')


def decode(payload, device, kind):
    if len(payload) > MAX_PACKET_BYTES:
        raise ProtocolError('JSON exceeds the packet size limit')
    try:
        request = json.loads(
            payload.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=invalid_constant
        )
    except (ValueError, RecursionError) as error:
        raise ProtocolError(f'Invalid JSON: {error}') from error
    if not isinstance(request, dict) or request.get('Device') != device:
        raise ProtocolError('Device does not match the topic')
    data = request.get('data')
    sequence = request.get('sequenceId')
    if not isinstance(data, dict) or type(sequence) is not int or not 0 <= sequence < 2**32:
        raise ProtocolError('Invalid data object or sequenceId')
    if not isinstance(data.get('requestId'), str):
        raise ProtocolError('requestId must be a UUID string')
    try:
        request_key(request)
    except ValueError as error:
        raise ProtocolError('requestId must be a UUID string') from error

    if request.get('type') != kind:
        raise ProtocolError('Message type does not match the topic', request)
    timestamp, ttl = request.get('timestamp'), data.get('ttlMs')
    if (type(timestamp) is not int or type(ttl) is not int
            or timestamp <= 0 or ttl <= 0 or timestamp + ttl >= 2**63):
        raise ProtocolError('timestamp and ttlMs must be positive integers', request)
    body = request.get('body')
    if not isinstance(body, dict):
        raise ProtocolError('body must be an object', request)
    if kind == 'Query':
        if body:
            raise ProtocolError('Query body must be empty', request)
    else:
        action, target = body.get('action'), body.get('target')
        if not isinstance(action, str) or not action or (target is not None and not isinstance(target, str)):
            raise ProtocolError('Invalid action or target', request, 'INVALID_PARAMS')
        if action in ('move_to_startup_pose', 'deliver', 'stop') and target is not None:
            raise ProtocolError('This action requires target=null', request, 'INVALID_PARAMS')
        params = body.get('params', {})
        if (set(body) - {'action', 'target', 'params'} or not isinstance(params, dict)
                or action == 'grasp_or_reuse'):
            raise ProtocolError('Invalid command body', request, 'INVALID_PARAMS')
        if params:
            reuse = (action == 'grasp' and set(params) == {'reuseHeld'}
                     and params['reuseHeld'] is True)
            expected = params.get('expectedTarget')
            guarded = (action == 'deliver' and set(params) == {'expectedTarget'}
                       and isinstance(expected, str) and expected.isascii() and expected.isidentifier())
            if not (reuse or guarded):
                raise ProtocolError('Invalid action params', request, 'INVALID_PARAMS')
        try:
            action.encode('utf-8')
            if target is not None:
                target.encode('utf-8')
        except UnicodeError as error:
            raise ProtocolError('Invalid Unicode in action or target', request) from error
        body = {'action': action, 'target': target}
        if params:
            body['params'] = params
    return {
        'Device': device, 'type': kind, 'timestamp': timestamp, 'sequenceId': sequence,
        'data': {'requestId': data['requestId'], 'ttlMs': ttl}, 'body': body,
    }


def reply(request, kind, body):
    return {
        'Device': request['Device'],
        'type': kind,
        'timestamp': now_ms(),
        'sequenceId': request['sequenceId'],
        'data': {'requestId': request['data']['requestId']},
        'body': body,
    }


def response(request, event_seq, state, code, message, result=None):
    return reply(request, 'Response', {
        'action': request['body']['action'],
        'eventSeq': event_seq,
        'state': state,
        'code': code,
        'message': message,
        'result': result if result is not None else {},
    })
