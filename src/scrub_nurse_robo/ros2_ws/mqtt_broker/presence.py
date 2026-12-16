"""Track the three peers from heartbeat messages arriving at the broker."""

import json
import ssl
from threading import Lock
from time import monotonic, sleep, time_ns
from uuid import uuid4

import paho.mqtt.client as mqtt


PEERS = ('voice-host', 'scrub-nurse', 'arm-02')
HEARTBEAT_TOPICS = {f'/device/{peer}/v1/heartbeat': peer for peer in PEERS}
PRESENCE_TOPIC = '/broker/v1/presence'
OFFLINE_AFTER_SECONDS = 90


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


class PresenceMonitor:
    def __init__(self, bind, port, tls_cert):
        self.lock = Lock()
        self.last_heartbeat = {}
        self.reported = {peer: 'waiting' for peer in PEERS}
        self.subscribed = False

        options = {'client_id': f'broker-presence-{uuid4().hex[:8]}', 'protocol': mqtt.MQTTv5}
        if hasattr(mqtt, 'CallbackAPIVersion'):
            options['callback_api_version'] = mqtt.CallbackAPIVersion.VERSION2
        self.client = mqtt.Client(**options)
        self.client.on_connect = self.on_connect
        self.client.on_disconnect = self.on_disconnect
        self.client.on_subscribe = self.on_subscribe
        self.client.on_message = self.on_message
        self.client.reconnect_delay_set(1, 5)
        if tls_cert is not None:
            # This local subscriber trusts the broker's configured leaf cert at its bind address.
            end = '-----END CERTIFICATE-----'
            certificate = tls_cert.read_text(encoding='ascii').split(end, 1)[0] + end
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
            context.load_verify_locations(cadata=certificate)
            self.client.tls_set_context(context)
        host = str(bind)
        if bind.is_unspecified:
            host = '127.0.0.1' if bind.version == 4 else '::1'
        self.address = (host, port)

    def start(self):
        # Subscribe as soon as Mosquitto opens the listener so reconnecting peers' first pulses arrive.
        for _ in range(20):
            try:
                self.client.connect(*self.address, keepalive=30, clean_start=True)
            except ConnectionRefusedError:
                sleep(0.05)
            else:
                break
        else:
            self.client.connect_async(*self.address, keepalive=30, clean_start=True)
        self.client.loop_start()

    def on_connect(self, client, userdata, flags, reason, properties=None):
        if reason == 0:
            options = mqtt.SubscribeOptions(qos=0, retainAsPublished=True, retainHandling=2)
            client.subscribe([(topic, options) for topic in HEARTBEAT_TOPICS])

    def on_disconnect(self, client, userdata, *args):
        with self.lock:
            self.subscribed = False
            self.last_heartbeat.clear()

    def on_subscribe(self, client, userdata, mid, codes, properties=None):
        with self.lock:
            self.subscribed = len(codes) == len(HEARTBEAT_TOPICS) and all(code == 0 for code in codes)

    def on_message(self, client, userdata, message):
        peer = HEARTBEAT_TOPICS.get(message.topic)
        if peer is None or message.retain or len(message.payload) > 1024:
            return
        try:
            packet = json.loads(message.payload.decode('utf-8'))
        except (ValueError, RecursionError):
            return
        if valid_heartbeat(packet, peer):
            with self.lock:
                self.last_heartbeat[peer] = (monotonic(), time_ns() // 1_000_000)

    def announce(self):
        with self.lock:
            if not self.subscribed:
                return
            now = monotonic()
            peers = {}
            for peer in PEERS:
                sample = self.last_heartbeat.get(peer)
                state, timestamp = 'waiting', None
                if sample is not None:
                    received, timestamp = sample
                    state = 'offline' if now - received >= OFFLINE_AFTER_SECONDS else 'online'
                peers[peer] = {'state': state, 'lastHeartbeat': timestamp}
                if state != self.reported[peer]:
                    print(f'Heartbeat {peer}: {state}', flush=True)
                    self.reported[peer] = state
        self.client.publish(PRESENCE_TOPIC, json.dumps(peers), qos=0, retain=False)
