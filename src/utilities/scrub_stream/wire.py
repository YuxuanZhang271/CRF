"""Read-only wire format shared by the simulator, ROS observer and Windows."""
import io
import json
import struct
import time
from uuid import uuid4

from .telemetry import CHANNELS, MEDIA

MAX_JSON = 65536
MAX_FRAME = 12 * 1024 * 1024
PATHS = {f'/stream/{name}': name for name in (*CHANNELS, *MEDIA)}
JOINTS = ['shoulder_pan_joint', 'shoulder_lift_joint', 'elbow_joint',
          'wrist_1_joint', 'wrist_2_joint', 'wrist_3_joint']


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def decode(text):
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError('Duplicate keys')
        return result
    if not isinstance(text, str) or len(text.encode()) > MAX_JSON:
        raise ValueError('Invalid text frame')
    packet = json.loads(text, object_pairs_hook=unique)
    if not isinstance(packet, dict):
        raise ValueError('Expected object')
    encode(packet).encode()  # Reject nonfinite numbers and unpaired surrogates.
    return packet


def observation(stream, body, sequence, stamp_ns, topic, frame=None, *, simulated=False, pair=None):
    sec, ns = divmod(stamp_ns, 1_000_000_000)
    source = dict(kind='simulator' if simulated else 'ros2', topic=topic,
                  stamp=dict(sec=sec, nanosec=ns), clockId='ros_system' if not simulated else 'unix',
                  sourceSequence=sequence)
    return dict(Device='scrub-nurse', type='Data', timestamp=time.time_ns() // 1_000_000,
                sequenceId=sequence, body=body, data=dict(schemaVersion=1, stream=stream,
                messageId=str(uuid4()), requestId=None, sessionId=None, frameId=frame,
                pairId=pair, dropped=0, source=source))


def media(channel, image, sequence, stamp_ns, pair, camera, simulated=False, scale=.001, aligned=True):
    import cv2
    import numpy as np
    rgb = channel == 'rgb'
    if channel not in MEDIA:
        raise ValueError('Invalid media channel')
    if rgb and (image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8):
        raise ValueError('Expected 8-bit BGR colour')
    if not rgb and (image.ndim != 2 or image.dtype != np.uint16):
        raise ValueError('Expected unsigned 16-bit depth')
    if not rgb and (type(scale) not in (float, int) or not 0 < scale <= 1):
        raise ValueError('Invalid depth scale')
    height, width = image.shape[:2]
    if not _dimensions(width, height):
        raise ValueError('Invalid frame dimensions')
    ok, compressed = cv2.imencode('.jpg' if rgb else '.png', image,
        [cv2.IMWRITE_JPEG_QUALITY, 85] if rgb else [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise ValueError('Image encoding failed')
    header = encode(dict(schemaVersion=1, device='scrub-nurse', stream='camera.' + channel,
                         sequenceId=sequence, timestampNs=str(stamp_ns), pairId=str(pair),
                         cameraId=camera, encoding='jpeg' if rgb else 'png16', width=width, height=height,
                         simulated=simulated, aligned=aligned, depthScaleM=None if rgb else scale)).encode()
    if len(header) > 4096 or 4 + len(header) + compressed.nbytes > MAX_FRAME:
        raise ValueError('Frame too large')
    return b''.join((struct.pack('!I', len(header)), header, memoryview(compressed)))


def _dimensions(width, height):
    return (type(width) is int and type(height) is int and 0 < width <= 4096
            and 0 < height <= 4096 and width * height <= 4096 * 2160)


def read_frame(channel, message):
    if not isinstance(message, bytes) or not 4 < len(message) <= MAX_FRAME:
        raise ValueError('Invalid media length')
    size, = struct.unpack_from('!I', message)
    if not 0 < size <= 4096 or size + 4 >= len(message):
        raise ValueError('Invalid metadata length')
    header = decode(message[4:4+size].decode())
    payload = message[4+size:]
    return header, payload, _validate(channel, header, payload)


def unpack(channel, message):
    header, payload, depth = read_frame(channel, message)
    return header, payload, payload if depth is None else depth_preview(depth, header['depthScaleM'])


def preview(channel, meta, payload):
    depth = _validate(channel, meta, payload)
    return payload if depth is None else depth_preview(depth, meta['depthScaleM'])


def _validate(channel, meta, payload):
    import numpy as np
    from PIL import Image
    rgb = channel == 'rgb'
    stamp = meta.get('timestampNs')
    if (channel not in MEDIA or meta.get('device') != 'scrub-nurse'
            or meta.get('stream') != 'camera.' + channel or type(meta.get('schemaVersion')) is not int
            or meta['schemaVersion'] != 1
            or meta.get('encoding') != ('jpeg' if rgb else 'png16')
            or not isinstance(stamp, str) or not stamp.isascii() or not stamp.isdecimal() or len(stamp) > 20
            or not all(isinstance(meta.get(k), str) and meta[k] for k in ('cameraId', 'pairId'))
            or type(meta.get('sequenceId')) is not int or not 0 <= meta['sequenceId'] < 2**32
            or type(meta.get('aligned', True)) is not bool
            or type(meta.get('simulated', False)) is not bool
            or not _dimensions(meta.get('width'), meta.get('height'))):
        raise ValueError('Invalid image metadata')
    scale = meta.get('depthScaleM')
    if not rgb and (type(scale) not in (float, int) or not 0 < scale <= 1):
        raise ValueError('Invalid depth scale')
    # Pillow can decode the last scanline even when the PNG trailer is missing.
    if not rgb and not payload.endswith(bytes.fromhex('00000000 49454e44 ae426082')):
        raise ValueError('Incomplete depth PNG')
    try:
        with Image.open(io.BytesIO(payload), formats=['JPEG' if rgb else 'PNG']) as image:
            if image.size != (meta['width'], meta['height']):
                raise ValueError('Image dimensions disagree')
            if rgb:
                image.load()
                return None
            if image.mode not in ('I;16', 'I;16B', 'I') or payload[24:26] != b'\x10\x00':
                raise ValueError('Expected unsigned 16-bit grayscale depth')
            image.verify()  # Check PNG chunk CRCs before recording or displaying it.
        with Image.open(io.BytesIO(payload), formats=['PNG']) as image:
            return np.asarray(image, dtype=np.uint16)
    except (Image.DecompressionBombError, struct.error) as exc:
        raise ValueError('Malformed image') from exc


def depth_preview(depth, scale):
    import cv2
    import numpy as np
    # Fixed 0–2 m palette for display only. The original PNG is archived intact.
    values = np.minimum(depth.astype(np.float32) * (scale * 127.5), 255).astype(np.uint8)
    colors = cv2.applyColorMap(255 - values, cv2.COLORMAP_TURBO)
    colors[depth == 0] = 0
    return cv2.imencode('.jpg', colors)[1].tobytes()
