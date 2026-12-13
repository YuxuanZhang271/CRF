"""Exercise malformed packets and deduplication across a bridge restart."""

import json
from uuid import uuid4

import pytest

from sn_mqtt.journal import Journal
from sn_mqtt.protocol import ProtocolError, decode, expires_at, now_ms, request_key


def command():
    return {
        'Device': 'scrub-nurse', 'type': 'Command', 'timestamp': now_ms(), 'sequenceId': 2,
        'data': {'requestId': str(uuid4()), 'ttlMs': 5000},
        'body': {'action': 'grasp', 'target': 'forceps'},
    }


def decode_command(packet):
    return decode(json.dumps(packet).encode(), 'scrub-nurse', 'Command')


@pytest.mark.parametrize('ttl', [True, 0, -1, 1.2, '5000'])
def test_bad_ttl_keeps_request_for_error_reply(ttl):
    packet = command()
    packet['data']['ttlMs'] = ttl
    with pytest.raises(ProtocolError) as failure:
        decode_command(packet)
    assert failure.value.request['data']['requestId'] == packet['data']['requestId']


def test_empty_params_is_the_same_command():
    packet = command()
    original = decode_command(packet)
    packet['body']['params'] = {}
    assert decode_command(packet) == original
    assert expires_at(original) == original['timestamp'] + 5000


@pytest.mark.parametrize('message', [b'{"Device":"scrub-nurse","Device":"arm-02"}', b'{', b'[]'])
def test_bad_envelope(message):
    with pytest.raises(ProtocolError):
        decode(message, 'scrub-nurse', 'Command')


def test_unknown_and_late_result_after_restart(tmp_path):
    packet = decode_command(command())
    key = request_key(packet)
    location = str(tmp_path / 'tasks.sqlite3')
    journal = Journal(location)
    assert journal.remember(key, packet)
    accepted = journal.save_event(key, packet, None, 'ACCEPTED', 'OK', '已受理')
    journal.close()

    journal = Journal(location)
    assert not journal.remember(key, packet)
    original, unknown = journal.get(key)
    assert original == packet
    assert unknown['body']['state'] == 'UNKNOWN'
    assert unknown['body']['eventSeq'] == accepted['body']['eventSeq'] + 1
    final = journal.save_event(key, original, unknown, 'SUCCEEDED', 'OK', '已完成')
    journal.close()

    journal = Journal(location)
    assert journal.get(key) == (original, final)
    assert final['data']['requestId'] == packet['data']['requestId']
    assert final['body']['eventSeq'] == 3
    journal.close()
