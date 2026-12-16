"""Read-only telemetry on a separate MQTT connection from priority STOP."""
import time

from ..runtime.events import record_event
from ..scrub_stream.telemetry import Telemetry
from ..scrub_stream.wire import MAX_JSON, decode
from ..mqtt_broker.session import PREFIX


TOPICS = {
    PREFIX + 'telemetry/state': ('robot', ('robot.state', 'robot.gripper')),
    PREFIX + 'telemetry/perception': ('perception', ('perception.hand', 'perception.instrument')),
}


class RecordingTelemetry:
    """One recorder-owned worker per session. No control callbacks or shared telemetry cache."""

    def __init__(self, recorder):
        self.recorder = recorder
        self.cache = Telemetry()
        self.generation = 0

    def link(self, state):
        if state == 'Connected':
            self.generation += 1
            self.cache = Telemetry()
        record_event(self.recorder, 'mqtt', dict(client='telemetry', event='link',
                     state=state, generation=self.generation))

    def run(self, source, closing):
        self.link('Waiting')
        while not closing.is_set():
            factory = source.recording_client
            if factory is None:
                closing.wait(.1)
                continue
            try:
                self._connect(factory(), source.address, closing)
            except Exception as error:
                self.link(type(error).__name__)
            closing.wait(1)

    def _connect(self, client, address, closing):
        import paho.mqtt.client as mqtt

        def connected(client, userdata, flags, reason, props):
            if reason.is_failure:
                self.link('Rejected')
                return
            options = mqtt.SubscribeOptions(qos=1, retainHandling=2, retainAsPublished=True)
            rc, _ = client.subscribe([(topic, options) for topic in TOPICS])
            if rc != mqtt.MQTT_ERR_SUCCESS:
                self.link('Subscription failed')

        def subscribed(client, userdata, mid, codes, props):
            ok = len(codes) == len(TOPICS) and all(code == 1 for code in codes)
            self.link('Connected' if ok else 'Subscription denied')

        client.on_connect = connected
        client.on_subscribe = subscribed
        client.on_message = self.receive
        client.connect_timeout = .5
        try:
            client.connect(*address, keepalive=15, clean_start=True)
            while not closing.is_set():
                if client.loop(timeout=.05) != mqtt.MQTT_ERR_SUCCESS:
                    self.link('Disconnected')
                    return
        finally:
            client.disconnect()

    def receive(self, client, userdata, message):
        received = time.monotonic()
        route = TOPICS.get(message.topic)
        if route is None:
            return
        channel, streams = route
        meta = dict(transport='MQTT', channel=channel, topic=message.topic, qos=message.qos,
                    mid=getattr(message, 'mid', None), duplicate=getattr(message, 'dup', False),
                    retain=message.retain,
                    generation=self.generation, received_monotonic_s=received,
                    wire_bytes=len(message.payload))
        try:
            if message.retain or len(message.payload) > MAX_JSON:
                raise ValueError
            packet = decode(message.payload.decode('utf-8'))
            data = packet.get('data')
            if not isinstance(data, dict) or data.get('stream') not in streams:
                raise ValueError
            stream = data['stream']
            previous = self.cache.latest.get(stream)
            # The publisher can restart without dropping our broker connection.
            cache = self.cache
            if previous and previous['data'].get('sessionId') != data.get('sessionId'):
                cache, previous = Telemetry(), None
            if not cache.accept(channel, packet, mqtt=True):
                raise ValueError
            self.cache = cache
            missing = cache.latest[stream]['gaps'] - (previous['gaps'] if previous else 0)
        except (ValueError, RecursionError):
            record_event(self.recorder, 'transport_rejected', meta)
            return
        if missing:
            record_event(self.recorder, 'transport_gap', dict(meta, stream=stream, missing=missing))
        record_event(self.recorder, 'mqtt_data', {**packet, **meta})
