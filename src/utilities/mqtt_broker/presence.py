"""Heartbeat validation from ros2_ws/mqtt_broker/presence.py."""


def valid_heartbeat(packet, peer):
    if not isinstance(packet, dict):
        return False
    timestamp = packet.get('timestamp')
    sequence = packet.get('sequenceId')
    return (
        packet.get('Device') == peer and packet.get('type') == 'Heartbeat'
        and type(timestamp) is int and 0 < timestamp < 2**63
        and type(sequence) is int and 0 <= sequence < 2**32
        and packet.get('data') == {} and packet.get('body') == {}
    )
