"""Discover a stream on an existing broker."""
from contextlib import ExitStack
import logging
import os
from threading import Event, Thread

from .discovery import TOPIC
from ..runtime.events import record_event


class EndpointListener:
    """Subscribe only to signed stream announcements. Never publish commands."""

    def __init__(self, receiver, host, port):
        self.receiver = receiver
        self.address = host, port
        self.done = Event()
        self.worker = Thread(target=self._run, name='scrub-discovery', daemon=True)

    def start(self):
        self.worker.start()
        return self

    def close(self):
        self.done.set()
        self.worker.join(6)

    def _run(self):
        try:
            import paho.mqtt.client as mqtt
            with ExitStack() as stack:
                client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
                if os.getenv('SN_MQTT_USERNAME'):
                    client.username_pw_set(os.environ['SN_MQTT_USERNAME'], os.getenv('SN_MQTT_PASSWORD'))

                def connected(client, userdata, flags, reason, properties):
                    record_event(self.receiver.recorder, 'mqtt', dict(client='discovery', event='link',
                                 state='Rejected' if reason.is_failure else 'Connected'))
                    if reason.is_failure:
                        logging.warning('Stream discovery broker rejected connection: %s', reason)
                        return
                    client.subscribe(TOPIC, options=mqtt.SubscribeOptions(
                        qos=0, retainHandling=2, retainAsPublished=True))

                def received(client, userdata, message):
                    if message.topic == TOPIC and not message.retain:
                        self.receiver.discover(message.payload)
                        record_event(self.receiver.recorder, 'mqtt', dict(client='discovery', direction='rx',
                                     event='discovery', topic=TOPIC, current_host=self.receiver.endpoint))

                client.on_connect = connected
                client.on_disconnect = lambda *_: record_event(self.receiver.recorder, 'mqtt', dict(
                    client='discovery', event='link', state='Disconnected'))
                client.on_message = received
                client.reconnect_delay_set(1, 10)
                client.connect_timeout = 2
                client.connect_async(*self.address, keepalive=15)
                client.loop_start()
                stack.callback(client.loop_stop)
                stack.callback(client.disconnect)
                self.done.wait()
        except Exception as error:
            logging.warning('Scrub Nurse discovery unavailable: %s', error)
