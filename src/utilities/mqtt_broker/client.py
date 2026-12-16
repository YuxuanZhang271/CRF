"""Session-owned broker and MQTT 5 connection for the CRF web backend."""

import json
from threading import Event, Thread
import time

from ..scrub_stream.discovery import TOPIC as ENDPOINT, stream_key
from .broker import broker
from .session import HEARTBEAT, RESPONSE, TTL_MS, RemoteTasks, parse_message


class ScrubNurse(RemoteTasks):
    def __init__(self, host, port, interval, *, state_dir=None):
        super().__init__(interval)
        self.address = host, port
        self.options = {} if state_dir is None else {'state_dir': state_dir}
        self.streams = None
        self.stop = Event()
        self.worker = Thread(target=self._run, name='scrub-nurse', daemon=True)

    def start(self):
        self.worker.start()
        return self

    def close(self):
        self.interrupt()
        # Allow an explicit Dashboard STOP to leave the worker before teardown.
        # Local hardware has already completed its independent stop sequence.
        self.stop_done.wait(timeout=.5)
        self.stop.set()
        self.worker.join(timeout=6)

    def _run(self):
        try:
            import paho.mqtt.client as mqtt
            with broker(*self.address, **self.options) as (child, password):
                while not self.stop.is_set():
                    if child.poll() is not None:
                        raise RuntimeError(f'Mosquitto exited ({child.returncode}). Check bind address and port.')
                    try:
                        self._connect(mqtt, child, password)
                    except (OSError, RuntimeError) as error:
                        self.link('Reconnecting', str(error))
                        self.stop.wait(.5)
            self.link('Closed')
        except Exception as error:
            # MQTT startup failure must not take down local control or preview.
            self.link('Error', str(error))

    def _connect(self, mqtt, child, password):
        # A fresh client per connection prevents Paho replaying in-flight QoS 1
        # commands. Only Query can recover an outstanding operation.
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5,
                             reconnect_on_failure=False)
        client.username_pw_set('flex-endo', password)
        client.connect_timeout = 2
        client.max_queued_messages_set(8)

        def connected(client, userdata, flags, reason, props):
            if reason.is_failure:
                raise RuntimeError(f'Broker rejected connection: {reason}')
            options = mqtt.SubscribeOptions(qos=0, retainHandling=2, retainAsPublished=True)
            replies = mqtt.SubscribeOptions(qos=1, retainHandling=2, retainAsPublished=True)
            rc, _ = client.subscribe([(HEARTBEAT, options), (RESPONSE, replies), (ENDPOINT, options)])
            if rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('Could not subscribe to the gateway.')

        def subscribed(client, userdata, mid, codes, props):
            if len(codes) < 2 or codes[0] != 0 or codes[1] != 1:
                raise RuntimeError('Gateway subscriptions denied.')
            self.link('Waiting')

        def received(client, userdata, message):
            if message.retain or (message.topic == HEARTBEAT and len(message.payload) > 1024):
                return
            if message.topic == ENDPOINT:
                receiver = self.streams
                if receiver is not None:
                    # The first managed start can provision the secret after receiver startup.
                    if not receiver.key:
                        try:
                            receiver.set_discovery_key(stream_key())
                        except (OSError, ValueError):
                            return
                    receiver.discover(message.payload)
                return
            packet = parse_message(message.payload)
            if not packet:
                return
            correlation = getattr(message.properties, 'CorrelationData', None)
            if correlation is not None:
                key = packet['data'].get('requestId')
                if not isinstance(key, str) or key.encode() != correlation:
                    return
            self.receive(message.topic, packet)

        def publish(topic, request):
            props = mqtt.Properties(mqtt.PacketTypes.PUBLISH)
            props.ResponseTopic = RESPONSE
            props.CorrelationData = request['data']['requestId'].encode()
            props.MessageExpiryInterval = TTL_MS // 1000
            result = client.publish(topic, json.dumps(request), qos=1, retain=False, properties=props)
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('MQTT publish failed.')

        client.on_connect = connected
        client.on_subscribe = subscribed
        client.on_message = received
        try:
            client.connect(*self.address, keepalive=15, clean_start=True)
            deadline = time.monotonic() + 5
            while not self.stop.is_set():
                rc = client.loop(timeout=.05)
                if child.poll() is not None or rc != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError('Broker disconnected.')
                if self.connection in ('Starting', 'Reconnecting') and time.monotonic() >= deadline:
                    raise RuntimeError('Gateway subscription timeout.')
                if not self.stop.is_set():
                    self.pump(publish)
        finally:
            client.disconnect()
