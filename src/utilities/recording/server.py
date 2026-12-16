#!/usr/bin/env python3
"""Read-only browser replay. python src/utilities/recording/server.py [recordings/session] --port 8081"""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import io
import math
from pathlib import Path
import sys
import threading
import wave
from urllib.parse import parse_qs, urlsplit

SRC_DIR = Path(__file__).resolve().parents[2]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from utilities.recording.viewer import RecordingData, event_label
from utilities.runtime.status import RECORDINGS_DIR

STATIC = SRC_DIR / 'utilities' / 'ui'


class RecordingArchive:
    """Cache JSON indexes, never the multi-gigabyte MJPEG files."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self._cache = {}
        self._lock = threading.Lock()

    def sessions(self):
        paths = [self.root] if list(self.root.glob('[0-9]*/events.jsonl')) else sorted(
            {p.parent.parent for p in self.root.glob('*/[0-9]*/events.jsonl')}, reverse=True)
        return [{'id': p.name, 'label': p.name} for p in paths]

    def _session(self, name):
        if not isinstance(name, str) or name not in {s['id'] for s in self.sessions()}:
            raise ValueError('Choose a recording from the session list.')
        path = self.root if name == self.root.name else (self.root / name).resolve()
        if path != self.root and path.parent != self.root:
            raise ValueError('Recording path is outside the configured directory.')
        return path

    def load(self, name):
        path = self._session(name)
        with self._lock:
            files = sorted(path.glob('[0-9]*/events.jsonl'))
            signature = tuple((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in files)
            old = self._cache.get(name)
            if old and old['signature'] == signature:
                return old
            data = {'path': path, 'signature': signature, 'states': [], 'frames': [], 'rgb': [], 'depth': [],
                    'events': [], 'configs': [], 'yolo': [], 'audio': [], 'performance': [], 'invalid': 0,
                    'counts': Counter(), 'duration_s': 0., 'ended': False, 'dropped': {}}
            for file in files:
                with file.open(encoding='utf-8') as stream:
                    for line in stream:
                        if not line.endswith('\n'):
                            continue
                        try:
                            row = json.loads(line)
                            stamp, kind, payload = row['elapsed_s'], row['type'], row['data']
                            if (type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0
                                    or not isinstance(payload, dict) or not isinstance(kind, str)):
                                raise ValueError('Invalid record')
                            data['duration_s'] = max(data['duration_s'], stamp)
                            data['counts'][kind] += 1
                            if kind == 'state':
                                data['states'].append((stamp, payload))
                                data['dropped'] = payload.get('recording', {}).get('dropped', {})
                            elif kind == 'session_start' and payload.get('snapshot'):
                                data['states'].append((stamp, payload['snapshot']))
                                if payload['snapshot'].get('performance'):
                                    data['performance'].append((stamp, payload['snapshot']['performance']))
                            elif kind == 'performance':
                                data['performance'].append((stamp, payload))
                            elif kind == 'scrub_frame' and payload.get('stream') in ('camera.rgb', 'camera.depth'):
                                data[payload['stream'].split('.')[1]].append((stamp, payload))
                            elif kind == 'camera_frame':
                                data['frames'].append((stamp, payload))
                            elif kind == 'yolo':
                                data['yolo'].append((stamp, payload))
                            elif kind == 'microphone_audio':
                                data['audio'].append((stamp, payload))
                            elif kind in ('segment_start', 'config'):
                                if kind == 'segment_start':
                                    data['origin_monotonic_s'] = payload.get('session_origin_monotonic_s')
                                data['configs'].append((stamp, payload.get('config', {}) if kind == 'segment_start' else payload))
                            elif kind == 'session_stop':
                                data['ended'] = True
                                data['dropped'] = payload.get('dropped', {})
                            if kind in ('task', 'llm', 'mqtt', 'console', 'command', 'command_result', 'state_error', 'camera_recording_error', 'perception_mode', 'surgical_stage', 'config', 'session_stop'):
                                if payload.get('path') != '/api/key/heartbeat':
                                    data['events'].append((stamp, kind, payload))
                        except (ValueError, TypeError, KeyError):
                            data['invalid'] += 1
            for key in ('states', 'frames', 'rgb', 'depth', 'events', 'configs', 'yolo', 'audio', 'performance'):
                data[key].sort(key=lambda item: item[0])
                data[key + '_times'] = [r[0] for r in data[key]]
            if len(self._cache) >= 2:
                self._cache.pop(next(iter(self._cache)))
            self._cache[name] = data
            return data

    @staticmethod
    def _window(data, key, start, end, maximum):
        rows, times = data[key], data[key + '_times']
        # Keep every event at the boundary, including simultaneous speech and MQTT.
        lo = max(0, bisect_right(times, start) - 1)
        if key == 'events':
            lo = min(lo, bisect_left(times, start))
        hi = bisect_right(times, end)
        selected = rows[lo:hi]
        step = max(1, math.ceil(len(selected) / maximum))
        result = selected[::step]
        if selected and result[-1] != selected[-1]:
            result.append(selected[-1])
        return result

    def window(self, name, start, duration):
        if not math.isfinite(start) or start < 0 or not math.isfinite(duration) or not 1 <= duration <= 300:
            raise ValueError('Start must be nonnegative and the window must be 1–300 seconds.')
        data = self.load(name)
        frames = data['frames']
        lo = max(0, bisect_right(data['frames_times'], start) - 1)
        hi = bisect_right(data['frames_times'], start + duration)
        return {'session': name, 'duration_s': data['duration_s'], 'ended': data['ended'],
                'counts': data['counts'], 'invalid': data['invalid'], 'dropped': data['dropped'],
                'has_audio': bool(data['audio']),
                'rgb': self.scrub_window(data, 'rgb', start, start + duration),
                'depth': self.scrub_window(data, 'depth', start, start + duration),
                'performance': self._window(data, 'performance', max(0, start - 60), start + duration, 400),
                'states': self._window(data, 'states', start, start + duration, 1500),
                'yolo': self._window(data, 'yolo', start, start + duration, 1500),
                'configs': self._window(data, 'configs', start, start + duration, 200),
                'events': [{'time': t, 'kind': kind, 'data': payload, 'label': event_label(kind, payload)}
                           for t, kind, payload in self._window(data, 'events', start, start + duration, 2500)],
                'frames': [{'time': frames[i][0], 'index': i} for i in range(lo, hi)]}

    def scrub_image(self, name, channel, index):
        from utilities.scrub_stream.wire import MAX_FRAME, preview
        data = self.load(name)
        if (channel not in ('rgb', 'depth') or type(index) is not int
                or not 0 <= index < len(data[channel])):
            raise ValueError('Unknown Scrub Nurse frame')
        meta = data[channel][index][1]
        ref = meta['media']
        segment, offset, size = ref['segment'], ref['offset'], ref['size']
        if (not all(type(v) is int and v >= 0 for v in (segment, offset, size))
                or not 0 < size <= MAX_FRAME or offset >= 2**63):
            raise ValueError('Invalid media reference')
        path = (data['path'] / f'{segment:05d}' / 'scrub.bin').resolve()
        if not path.is_relative_to(data['path']):
            raise ValueError('Invalid recording path')
        with path.open('rb') as file:
            file.seek(offset)
            payload = file.read(size)
        if len(payload) != size:
            raise ValueError('Incomplete frame')
        return preview(channel, meta, payload)

    @staticmethod
    def scrub_window(data, key, start, end):
        lo = max(0, bisect_right(data[key + '_times'], start) - 1)
        hi = bisect_right(data[key + '_times'], end)
        return [(t, dict(index=i, time=t, pair=meta['pairId'], simulated=meta.get('simulated', False)))
                for i, (t, meta) in enumerate(data[key][lo:hi], lo)]

    def image(self, name, index, raw=False):
        data = self.load(name)
        if type(index) is not int or not 0 <= index < len(data['frames']):
            raise ValueError('Frame index is outside this recording.')
        # Reuse the viewer's validated path and byte-range reader without loading its timeline.
        reader = RecordingData(data['path'])
        reader.session = data['path']
        frame = data['frames'][index][1]
        return reader.image_bytes({'image': frame.get('raw_image')} if raw else frame)

    def audio(self, name, start, duration, *, allow_empty=False):
        """Return a bounded WAV clip; preserve gaps instead of concatenating missing audio."""
        if not math.isfinite(start) or start < 0 or not math.isfinite(duration) or not 0 < duration <= 30:
            raise ValueError('Audio start must be nonnegative; duration must be 0–30 seconds.')
        data = self.load(name)
        origin = data.get('origin_monotonic_s')
        if origin is None:
            raise ValueError('This recording has no audio clock.')
        pcm = bytearray(round(duration * 16000) * 2)
        found = False
        with ExitStack() as stack:
            sources = {}
            for _, chunk in data['audio']:
                begin = chunk['audio_start_monotonic_s'] - origin
                reference = chunk['audio']
                count = reference['sample_count']
                if type(count) is not int or not 0 <= count <= 16000 * 30:
                    raise ValueError('Invalid audio sample count.')
                position = round((begin - start) * 16000)
                low, high = max(0, -position), min(count, len(pcm) // 2 - position)
                if high <= low:
                    continue
                path = (data['path'] / reference['path']).resolve()
                if not path.is_relative_to(data['path']) or path.suffix.lower() != '.wav':
                    raise ValueError('Audio reference is outside the recording session.')
                offset = reference['offset_samples']
                if type(offset) is not int or offset < 0:
                    raise ValueError('Invalid audio offset.')
                if path not in sources:
                    source = stack.enter_context(wave.open(str(path), 'rb'))
                    if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 16000):
                        raise ValueError('Unsupported recorded audio format.')
                    sources[path] = source
                source = sources[path]
                source.setpos(offset + low)
                block = source.readframes(high - low)
                destination = (position + low) * 2
                pcm[destination:destination + len(block)] = block
                found = found or bool(block)
        if not found and not allow_empty:
            raise ValueError('No microphone audio at this time (older recordings contain speech text only).')
        output = io.BytesIO()
        with wave.open(output, 'wb') as target:
            target.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            target.writeframes(pcm)
        return output.getvalue()


def serve_recording(handler, url, archive):
    """Shared read-only routes for the dashboard and standalone replay server."""
    assets = {'/viewer': ('recording.html', 'text/html'),
              '/static/recording.js': ('recording.js', 'text/javascript'),
              '/static/recording.css': ('recording.css', 'text/css'),
              '/static/recording_audio.js': ('recording_audio.js', 'text/javascript'),
              '/static/performance.js': ('performance.js', 'text/javascript'),
              '/static/status.js': ('status.js', 'text/javascript'),
              '/static/performance.css': ('performance.css', 'text/css')}
    if url.path in assets:
        filename, mime = assets[url.path]
        handler._send(200, mime + '; charset=utf-8', (STATIC / filename).read_bytes())
        return True
    if url.path not in ('/api/viewer/sessions', '/api/viewer/window', '/api/viewer/frame', '/api/viewer/audio', '/api/viewer/scrub'):
        return False
    try:
        args = parse_qs(url.query)
        if url.path == '/api/viewer/sessions':
            result = {'sessions': archive.sessions()}
        elif url.path == '/api/viewer/window':
            result = archive.window(args.get('session', [''])[0], float(args.get('start', ['0'])[0]),
                                    float(args.get('duration', ['60'])[0]))
        elif url.path == '/api/viewer/scrub':
            image = archive.scrub_image(args['session'][0], args['channel'][0], int(args['index'][0]))
            handler._send(200, 'image/jpeg', image)
            return True
        elif url.path == '/api/viewer/audio':
            clip = archive.audio(args.get('session', [''])[0], float(args.get('start', ['0'])[0]),
                                 float(args.get('duration', ['30'])[0]),
                                 allow_empty=args.get('silence', ['0'])[0] == '1')
            handler._send(200, 'audio/wav', clip)
            return True
        else:
            image = archive.image(args.get('session', [''])[0], int(args.get('index', ['-1'])[0]),
                                  raw=args.get('raw', ['0'])[0] == '1')
            if not image:
                raise ValueError('Recorded frame is not available yet.')
            handler._send(200, 'image/jpeg', image)
            return True
        handler._json(result)
    except (ValueError, OSError, KeyError, TypeError, wave.Error, EOFError) as error:
        handler._json({'error': str(error)}, 400)
    return True


class ViewerHandler(BaseHTTPRequestHandler):
    def _send(self, code, mime, body):
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, code=200):
        self._send(code, 'application/json', json.dumps(value, ensure_ascii=False).encode('utf-8'))

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == '/':
            url = urlsplit('/viewer')
        if url.path == '/imgs/ABML_logo.png':
            self._send(200, 'image/png', (SRC_DIR.parent / 'imgs' / 'ABML_logo.png').read_bytes())
        elif url.path in ('/static/fonts/lexend-latin.woff2', '/static/fonts/libre-baskerville-latin.woff2'):
            self._send(200, 'font/woff2', (STATIC / 'fonts' / Path(url.path).name).read_bytes())
        elif url.path in ('/static/platform.css', '/static/dashboard.css', '/static/theme.js'):
            filename = Path(url.path).name
            self._send(200, 'text/css' if filename.endswith('.css') else 'text/javascript', (STATIC / filename).read_bytes())
        elif not serve_recording(self, url, self.server.archive):
            self._send(404, 'text/plain', b'Not found')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', nargs='?', type=Path, default=RECORDINGS_DIR)
    parser.add_argument('--port', type=int, default=8081)
    args = parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1', args.port), ViewerHandler) as server:
        server.archive = RecordingArchive(args.path)
        print(f'Recording viewer: http://127.0.0.1:{server.server_port}/viewer', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
