"""Bounded live MQTT data, independent of the command client's QoS queue."""

import json
import math
from time import monotonic
from uuid import UUID, uuid4

from control_msgs.msg import JointTrajectoryControllerState
from geometry_msgs.msg import PoseStamped
from rclpy.clock import Clock, ClockType
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import JointState
from std_msgs.msg import Bool, String
from tf2_ros import Buffer, TransformException, TransformListener

from .protocol import now_ms

JOINTS = ('shoulder_pan_joint', 'shoulder_lift_joint', 'elbow_joint',
          'wrist_1_joint', 'wrist_2_joint', 'wrist_3_joint')
REFERENCE = '/scaled_joint_trajectory_controller/controller_state'
SOURCES = {'robot.state': '/joint_states', 'robot.gripper': '/gripper/state',
           'perception.hand': '/delivery/hand_pose', 'perception.instrument': '/instrument/detections'}


def stamp(t):
    return {'sec': t.sec, 'nanosec': t.nanosec}


def ordered(names, values):
    try:
        result = [float(values[names.index(name)]) for name in JOINTS]
    except (IndexError, ValueError):
        return None
    return result if all(map(math.isfinite, result)) else None


def pose(p, q):
    xyz, xyzw = [p.x, p.y, p.z], [q.x, q.y, q.z, q.w]
    return {'positionM': xyz if all(map(math.isfinite, xyz)) else None,
            'orientationXyzw': xyzw if all(map(math.isfinite, xyzw)) and any(xyzw) else None}


class Telemetry:
    def __init__(self, node, client):
        self.node, self.client = node, client
        self.seq = self.dropped = 0
        self.counts = dict.fromkeys(SOURCES, 0)
        self.session = node.declare_parameter('session_id', '').value or None
        if self.session:
            self.session = str(UUID(self.session))
        self.tf = Buffer()
        self.listener = TransformListener(self.tf, node)
        self.joints = self.reference = self.hand = None
        self.visible = None
        self.grasp = self.gripper = self.delivery = None
        self.release_stamp = -1
        self.pending_release = None
        self.changed = {}
        self.resume = node.create_guard_condition(self.connected)
        client.on_connect = lambda *args: self.resume.trigger()
        self.last_joint = self.next_hand = None
        self.world = node.declare_parameter('telemetry_frame', 'world').value
        self.tcp = node.declare_parameter('telemetry_tcp', 'tcp').value
        hz = float(node.declare_parameter('arm_state_hz', 50.).value)
        if not 0 < hz <= 250:
            raise ValueError('arm_state_hz must be in (0,250]')
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        sub = node.create_subscription
        sub(JointState, '/joint_states', lambda m: setattr(self, 'joints', m), qos_profile_sensor_data)
        sub(JointTrajectoryControllerState, REFERENCE, lambda m: setattr(self, 'reference', m), 1)
        sub(PoseStamped, '/delivery/hand_pose', lambda m: setattr(self, 'hand', m), 1)
        sub(Bool, '/hand_pose/right_visible', self.visibility, 1)
        sub(String, '/arm_task/grasp_started', self.start_grasp, latched)
        sub(String, '/gripper/state', self.gripper_event,
            QoSProfile(depth=10, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        sub(String, '/instrument/detections', self.detection, 10)
        sub(String, '/delivery/state', self.phase, latched)
        clock = Clock(clock_type=ClockType.STEADY_TIME)
        node.create_timer(1 / hz, self.robot_state, clock=clock)
        node.create_timer(.1, self.report_hand, clock=clock)
        node.create_timer(.25, self.retry_release, clock=clock)

    def connected(self):
        self.changed.clear()
        self.last_joint = None
        self.report_gripper()

    def emit(self, stream, body, source_stamp=None, frame=None, request=None, source_topic=None):
        self.counts[stream] += 1
        self.seq = (self.seq + 1) % 2**32
        packet = dict(Device=self.node.device, type='Data', timestamp=now_ms(), sequenceId=self.seq,
                      data=dict(schemaVersion=1, stream=stream, messageId=str(uuid4()),
                                sessionId=self.session, requestId=request, frameId=frame,
                                dropped=self.dropped, source=dict(kind='ros2', topic=source_topic or SOURCES[stream],
                                stamp=source_stamp, clockId='ros_system', sourceSequence=self.counts[stream])),
                      body=body)
        suffix = 'state' if stream.startswith('robot.') else 'perception'
        topic = f'/device/{self.node.device}/v1/telemetry/{suffix}'
        try:
            raw = json.dumps(packet, allow_nan=False, separators=(',', ':')).encode()
            if len(raw) <= 65536 and self.client.is_connected():
                if self.client.publish(topic, raw, qos=1, retain=False).rc == 0:
                    return True
        except (ValueError, TypeError, RuntimeError) as exc:
            self.node.get_logger().warning(str(exc), throttle_duration_sec=5.)
        self.dropped += 1
        return False

    def fresh(self, msg):
        if msg is None:
            return False
        age = self.node.get_clock().now().nanoseconds - Time.from_msg(msg.header.stamp).nanoseconds
        return 0 <= age <= 500_000_000

    def robot_state(self):
        msg = self.joints
        valid = self.fresh(msg)
        status = 'OK' if valid else ('STALE' if msg is not None else 'NO_FEEDBACK')
        key = (status, stamp(msg.header.stamp) if msg else None)
        if key == self.last_joint:
            return
        body = dict(status=status, jointNames=JOINTS, positionRad=None, velocityRadS=None,
                    effortNm=None, reference=None, tcp=None)
        if valid:
            body.update(positionRad=ordered(msg.name, msg.position), velocityRadS=ordered(msg.name, msg.velocity),
                        effortNm=ordered(msg.name, msg.effort))
            if body['positionRad'] is None or body['velocityRadS'] is None:
                body['status'] = 'INCOMPLETE'
            ref = self.reference
            if self.fresh(ref):
                body['reference'] = dict(topic=REFERENCE, stamp=stamp(ref.header.stamp),
                    positionRad=ordered(ref.joint_names, ref.reference.positions),
                    velocityRadS=ordered(ref.joint_names, ref.reference.velocities))
            try:
                tf = self.tf.lookup_transform(self.world, self.tcp, Time())
                if self.fresh(tf):
                    body['tcp'] = dict(frameId=self.world, childFrameId=self.tcp,
                        stamp=stamp(tf.header.stamp), **pose(tf.transform.translation, tf.transform.rotation))
            except TransformException:
                pass
        if self.emit('robot.state', body, key[1], msg.header.frame_id if msg else None, self.node.inflight):
            self.last_joint = key

    def start_grasp(self, msg):
        try:
            self.grasp = str(UUID(msg.data)) if msg.data else ''
        except ValueError:
            return
        self.changed.clear()
        if self.gripper and self.gripper.get('stopRequestId'):
            # A new grasp still needs its own initial snapshot.
            self.gripper = {k: v for k, v in self.gripper.items() if k != 'stopRequestId'}
        self.report_gripper()

    def gripper_event(self, msg):
        try:
            event = json.loads(msg.data)
            if isinstance(event, dict) and 'state' in event and 'command' in event:
                # The STOP result carries the correlated service ACK. Do not
                # duplicate it if the Arduino topic arrives first or late.
                if event['command'] == 'RELEASE' and event['state'] != 'FAILED':
                    stamp = event.get('stamp') or {}
                    sample_ns = stamp.get('sec', 0)*10**9 + stamp.get('nanosec', 0)
                    if self.node.stops or 0 < sample_ns <= self.release_stamp:
                        return
                self.gripper = event
                self.report_gripper()
        except (ValueError, TypeError, AttributeError):
            self.node.get_logger().warning('Invalid gripper event')

    def stop_released(self, request_id, stamp_ns):
        if stamp_ns <= self.release_stamp:
            return
        self.release_stamp = stamp_ns
        sec, nanosec = divmod(stamp_ns, 10**9)
        self.gripper = dict(command='RELEASE', state='ACTUATOR_ACK', ack='RELEASE_DONE',
                            stamp=dict(sec=sec, nanosec=nanosec), stopRequestId=request_id)
        self.pending_release = self.gripper
        self.report_gripper()

    def retry_release(self):
        if self.pending_release is not None and self.client.is_connected():
            self.report_gripper()

    def report_gripper(self):
        if self.pending_release is not None:
            release = self.pending_release
            body = dict(command='RELEASE', state='ACTUATOR_ACK', ack='RELEASE_DONE',
                        positionM=None, forceN=None, graspRequestId=self.grasp or None)
            if not self.emit('robot.gripper', body, release['stamp'], request=release['stopRequestId'],
                             source_topic='/arm_task/event'):
                return
            self.pending_release = None
            self.changed['gripper'] = ('RELEASE', 'ACTUATOR_ACK')
        if self.grasp is None or (self.gripper or {}).get('stopRequestId'):
            return
        event = self.gripper or dict(command=None, state='UNKNOWN')
        key = event['command'], event['state']
        if key != self.changed.get('gripper'):
            body = dict(command=key[0], state=key[1], ack=event.get('ack'),
                        positionM=None, forceN=None, graspRequestId=self.grasp or None)
            if self.emit('robot.gripper', body, event.get('stamp'), request=self.node.inflight or self.grasp or None):
                self.changed['gripper'] = key

    def detection(self, msg):
        if self.grasp is None:
            return
        try:
            sample = json.loads(msg.data)
            if sample['requestId'] != self.grasp:
                return
            key = sample['status'], sample['counts']
            if key == self.changed.get('instrument'):
                return
            body = dict(status=key[0], counts=key[1], objects=sample['objects'])
            if self.emit('perception.instrument', body, sample['stamp'], sample['frameId'], self.grasp or None):
                self.changed['instrument'] = key
        except (ValueError, TypeError, KeyError):
            self.node.get_logger().warning('Invalid detection event')

    def visibility(self, msg):
        self.visible = msg.data
        if not msg.data:
            self.hand = None

    def phase(self, msg):
        if msg.data not in ('WAITING_HAND', 'MOVING_TO_START', 'TRACKING', 'BRAKING', 'PAUSED',
                            'FINAL_APPROACH', 'RELEASING'):
            self.delivery = self.next_hand = self.hand = None
        else:
            if self.delivery is None:
                self.next_hand = monotonic()
            self.delivery = msg.data

    def report_hand(self):
        if self.delivery is None or monotonic() < self.next_hand or self.node.stops:
            return
        self.next_hand += 1.
        if self.next_hand <= monotonic():
            self.next_hand = monotonic() + 1.
        msg = self.hand
        valid = self.visible is not False and self.fresh(msg)
        position = pose(msg.pose.position, msg.pose.orientation) if valid else None
        self.emit('perception.hand', dict(phase=self.delivery, side='right', visible=valid, pose=position),
                  stamp(msg.header.stamp) if msg else None, msg.header.frame_id if msg else None,
                  self.node.inflight)
