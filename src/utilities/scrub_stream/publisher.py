"""Bounded, latest-only fan-out for independent WebSocket subscribers."""
from collections import Counter
from http import HTTPStatus
import hmac
import ipaddress
import os
import threading
import time

from .telemetry import CHANNELS, MEDIA, valid_data
from .wire import PATHS, MAX_JSON, MAX_FRAME, encode, observation, media


class Publisher:
    def __init__(self, simulated=False):
        self.simulated = simulated
        self.changed = threading.Condition()
        self.latest = {}
        self.sequence = Counter()
        self.done = threading.Event()

    def _put(self, stream, value):
        with self.changed:
            self.sequence[stream] += 1
            self.latest[stream] = (self.sequence[stream], value, time.monotonic())
            self.changed.notify_all()

    def sample(self, stream, body, stamp_ns, topic, frame=None, pair=None):
        channel = next(c for c, streams in CHANNELS.items() if stream in streams)
        packet = observation(stream, body, self.sequence[stream] % 2**32,
                             stamp_ns, topic, frame, simulated=self.simulated, pair=pair)
        raw = encode(packet)
        if len(raw.encode()) > MAX_JSON or not valid_data(channel, packet):
            raise ValueError('Invalid ' + stream)
        self._put(stream, raw)

    def images(self, color, depth, color_ns, depth_ns, camera='camera1', scale=.001, *, aligned=True):
        pair = str(color_ns)
        for name, image, stamp in [('rgb', color, color_ns), ('depth', depth, depth_ns)]:
            packet = media(name, image, self.sequence[name] % 2**32, stamp, pair, camera, self.simulated, scale, aligned)
            if len(packet) > MAX_FRAME:
                raise ValueError('Frame too large')
            self._put(name, packet)

    def serve(self, bind, port, *, token=None):
        from websockets.sync.server import serve
        token = token or os.getenv('SN_STREAM_TOKEN')
        if not ipaddress.ip_address(bind).is_loopback and not token:
            raise ValueError('Set SN_STREAM_TOKEN before binding a network address')

        def check(connection, request):
            if request.path not in PATHS:
                return connection.respond(HTTPStatus.NOT_FOUND, 'Unknown stream')
            auth = request.headers.get_all('Authorization')
            if token and (len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), ('Bearer ' + token).encode())):
                return connection.respond(HTTPStatus.UNAUTHORIZED, 'Authentication required')

        return serve(self.send, bind, port, origins=[None], process_request=check, compression=None,
                     max_size=1024, max_queue=1, ping_interval=3, ping_timeout=4, close_timeout=.5)

    def send(self, ws):
        from websockets.exceptions import ConnectionClosed
        channel = PATHS[ws.request.path]
        streams = (channel,) if channel in MEDIA else CHANNELS[channel]
        sent = Counter()
        try:
            while not self.done.is_set() and ws.close_code is None:
                with self.changed:
                    self.changed.wait_for(lambda: any(self.sequence[k] > sent[k] for k in streams), .5)
                    batch = [(k, self.latest[k]) for k in streams if self.sequence[k] > sent[k]]
                for key, (seq, message, created) in batch:
                    sent[key] = seq
                    if key == 'camera.calibration' or time.monotonic() - created < 1:
                        ws.send(message)
        except ConnectionClosed:
            pass
