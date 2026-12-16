"""Scrub Nurse v1 Data streams. Call under the owning session's lock."""

from collections import OrderedDict
import time
from uuid import UUID


CHANNELS = {
    'robot': ('robot.state', 'robot.gripper', 'robot.status'),
    'perception': ('perception.instrument', 'perception.hand', 'perception.grasp', 'perception.handoff'),
    'system': ('camera.status', 'camera.calibration', 'system.performance'),
}
HAND_PHASES = ('WAITING_HAND', 'MOVING_TO_START', 'TRACKING', 'BRAKING', 'PAUSED',
               'FINAL_APPROACH', 'RELEASING')
MEDIA = ('rgb', 'depth')
# Event streams only change on transitions. Display their age without expiring them.
STALE_AFTER = {'robot.state': .5, 'perception.hand': 1., 'robot.status': 2.,
               'perception.handoff': 1., 'system.performance': 4., 'camera.status': 4.}


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value.lower()
    except ValueError:
        return False


def _uint(value):
    return type(value) is int and 0 <= value < 2**32


def _number(value):
    return type(value) in (int, float) and -1e308 < value < 1e308


def _vector(values, size, nullable=False):
    return (isinstance(values, list) and len(values) == size
            and all(_number(v) or (nullable and v is None) for v in values))


def _pose(pose):
    return (isinstance(pose, dict) and _vector(pose.get('positionM'), 3)
            and (pose.get('orientationXyzw') is None or _vector(pose['orientationXyzw'], 4)))


def _stamp(stamp):
    return (isinstance(stamp, dict) and type(stamp.get('sec')) is int
            and _uint(stamp.get('nanosec')) and stamp['nanosec'] < 1_000_000_000)


def _valid_body(stream, body, *, mqtt):
    if stream == 'robot.state':
        names = body.get('jointNames')
        reference, tcp = body.get('reference'), body.get('tcp')
        missing = body.get('status') != 'OK'
        # The gateway uses null for a whole unavailable joint vector. The
        # WebSocket observer instead publishes six individual nullable values.
        def joints(values, *, optional=True, nullable=True):
            return (mqtt and optional and values is None) or _vector(values, 6, nullable)
        return (body.get('status') in ('OK', 'STALE', 'NO_FEEDBACK', 'INCOMPLETE')
                and isinstance(names, list) and len(names) == 6
                and all(isinstance(name, str) and name for name in names) and len(set(names)) == 6
                and joints(body.get('positionRad'), optional=missing, nullable=missing)
                and joints(body.get('velocityRadS'), optional=missing)
                and joints(body.get('effortNm'))
                and (reference is None or (isinstance(reference, dict)
                     and joints(reference.get('positionRad'))
                     and joints(reference.get('velocityRadS'))
                     and _stamp(reference.get('stamp'))))
                and (tcp is None or (_pose(tcp) and isinstance(tcp.get('frameId'), str)
                     and _stamp(tcp.get('stamp')))))
    if stream == 'robot.gripper':
        unknown = mqtt and body.get('command') is None and body.get('state') == 'UNKNOWN'
        return ((unknown or body.get('command') in ('RESET', 'GRASP', 'RELEASE', 'MAGNET', 'GRIPPER_SERVO'))
                and body.get('state') in ('UNKNOWN', 'EXECUTING', 'ACTUATOR_ACK', 'FAILED')
                and all(body.get(k) is None or _number(body[k]) for k in ('positionM', 'forceN'))
                and (body.get('graspRequestId') is None or _uuid(body['graspRequestId'])))
    if stream == 'perception.instrument':
        counts, objects = body.get('counts'), body.get('objects')
        if body.get('status') in ('NO_FRAME', 'ERROR'):
            return counts is None and objects in (None, [])
        return (body.get('status') == 'OK' and isinstance(counts, dict)
                and all(name and _uint(n) for name, n in counts.items())
                and isinstance(objects, list) and all(_detection(obj) for obj in objects))
    if stream == 'robot.status':
        return (isinstance(body.get('motion'), str) and (body.get('ready') is None or type(body['ready']) is bool)
                and (body.get('speedScaling') is None or _number(body['speedScaling'])))
    if stream == 'perception.grasp':
        return ((body.get('target') is None or isinstance(body['target'], str)) and _pose(body.get('pose'))
                and (body.get('depthM') is None or _number(body['depthM'])))
    if stream == 'perception.handoff':
        return type(body.get('inRegion')) is bool and type(body.get('tracking')) is bool
    if stream == 'camera.status':
        return _number(body.get('fps')) and _number(body.get('syncMs')) and _uint(body.get('dropped'))
    if stream == 'camera.calibration':
        return _vector(body.get('intrinsics'), 9) and _number(body.get('depthScaleM'))
    if stream == 'system.performance':
        return any(_number(body.get(k)) for k in ('inferenceMs', 'encodeMs'))
    return (body.get('phase') in HAND_PHASES
            and body.get('side') == 'right' and type(body.get('visible')) is bool
            and (_pose(body.get('pose')) if body['visible'] else body.get('pose') is None))


def _detection(obj):
    if not isinstance(obj, dict) or not isinstance(obj.get('target'), str):
        return False
    box, points = obj.get('obbPx'), obj.get('keypoints')
    return (_number(obj.get('confidence')) and 0 <= obj['confidence'] <= 1
            and isinstance(box, list) and len(box) == 4 and all(_vector(v, 2) for v in box)
            and (points is None or (isinstance(points, list)
                 and all(v is None or _vector(v, 3) for v in points))))


def valid_data(channel, packet, *, mqtt=False):
    if not isinstance(packet, dict):
        return False
    data, body = packet.get('data'), packet.get('body')
    if not isinstance(data, dict) or not isinstance(body, dict):
        return False
    source = data.get('source')
    # No sensor timestamp exists for the gateway's explicit missing-data events.
    stream = data.get('stream')
    missing = mqtt and (
        (stream == 'robot.state' and body.get('status') == 'NO_FEEDBACK')
        or (stream == 'robot.gripper' and body.get('state') == 'UNKNOWN')
        or (stream == 'perception.hand' and body.get('visible') is False)
        or (stream == 'perception.instrument' and body.get('status') in ('NO_FRAME', 'ERROR')))
    return (packet.get('Device') == 'scrub-nurse' and packet.get('type') == 'Data'
            and _uint(packet.get('sequenceId')) and type(packet.get('timestamp')) is int
            and 0 < packet['timestamp'] < 2**63 and _uint(data.get('schemaVersion'))
            and data['schemaVersion'] == 1 and data.get('stream') in CHANNELS.get(channel, ())
            and _uuid(data.get('messageId')) and _uint(data.get('dropped'))
            and all(data.get(k) is None or _uuid(data[k]) for k in ('requestId', 'sessionId'))
            and (data.get('frameId') is None or isinstance(data['frameId'], str))
            and (stream != 'perception.hand' or data.get('frameId') == 'world'
                 or (missing and data.get('frameId') is None))
            and isinstance(source, dict) and source.get('kind') in ('ros2', 'simulator')
            and isinstance(source.get('topic'), str) and isinstance(source.get('clockId'), str)
            and (_stamp(source.get('stamp')) or (missing and source.get('stamp') is None))
            and _uint(source.get('sourceSequence'))
            and _valid_body(stream, body, mqtt=mqtt))


class Telemetry:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.latest = {}
        self.seen = OrderedDict()

    def clear(self, channel):
        for stream in CHANNELS[channel]:
            self.latest.pop(stream, None)
        self.seen = OrderedDict((k, v) for k, v in self.seen.items() if v != channel)

    def accept(self, channel, packet, *, mqtt=False):
        if not valid_data(channel, packet, mqtt=mqtt):
            return False
        data = packet['data']
        key = data['messageId'].lower()
        if key in self.seen:
            return False
        stream = data['stream']
        previous = self.latest.get(stream)
        gaps = 0
        if previous:
            delta = (data['source']['sourceSequence'] - previous['data']['source']['sourceSequence']) % 2**32
            if not 0 < delta < 2**31:
                return False
            gaps = previous['gaps'] + delta - 1
        self.seen[key] = channel
        if len(self.seen) > 1024:
            self.seen.popitem(last=False)
        self.latest[stream] = dict(time=time.time_ns() // 1_000_000, received=self.clock(),
                                   timestamp=packet['timestamp'], sequenceId=packet['sequenceId'],
                                   data=data, body=packet['body'], gaps=gaps)
        return True

    def snapshot(self):
        now = self.clock()
        result = {}
        for stream, sample in self.latest.items():
            item = sample.copy()
            age = now - item.pop('received')
            stale = ((stream in STALE_AFTER and age > STALE_AFTER[stream])
                     or sample['body'].get('status') == 'STALE')
            item.update(age_s=round(age, 3), stale=stale)
            if stale and stream == 'perception.hand':
                item['body'] = dict(item['body'], visible=False, pose=None)
            result[stream] = item
        return result
