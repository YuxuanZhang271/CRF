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
    rgb = channel == 'rgb'
    ok, compressed = cv2.imencode('.jpg' if rgb else '.png', image,
        [cv2.IMWRITE_JPEG_QUALITY, 85] if rgb else [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise ValueError('Image encoding failed')
    height, width = image.shape[:2]
    header = encode(dict(schemaVersion=1, device='scrub-nurse', stream='camera.' + channel,
                         sequenceId=sequence, timestampNs=str(stamp_ns), pairId=str(pair),
                         cameraId=camera, encoding='jpeg' if rgb else 'png16', width=width, height=height,
                         simulated=simulated, aligned=aligned, depthScaleM=None if rgb else scale)).encode()
    return struct.pack('!I', len(header)) + header + compressed.tobytes()


def unpack(channel, message):
    if not isinstance(message, bytes) or not 4 < len(message) <= MAX_FRAME:
        raise ValueError('Invalid media length')
    size, = struct.unpack_from('!I', message)
    if not 0 < size <= 4096 or size + 4 >= len(message):
        raise ValueError('Invalid metadata length')
    header = decode(message[4:4+size].decode())
    payload = message[4+size:]
    return header, payload, preview(channel, header, payload)


def preview(channel, meta, payload):
    import cv2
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
            or any(type(meta.get(k)) is not int or not 0 < meta[k] <= 4096 for k in ('width', 'height'))
            or meta['width'] * meta['height'] > 4096 * 2160):
        raise ValueError('Invalid image metadata')
    with Image.open(io.BytesIO(payload), formats=['JPEG' if rgb else 'PNG']) as image:
        if image.size != (meta['width'], meta['height']):
            raise ValueError('Image dimensions disagree')
        if rgb:
            image.load()
            return payload
        if image.mode not in ('I;16', 'I;16B', 'I') or payload[24:26] != b'\x10\x00':
            raise ValueError('Expected unsigned 16-bit grayscale depth')
        depth = np.asarray(image)
    scale = meta.get('depthScaleM')
    if type(scale) not in (float, int) or not 0 < scale <= 1:
        raise ValueError('Invalid depth scale')
    # Fixed 0–2 m palette for display only. The original PNG is archived intact.
    values = np.minimum(depth.astype(np.float32) * (scale * 127.5), 255).astype(np.uint8)
    colors = cv2.applyColorMap(255 - values, cv2.COLORMAP_TURBO)
    colors[depth == 0] = 0
    return cv2.imencode('.jpg', colors)[1].tobytes()
