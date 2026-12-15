"""Authenticated endpoint announcements. Observation payloads stay on WebSockets."""
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import socket
import time

TOPIC = '/device/scrub-nurse/v1/stream/endpoint'


def stream_key(directory=None):
    """Use a dedicated key first, then derive one from the existing gateway pairing."""
    root = directory or Path(__file__).resolve().parents[3] / 'config'
    def read(name):
        try:
            return (root / name).read_text(encoding='utf-8').strip()
        except FileNotFoundError:
            return ''
    token = os.getenv('SN_STREAM_TOKEN') or read('scrub-nurse.stream.secret')
    if token:
        return token
    password = os.getenv('SN_MQTT_PASSWORD') or read('scrub-nurse.mqtt.secret')
    if password:
        return hmac.digest(password.encode(), b'CRF scrub stream v1', 'sha256').hex()
    return None


def local_ip(broker, port):
    """Ask the routing table which interface leads to the configured broker."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect((broker, port))
        return route.getsockname()[0]


def announcement(host, port, key):
    message = f'v1 {host} {port} {int(time.time())}'.encode('ascii')
    signature = hmac.new(key.encode(), message, hashlib.sha256).hexdigest()
    return message + b' ' + signature.encode('ascii')


def verify(payload, port, key):
    if not key or len(payload) > 192:
        return None
    try:
        message, signature = payload.rsplit(b' ', 1)
        expected = hmac.new(key.encode(), message, hashlib.sha256).hexdigest().encode('ascii')
        if not hmac.compare_digest(signature, expected):
            return None
        version, host, advertised, stamp = message.decode('ascii').split()
        address = ipaddress.ip_address(host)
        if (version != 'v1' or int(advertised) != port or abs(time.time() - int(stamp)) > 60
                or address.is_unspecified or address.is_multicast):
            return None
        return str(address)
    except ValueError:
        return None


def announce(stop, broker, mqtt_port, bind, port, key, tls=False, ca_file=None):
    """One small discovery event on connection and every five seconds thereafter."""
    import paho.mqtt.client as mqtt
    options = {'protocol': mqtt.MQTTv311}
    if hasattr(mqtt, 'CallbackAPIVersion'):
        options['callback_api_version'] = mqtt.CallbackAPIVersion.VERSION2
    client = mqtt.Client(**options)
    if os.getenv('SN_MQTT_USERNAME'):
        client.username_pw_set(os.environ['SN_MQTT_USERNAME'], os.getenv('SN_MQTT_PASSWORD'))
    if tls:
        client.tls_set(ca_certs=ca_file or None)
    client.reconnect_delay_set(1, 10)
    client.connect_async(broker, mqtt_port, keepalive=15)
    client.loop_start()
    try:
        while not stop.is_set():
            if client.is_connected():
                client.publish(TOPIC, announcement(bind, port, key), qos=0, retain=False)
                stop.wait(5)
            else:
                stop.wait(.25)
    finally:
        client.disconnect()
        client.loop_stop()


def endpoint_token(key, host, port):
    return hmac.digest(key.encode(), f'websocket {host} {port}'.encode(), 'sha256').hex()
