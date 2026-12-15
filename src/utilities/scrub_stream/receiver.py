"""Independent reconnect loops. No MQTT, task or hardware dependencies."""
from collections import deque
import ipaddress
import os
import threading
import time

from ..runtime.events import record_event
from .discovery import endpoint_token, stream_key, verify
from .telemetry import CHANNELS, MEDIA, Telemetry
from .wire import MAX_FRAME, MAX_JSON, decode, unpack


class Receiver:
    def __init__(self, host, port, recorder=None, *, images=True):
        self.host, self.port, self.recorder = host, port, recorder
        self.auto = host == 'auto'
        self.endpoint = None if self.auto else host
        self.key = None
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.threads = []
        self.cache = Telemetry()
        # The browser requests a specific frame after fetching its metadata.
        self.frames = {name: deque(maxlen=4) for name in MEDIA}
        self.channels = {key: 'Waiting' for key in (*CHANNELS, *MEDIA) if images or key not in MEDIA}

    def start(self):
        if not self.host:
            self.channels.clear()
            return self
        try:
            if self.auto or not ipaddress.ip_address(self.host).is_loopback:
                self.key = stream_key()
            else:
                self.key = os.getenv('SN_STREAM_TOKEN')
        except (OSError, ValueError):
            self.key = None
        if self.auto:
            with self.lock:
                for name in self.channels:
                    self.channels[name] = 'Discovering' if self.key else 'Token required'
        for name in self.channels:
            thread = threading.Thread(target=self._run, args=(name,), name='stream-' + name, daemon=True)
            self.threads.append(thread)
            thread.start()
        return self

    def discover(self, payload):
        if self.auto:
            address = verify(payload, self.port, self.key)
            if address:
                with self.lock:
                    self.endpoint = address

    def close(self):
        self.done.set()
        for thread in self.threads:
            thread.join(3)

    def _run(self, channel):
        from websockets.sync.client import connect
        from websockets.exceptions import WebSocketException
        while not self.done.is_set():
            with self.lock:
                current = self.endpoint
            if not current:
                self.done.wait(.25)
                continue
            address = ipaddress.ip_address(current)
            host = f'[{address}]' if address.version == 6 else str(address)
            token = self.key
            if self.auto:
                token = endpoint_token(token, current, self.port)
            if not address.is_loopback and not token:
                with self.lock:
                    self.channels[channel] = 'Token required'
                return
            headers = {'Authorization': 'Bearer ' + token} if token else {}
            try:
                with connect(f'ws://{host}:{self.port}/stream/{channel}', proxy=None,
                             additional_headers=headers, compression=None, max_queue=2,
                             max_size=MAX_FRAME if channel in MEDIA else MAX_JSON,
                             open_timeout=2, close_timeout=.5, ping_interval=3, ping_timeout=4) as ws:
                    with self.lock:
                        self.channels[channel] = 'Connected'
                    while not self.done.is_set() and current == self.endpoint:
                        try:
                            message = ws.recv(timeout=.25)
                        except TimeoutError:
                            continue
                        if not self.done.is_set():
                            self.receive(channel, message)
            except (OSError, WebSocketException, ValueError):
                pass
            finally:
                with self.lock:
                    was_connected = self.channels[channel] == 'Connected'
                    self.channels[channel] = 'Disconnected'
                    if channel in MEDIA:
                        self.frames[channel].clear()
                    else:
                        self.cache.clear(channel)
                if self.recorder and was_connected:
                    record_event(self.recorder, 'scrub_disconnect', {'channel': channel})
            self.done.wait(1)

    def receive(self, channel, message):
        try:
            if channel in MEDIA:
                meta, raw, jpeg = unpack(channel, message)
                with self.lock:
                    queue = self.frames[channel]
                    old = queue[-1] if queue else None
                    if old and not 0 < (meta['sequenceId'] - old[1]['sequenceId']) % 2**32 < 2**31:
                        return False
                    queue.append((time.monotonic(), meta, jpeg))
                if self.recorder:
                    record_event(self.recorder, 'scrub_frame', meta, media=raw)
            else:
                packet = decode(message)
                with self.lock:
                    if not self.cache.accept(channel, packet):
                        return False
                if self.recorder:
                    record_event(self.recorder, 'scrub_data', packet)
            return True
        except (ValueError, OSError, RecursionError, OverflowError, SyntaxError):
            return False

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            return dict(channels=self.channels.copy(), telemetry=self.cache.snapshot(),
                        frames={name: dict(q[-1][1], age_s=round(now - q[-1][0], 3))
                                for name, q in self.frames.items() if q and now - q[-1][0] < 1})

    def image(self, channel, stamp=None):
        with self.lock:
            for received, meta, jpeg in reversed(self.frames.get(channel, ())):
                if time.monotonic() - received >= 1:
                    break
                if stamp is None or stamp == meta['timestampNs']:
                    return jpeg
        return None
