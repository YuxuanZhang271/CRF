"""Independent reconnect loops. No MQTT, task or hardware dependencies."""
from collections import deque
from functools import cached_property
import ipaddress
import logging
import os
import threading
import time

from ..runtime.events import record_event
from .discovery import endpoint_token, stream_key, verify
from .telemetry import CHANNELS, MEDIA, Telemetry
from .wire import MAX_FRAME, MAX_JSON, decode, depth_preview, read_frame


def connection_error(exc):
    """Keep credentials, remote response bodies and close reasons out of diagnostics."""
    from websockets.exceptions import InvalidStatus
    if isinstance(exc, InvalidStatus):
        return f'WebSocket handshake rejected (HTTP {exc.response.status_code})'
    if isinstance(exc, TimeoutError):
        return 'Connection timed out'
    if isinstance(exc, OSError):
        code = getattr(exc, 'winerror', None) or exc.errno
        return f'{type(exc).__name__} (OS error {code})' if code else type(exc).__name__
    return type(exc).__name__


class _Frame:
    """Only create a display JPEG for depth frames a consumer actually requests."""

    def __init__(self, meta, raw, depth):
        self.received = time.monotonic()
        self.meta = meta
        self.data = raw if depth is None else depth
        self.size = len(raw) if depth is None else depth.nbytes

    @cached_property
    def jpeg(self):
        if self.meta['stream'] == 'camera.rgb':
            return self.data
        return depth_preview(self.data, self.meta['depthScaleM'])

    def matches(self, other):
        a, b = self.meta, other.meta
        return (all(a.get(k) == b.get(k) for k in ('cameraId', 'pairId', 'simulated', 'aligned'))
                and abs(int(a['timestampNs']) - int(b['timestampNs'])) <= 40_000_000
                and (not a.get('aligned') or (a['width'], a['height']) == (b['width'], b['height'])))


class Receiver:
    def __init__(self, host, port, recorder=None, *, images=True):
        self.host, self.port, self.recorder = host, port, recorder
        self.auto = host == 'auto'
        self.endpoint = None if self.auto else host
        self.errors = {}
        self.key = None
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.threads = []
        self.cache = Telemetry()
        # The browser requests a specific frame after fetching its metadata.
        self.frames = {name: deque(maxlen=8) for name in MEDIA}
        self.image_stats = {name: dict(received=0, gaps=0, rejected=0) for name in MEDIA}
        self.channels = {key: 'Waiting' for key in (*CHANNELS, *MEDIA) if images or key not in MEDIA}
        self.generations = dict.fromkeys(self.channels, 0)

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
            self.set_discovery_key(self.key)
        for name in self.channels:
            thread = threading.Thread(target=self._run, args=(name,), name='stream-' + name, daemon=True)
            self.threads.append(thread)
            thread.start()
        return self

    def set_discovery_key(self, key):
        with self.lock:
            self.key = key
            for name in self.channels:
                self.channels[name] = 'Discovering' if key else 'Token required'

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
        next_warning = 0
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
            failure = None
            try:
                with connect(f'ws://{host}:{self.port}/stream/{channel}', proxy=None,
                             additional_headers=headers, compression=None, max_queue=2,
                             max_size=MAX_FRAME if channel in MEDIA else MAX_JSON,
                             open_timeout=2, close_timeout=.5, ping_interval=3, ping_timeout=4) as ws:
                    with self.lock:
                        self.channels[channel] = 'Connected'
                        self.generations[channel] += 1
                        self.errors.pop(channel, None)
                    record_event(self.recorder, 'scrub_connect', dict(channel=channel, host=host,
                                 port=self.port, generation=self.generations[channel]))
                    while not self.done.is_set() and current == self.endpoint:
                        try:
                            message = ws.recv(timeout=.25)
                        except TimeoutError:
                            continue
                        if not self.done.is_set():
                            self.receive(channel, message)
            except (OSError, WebSocketException, ValueError) as exc:
                failure = connection_error(exc)
            finally:
                with self.lock:
                    was_connected = self.channels[channel] == 'Connected'
                    self.channels[channel] = 'Disconnected'
                    if failure and current == self.endpoint and not self.done.is_set():
                        self.errors[channel] = failure
                    if channel in MEDIA:
                        self.frames[channel].clear()
                    else:
                        self.cache.clear(channel)
                if was_connected or failure:
                    record_event(self.recorder, 'scrub_disconnect' if was_connected else 'scrub_retry',
                                 dict(channel=channel, generation=self.generations[channel],
                                      host=host, port=self.port, error=failure))
            if failure and not self.done.is_set() and time.monotonic() >= next_warning:
                logging.getLogger(__name__).warning('Scrub Nurse %s at %s:%s: %s. Retrying.',
                                                    channel, host, self.port, failure)
                next_warning = time.monotonic() + 60
            self.done.wait(1)

    def receive(self, channel, message):
        info = dict(transport='WebSocket', channel=channel, received_monotonic_s=time.monotonic(),
                    generation=self.generations.get(channel, 0))
        missing = 0
        try:
            if channel in MEDIA:
                meta, raw, depth = read_frame(channel, message)
                frame = _Frame(meta, raw, depth)
                with self.lock:
                    queue = self.frames[channel]
                    stats = self.image_stats[channel]
                    if queue:
                        delta = (meta['sequenceId'] - queue[-1].meta['sequenceId']) % 2**32
                        if not 0 < delta < 2**31:
                            raise ValueError('Repeated or reordered frame')
                        missing = delta - 1
                        stats['gaps'] += missing
                    stats['received'] += 1
                    queue.append(frame)
                    # Also bound decoded planes when receiving high-resolution depth.
                    while len(queue) > 1 and sum(item.size for item in queue) > 24 * 1024 * 1024:
                        queue.popleft()
                stream = meta['stream']
                record_event(self.recorder, 'scrub_frame', {**meta, **info}, media=raw)
            else:
                packet = decode(message)
                with self.lock:
                    previous = self.cache.latest.copy()
                    if not self.cache.accept(channel, packet):
                        raise ValueError('Invalid or repeated sample')
                    stream = packet['data']['stream']
                    missing = self.cache.latest[stream]['gaps'] - previous.get(stream, {}).get('gaps', 0)
                record_event(self.recorder, 'scrub_data', {**packet, **info, 'wire_bytes': len(message.encode())})
            if missing:
                record_event(self.recorder, 'transport_gap', dict(info, stream=stream, missing=missing))
            return True
        except (ValueError, OSError, RecursionError, OverflowError, SyntaxError):
            record_event(self.recorder, 'transport_rejected', info)
            if channel in MEDIA:
                with self.lock:
                    self.image_stats[channel]['rejected'] += 1
            return False

    def _selected(self, now):
        # Socket arrivals are independent. Prefer the newest common exposure,
        # then fall back to one live channel instead of mixing unrelated frames.
        rgb, depth = self.frames['rgb'], self.frames['depth']
        for color in reversed(rgb):
            if now - color.received >= 1:
                break
            for z in reversed(depth):
                if now - z.received >= 1:
                    break
                if color.matches(z):
                    return {'rgb': color, 'depth': z}
        latest = [(q[-1].received, key, q[-1]) for key, q in self.frames.items()
                  if q and now - q[-1].received < 1]
        if latest:
            _, key, frame = max(latest)
            return {key: frame}
        return {}

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            return dict(channels=self.channels.copy(), telemetry=self.cache.snapshot(),
                        endpoint=dict(host=self.endpoint, port=self.port) if self.endpoint else None,
                        errors=self.errors.copy(),
                        imageStats={k: v.copy() for k, v in self.image_stats.items()},
                        frames={name: dict(f.meta, age_s=round(now - f.received, 3))
                                for name, f in self._selected(now).items()})

    def image(self, channel, stamp=None):
        with self.lock:
            now = time.monotonic()
            if stamp is None:
                frame = self._selected(now).get(channel)
            else:
                frame = next((f for f in reversed(self.frames.get(channel, ()))
                              if f.meta['timestampNs'] == stamp and now - f.received < 1), None)
        # A depth conversion must not hold the telemetry and receive lock.
        return frame.jpeg if frame else None
