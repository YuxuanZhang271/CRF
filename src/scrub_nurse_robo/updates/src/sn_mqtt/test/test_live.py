"""No network, ROS graph, hardware or weights required."""

import json
from queue import Queue, SimpleQueue
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from std_msgs.msg import String

from sn_mqtt.journal import Journal
from sn_mqtt.mqtt_bridge import MqttBridge
from sn_mqtt.protocol import ProtocolError, decode, now_ms
from sn_mqtt.telemetry import JOINTS, Telemetry, ordered


def command(action='stop', target=None):
    return dict(Device='scrub-nurse', type='Command', timestamp=now_ms(), sequenceId=8,
                data=dict(requestId=str(uuid4()), ttlMs=5000), body=dict(action=action, target=target))


def message(packet):
    return NS(topic='cmd' if packet['type'] == 'Command' else 'query',
              retain=False, payload=json.dumps(packet).encode())


def gateway(path=':memory:'):
    bridge = object.__new__(MqttBridge)
    bridge.device = 'scrub-nurse'
    bridge._start_session(path)
    bridge.inflight = 'busy'
    bridge.incoming = Queue(1)
    bridge.priority = SimpleQueue()
    bridge.incoming_guard = NS(trigger=lambda: None)
    bridge.command_topic, bridge.query_topic, bridge.response_topic = 'cmd', 'query', 'response'
    bridge.sent, bridge.events = [], []
    bridge.arm_commands = NS(publish=bridge.sent.append, get_subscription_count=lambda: 1)
    bridge.publish = bridge.events.append
    bridge.telemetry = telemetry()
    bridge.telemetry.node = bridge
    return bridge


def test_stop_bypasses_busy_expiration_and_full_queue():
    bridge = gateway()
    packet = command()
    packet['timestamp'] = 1
    bridge.on_message(None, None, message(command('deliver')))
    bridge.on_message(None, None, message(packet))
    bridge.drain_incoming()
    assert [c.action for c in bridge.sent] == ['stop']
    assert bridge.inflight == 'busy'
    assert [e['body']['code'] for e in bridge.events] == ['OK', 'STOPPING']
    bridge.handle_message(message(packet))
    assert len(bridge.sent) == 1 and bridge.events[-1] == bridge.events[0]
    other = command()
    bridge.handle_message(message(other))
    assert len(bridge.sent) == len(bridge.stops) == 2
    key = packet['data']['requestId']
    bridge.on_arm_event(stop_ack(key))
    assert len(bridge.stops) == 1 and key not in bridge.stops
    packet.update(type='Query', timestamp=now_ms(), body={})
    bridge.handle_message(message(packet))
    assert bridge.events[-1]['body']['state'] == 'SUCCEEDED'
    assert len(bridge.sent) == 2


def test_missing_controller_never_confirms():
    bridge = gateway()
    bridge.inflight = None
    bridge.arm_commands.get_subscription_count = lambda: 0
    bridge.fallback_halt = NS(publish=lambda msg: None)
    bridge.fallback_cancel = []
    bridge.handle_message(message(command()))
    key = bridge.sent[0].request_id
    bridge.stops[key] -= 6
    bridge.check_inflight()
    assert bridge.events[-1]['body']['state'] == 'UNKNOWN'
    assert bridge.stops == {key: None}
    bridge.handle_message(message(command('deliver')))
    assert bridge.events[-1]['body']['code'] == 'STOPPING'


@pytest.mark.parametrize('state', ['PENDING', 'ACCEPTED', 'RUNNING', 'UNKNOWN'])
def test_stop_is_scoped_to_gateway_process(tmp_path, state):
    path = tmp_path / 'requests.sqlite3'
    old = command()
    key = old['data']['requestId']
    journal = Journal(path)
    journal.remember_stop(key, old)
    if state != 'PENDING':
        journal.save_event(key, old, None, state, 'STOP_UNCONFIRMED' if state == 'UNKNOWN' else 'OK', '')
    journal.close()

    bridge = gateway(path)
    bridge.inflight = None
    bridge.handle_message(message(dict(old, type='Query', body={}, timestamp=now_ms())))
    archived = bridge.events[-1]
    assert archived['body']['state'] == 'UNKNOWN'
    assert archived['body']['code'] == 'STOP_SESSION_ENDED'
    assert archived['body']['eventSeq'] == (1 if state == 'PENDING' else 2)
    bridge.handle_message(message(old))
    assert not bridge.sent and bridge.events[-1] == archived
    bridge.handle_message(message(command('move_to_startup_pose')))
    assert [c.action for c in bridge.sent] == ['move_to_startup_pose']

    bridge.handle_message(message(command()))
    current = bridge.sent[-1].request_id
    bridge.stops[current] -= 6
    bridge.check_inflight()
    bridge.on_arm_event(stop_ack(key))
    assert bridge.stops == {current: None}
    assert not bridge.telemetry.out
    bridge.on_arm_event(stop_ack(current))
    assert not bridge.stops
    bridge.journal.close()

    reopened = Journal(path)
    assert reopened.get(key)[1] == archived
    assert reopened.get(current)[1]['body']['state'] == 'SUCCEEDED'
    reopened.close()


def test_bad_stop_target():
    with pytest.raises(ProtocolError):
        decode(message(command(target='forceps')).payload, 'scrub-nurse', 'Command')


@pytest.mark.parametrize('action,params', [
    ('grasp', {'reuseHeld': 1}), ('grasp', {'expectedTarget': 'forceps'}),
    ('stop', {'reuseHeld': True}), ('deliver', {'reuseHeld': True}),
    ('deliver', {'expectedTarget': ''}), ('deliver', {'expectedTarget': None}),
    ('deliver', {'expectedTarget': 'clip', 'unknown': 1}), ('grasp_or_reuse', {}),
])
def test_invalid_give_params(action, params):
    packet = command(action, 'forceps' if action.startswith('grasp') else None)
    packet['body']['params'] = params
    with pytest.raises(ProtocolError) as caught:
        decode(message(packet).payload, 'scrub-nurse', 'Command')
    assert caught.value.code == 'INVALID_PARAMS'


def test_reuse_and_guarded_delivery_keep_request_identity():
    bridge = gateway()
    bridge.inflight = None
    packet = command('grasp', 'forceps')
    packet['body']['params'] = {'reuseHeld': True}
    bridge.handle_message(message(packet))
    first = bridge.sent[0]
    assert (first.action, first.target) == ('grasp_or_reuse', 'forceps')
    result = dict(target='forceps', gripConfirmation='HELD_RECORD')
    bridge.on_arm_event(NS(request_id=first.request_id, state='SUCCEEDED', code='OK',
                           message='held', result_json=json.dumps(result)))
    assert bridge.events[-1]['body']['action'] == 'grasp'
    assert bridge.events[-1]['body']['result'] == result
    bridge.handle_message(message(packet))
    assert bridge.events[-1] == bridge.events[-2]
    packet['body'].pop('params')
    bridge.handle_message(message(packet))
    assert bridge.events[-1]['body']['code'] == 'ID_CONFLICT'
    delivery = command('deliver')
    delivery['body']['params'] = {'expectedTarget': 'forceps'}
    bridge.handle_message(message(delivery))
    assert len(bridge.sent) == 2
    assert (bridge.sent[1].action, bridge.sent[1].target) == ('deliver', 'forceps')


def telemetry():
    t = object.__new__(Telemetry)
    t.grasp = t.gripper = t.delivery = t.hand = t.visible = None
    t.release_stamp, t.pending_release = -1, None
    t.changed, t.out = {}, []
    t.node = NS(inflight=None, stops={})
    t.emit = lambda *args, **kwargs: t.out.append(args) or True
    return t


def stop_ack(key, release_id=None):
    return NS(request_id=key, state='SUCCEEDED', code='OK', message='confirmed',
              result_json=json.dumps(dict(stopped=True, gripperReleased=True, releaseAck='RELEASE_DONE',
                                          releaseRequestId=release_id or key, releaseStampNs=2000000123)))


@pytest.mark.parametrize('after_grasp', [True, False])
def test_stop_reports_one_correlated_release_despite_early_and_late_events(after_grasp):
    bridge = gateway()
    bridge.inflight = None
    t = bridge.telemetry
    if after_grasp:
        t.start_grasp(String(data=str(uuid4())))
    packets = []
    t.emit = lambda *args, **kwargs: packets.append((args, kwargs)) or True
    request = command()
    bridge.handle_message(message(request))
    key = bridge.sent[0].request_id
    for state in ('EXECUTING', 'ACTUATOR_ACK'):
        raw = String(data=json.dumps(dict(command='RELEASE', state=state, ack='RELEASE_DONE',
                                          stamp=dict(sec=2, nanosec=100))))
        t.gripper_event(raw)
    assert not packets
    bridge.on_arm_event(stop_ack(key))
    bridge.on_arm_event(stop_ack(key))
    bridge.handle_message(message(request))
    t.gripper_event(raw)
    t.connected()
    assert not bridge.stops and len(bridge.sent) == len(packets) == 1
    (stream, body, stamp), options = packets[0]
    assert stream == 'robot.gripper' and options['request'] == key
    assert body['command'] == 'RELEASE' and body['state'] == 'ACTUATOR_ACK'
    assert body['ack'] == 'RELEASE_DONE' and stamp == dict(sec=2, nanosec=123)
    assert body['graspRequestId'] == t.grasp


def test_overlapping_stops_share_one_report_and_retry_on_reconnect():
    bridge = gateway()
    for _ in range(2):
        bridge.handle_message(message(command()))
    first, second = [req.request_id for req in bridge.sent]
    t = bridge.telemetry
    t.emit = lambda *args, **kwargs: False
    bridge.on_arm_event(stop_ack(first))
    bridge.on_arm_event(stop_ack(second, first))
    t.emit = lambda *args, **kwargs: t.out.append(kwargs['request']) or True
    t.connected()
    t.connected()
    assert t.out == [first] and not bridge.stops


def test_stop_release_has_separate_timeout_and_does_not_unlock_on_missing_ack():
    bridge = gateway()
    bridge.inflight = None
    bridge.handle_message(message(command()))
    key = bridge.sent[0].request_id
    for code in ('OK', 'RELEASING'):
        bridge.on_arm_event(NS(request_id=key, state='RUNNING', code=code, message=code,
                               result_json='{"stopped":true,"gripperReleased":null}'))
    assert bridge.events[-1]['body']['code'] == 'RELEASING'
    bridge.stops[key] -= 5.
    bridge.check_inflight()
    assert bridge.events[-1]['body']['state'] == 'RUNNING'
    bridge.stops[key] -= 7.
    bridge.check_inflight()
    assert bridge.events[-1]['body']['code'] == 'RELEASE_UNCONFIRMED'
    assert bridge.stops[key] is None and not bridge.telemetry.out
    bridge.handle_message(message(command('deliver')))
    assert bridge.events[-1]['body']['code'] == 'STOPPING'
    bridge.on_arm_event(stop_ack(key))
    assert not bridge.stops and len(bridge.telemetry.out) == 1


def test_changes_only_after_grasp_including_empty_inventory():
    t = telemetry()
    key = str(uuid4())
    def detect(counts):
        t.detection(String(data=json.dumps(dict(requestId=key, counts=counts, status='OK',
                                               stamp=None, frameId='cam', objects=[]))))
    ack = String(data='{"command":"RESET","state":"ACTUATOR_ACK"}')
    t.gripper_event(ack)
    detect({})
    assert not t.out
    t.start_grasp(String(data=key))
    t.gripper_event(ack)
    t.gripper_event(String(data='{"command":"GRASP","state":"EXECUTING"}'))
    t.gripper_event(String(data='{"command":"GRASP","state":"ACTUATOR_ACK"}'))
    detect({'clip': 2, 'forceps': 1})
    detect({'forceps': 1, 'clip': 2})
    detect({'forceps': 1, 'clip': 1})
    detect({})
    detect({})
    assert [r[0] for r in t.out] == ['robot.gripper']*3 + ['perception.instrument']*3
    assert t.out[-1][1]['counts'] == {}


@pytest.mark.parametrize('phase', ['TRACKING', 'BRAKING', 'FINAL_APPROACH'])
def test_hand_only_during_delivery(monkeypatch, phase):
    t = telemetry()
    clock = [0.]
    monkeypatch.setattr('sn_mqtt.telemetry.monotonic', lambda: clock[0])
    t.fresh = lambda msg: False
    t.report_hand()
    t.phase(String(data=phase))
    for clock[0] in (0., .2, .8, 1., 1.1, 2.):
        t.report_hand()
    assert len(t.out) == 3 and t.out[-1][1]['pose'] is None
    assert t.out[-1][1]['phase'] == phase
    t.phase(String(data='STOPPING'))
    clock[0] = 4.
    t.report_hand()
    assert len(t.out) == 3


def test_joint_name_mapping_and_invalid_feedback():
    assert ordered(list(reversed(JOINTS)), range(6)) == [5, 4, 3, 2, 1, 0]
    assert ordered(JOINTS, []) is None
    assert ordered(JOINTS, [float('nan')]*6) is None


def test_stop_survives_journal_write_failure():
    bridge = gateway()
    bridge.journal.db.execute('PRAGMA query_only=1')
    stop = command()
    bridge.handle_message(message(stop))
    bridge.handle_message(message(stop))
    assert len(bridge.sent) == 1
    assert bridge.journal.get(bridge.sent[0].request_id)[1]['body']['state'] == 'ACCEPTED'
    bridge.handle_message(message(command('deliver')))
    assert bridge.events[-1]['body']['code'] == 'JOURNAL_UNAVAILABLE'
