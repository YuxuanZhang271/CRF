"""Exercise the real two-command coordinator with an offline MQTT client."""
import json
from types import SimpleNamespace as NS

import pytest

from mqtt_broker.console import Console, now_ms


def connected_console():
    c = Console(NS(mqtt_host='127.0.0.1', mqtt_port=1883, mqtt_tls=False))
    c.connected = True
    sent = []
    c.client = NS(is_connected=lambda: True,
                  publish=lambda topic, raw, **kw: sent.append(json.loads(raw)) or NS(rc=0))
    return c, sent


def setup_chain():
    c, sent = connected_console()
    c.submit(dict(device='scrub-nurse', action='give', target='forceps'))
    packet = sent[0]
    reply = dict(Device='scrub-nurse', type='Response', sequenceId=packet['sequenceId'],
                 timestamp=now_ms(), data=dict(requestId=packet['data']['requestId']),
                 body=dict(action='grasp', state='SUCCEEDED', code='OK', eventSeq=2,
                           result=dict(target='forceps', gripConfirmation='ACTUATOR_ACK')))
    return c, sent, reply


def accept(c, packet):
    c.on_message(None, None, NS(topic='/device/scrub-nurse/v1/response', retain=False,
                                qos=1, payload=json.dumps(packet).encode()))


@pytest.mark.parametrize('confirmation', ['ACTUATOR_ACK', 'HELD_RECORD'])
def test_deliver_once_from_confirmed_grasp(confirmation):
    c, sent, packet = setup_chain()
    packet['body']['result']['gripConfirmation'] = confirmation
    assert sent[0]['body'] == dict(action='grasp', target='forceps', params={'reuseHeld': True})
    accept(c, packet)
    accept(c, packet)
    assert [p['body']['action'] for p in sent] == ['grasp', 'deliver']
    assert sent[0]['data']['requestId'] != sent[1]['data']['requestId']
    assert sent[1]['body'] == dict(action='deliver', target=None, params={'expectedTarget': 'forceps'})
    assert ('跳过抓取' in c.chain['message']) == (confirmation == 'HELD_RECORD')


def test_plain_delivery_and_grasp_are_not_combined():
    c, sent = connected_console()
    c.submit(dict(device='scrub-nurse', action='deliver'))
    c.submit(dict(device='scrub-nurse', action='grasp', target='forceps'))
    assert [p['body'] for p in sent] == [dict(action='deliver', target=None),
                                        dict(action='grasp', target='forceps')]
    assert c.chain is None


def test_mismatch_rejection_explains_held_instrument_without_delivering():
    c, sent, packet = setup_chain()
    packet['body'].update(state='REJECTED', code='PRECONDITION_FAILED', result={'heldTarget': 'clip'})
    accept(c, packet)
    assert not c.chain['active'] and '手术夹' in c.chain['message']
    assert len(sent) == 1


@pytest.mark.parametrize('confirmation', ['ACTUATOR_ACK', 'HELD_RECORD'])
@pytest.mark.parametrize('case', ['stop', 'timeout', 'disconnect', 'wrong_tool', 'no_ack',
                                  'FAILED', 'UNKNOWN', 'CANCELED', 'REJECTED'])
def test_no_late_delivery(case, confirmation):
    c, sent, packet = setup_chain()
    packet['body']['result']['gripConfirmation'] = confirmation
    if case == 'stop':
        c.submit(dict(device='scrub-nurse', action='stop'))
    elif case == 'timeout':
        c.chain['deadline'] = 0.
    elif case == 'disconnect':
        c.set_connection(False, 'offline')
        c.connected = True
    elif case == 'wrong_tool':
        packet['body']['result']['target'] = 'clip'
    elif case == 'no_ack':
        packet['body']['result'].pop('gripConfirmation')
    else:
        packet['body']['state'] = case
    accept(c, packet)
    packet['body'].update(state='SUCCEEDED', eventSeq=3,
                          result=dict(target='forceps', gripConfirmation='ACTUATOR_ACK'))
    accept(c, packet)
    assert all(p['body']['action'] != 'deliver' for p in sent)
