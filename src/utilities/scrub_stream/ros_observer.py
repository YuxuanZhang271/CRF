"""Passive Ubuntu ROS 2 observer. Never sends ROS commands or starts drivers."""
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import math
from queue import Empty, Queue
import threading
import time

from .publisher import Publisher
from .telemetry import HAND_PHASES
from .wire import JOINTS, decode


def stamp_ns(msg):
    stamp = msg.header.stamp
    return stamp.sec * 1_000_000_000 + stamp.nanosec


def pose(position, orientation):
    return dict(positionM=[position.x, position.y, position.z],
                orientationXyzw=[orientation.x, orientation.y, orientation.z, orientation.w])


def ordered(names, values):
    index = {name: i for i, name in enumerate(names)}
    def at(i):
        return float(values[i]) if i < len(values) and math.isfinite(values[i]) else None
    return [at(index.get(name, len(values))) for name in JOINTS]


def calibration_body(msg, aligned):
    # ROS CameraInfo.k can contain NumPy scalars. The wire schema uses Python numbers.
    return dict(intrinsics=[float(v) for v in msg.k], distortion=[float(v) for v in msg.d],
                width=int(msg.width), height=int(msg.height), aligned=aligned, depthScaleM=.001)


def observe(node, pub):
    import message_filters
    from control_msgs.msg import JointTrajectoryControllerState
    from cv_bridge import CvBridge
    from geometry_msgs.msg import PoseStamped
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    from rclpy.time import Time
    from sensor_msgs.msg import CameraInfo, Image, JointState
    from std_msgs.msg import Bool, Float64, String
    from tf2_ros import Buffer, TransformException, TransformListener

    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)
    latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    camera = node.declare_parameter('camera_id', 'camera1').value
    prefix = '/camera/' + camera
    aligned = node.declare_parameter('align_depth', False).value
    tf = Buffer()
    node.tf_listener = TransformListener(tf, node)
    latest = {}
    def now():
        return node.get_clock().now().nanoseconds

    def remember(key, msg):
        latest[key] = (now(), msg)

    def fresh(key):
        received, msg = latest.get(key, (0, None))
        return msg if 0 <= now() - received <= 500_000_000 else None

    def subscribe(kind, topic, callback, profile=qos):
        def safe(msg):
            try:
                callback(msg)
            except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                node.get_logger().warning(str(exc), throttle_duration_sec=5.)
        node.create_subscription(kind, topic, safe, profile)

    reference = '/scaled_joint_trajectory_controller/controller_state'
    scaling = '/speed_scaling_state_broadcaster/speed_scaling'
    subscribe(JointTrajectoryControllerState, reference, lambda msg: remember('ref', msg))
    subscribe(Float64, scaling, lambda msg: remember('scale', msg))
    subscribe(JointState, '/joint_states', lambda msg: remember('joints', msg))

    def arm():
        msg = fresh('joints')
        if msg is None or latest.get('sent') is msg:
            return
        latest['sent'] = msg
        ns = stamp_ns(msg)
        positions = ordered(msg.name, msg.position)
        status = 'OK' if None not in positions else 'INCOMPLETE'
        if not 0 <= now() - ns <= 500_000_000:
            status = 'STALE'
        body = dict(status=status, jointNames=JOINTS, positionRad=positions,
                    velocityRadS=ordered(msg.name, msg.velocity), effortNm=ordered(msg.name, msg.effort))
        ref = fresh('ref')
        if ref and 0 <= now() - stamp_ns(ref) <= 500_000_000:
            body['reference'] = dict(topic=reference,
                stamp=dict(sec=ref.header.stamp.sec, nanosec=ref.header.stamp.nanosec),
                positionRad=ordered(ref.joint_names, ref.reference.positions),
                velocityRadS=ordered(ref.joint_names, ref.reference.velocities))
        try:
            tcp = tf.lookup_transform('world', 'tcp', Time())
            if abs(stamp_ns(tcp) - ns) <= 500_000_000:
                body['tcp'] = dict(pose(tcp.transform.translation, tcp.transform.rotation),
                    frameId='world', childFrameId='tcp',
                    stamp=dict(sec=tcp.header.stamp.sec, nanosec=tcp.header.stamp.nanosec))
        except TransformException:
            pass
        pub.sample('robot.state', body, ns, '/joint_states', msg.header.frame_id)

    def status():
        scale = fresh('scale')
        if scale and 0 <= scale.data <= 100:
            pub.sample('robot.status', dict(motion='UNKNOWN', ready=None, speedScaling=scale.data/100),
                       latest['scale'][0], scaling)

    subscribe(String, '/delivery/state', lambda msg: latest.update(phase=msg.data), latched)
    subscribe(Bool, '/hand_pose/right_visible', lambda msg: remember('visible', msg))
    subscribe(PoseStamped, '/delivery/hand_pose', lambda msg: remember('hand', msg))

    def hand():
        phase = latest.get('phase')
        if phase not in HAND_PHASES:
            return
        msg, visibility = fresh('hand'), fresh('visible')
        visible = bool(visibility and visibility.data and msg and msg.header.frame_id == 'world'
                       and 0 <= now() - stamp_ns(msg) <= 500_000_000)
        value = pose(msg.pose.position, msg.pose.orientation) if visible else None
        pub.sample('perception.hand', dict(phase=phase, side='right', visible=visible, pose=value),
                   stamp_ns(msg) if visible else now(), '/delivery/hand_pose', 'world')

    def grasp(msg):
        value = pose(msg.pose.position, msg.pose.orientation)
        pub.sample('perception.grasp', dict(target=None, pose=value, depthM=msg.pose.position.z),
                   stamp_ns(msg), '/target_grasp_pose', msg.header.frame_id)

    subscribe(PoseStamped, '/target_grasp_pose', grasp)
    # Optional structured observations from sites that expose detector and actuator results.
    for topic, stream in [('/instrument/detections', 'perception.instrument'),
                          ('/gripper/state', 'robot.gripper'), ('/handoff/status', 'perception.handoff'),
                          ('/perception/performance', 'system.performance')]:
        subscribe(String, topic, lambda msg, key=stream, name=topic: pub.sample(key, decode(msg.data), now(), name))

    def periodic(period, callback):
        def tick():
            try:
                callback()
            except (ValueError, OverflowError) as exc:
                node.get_logger().warning(str(exc), throttle_duration_sec=5.)
        node.create_timer(period, tick)

    periodic(.02, arm)
    periodic(.2, status)
    periodic(.05, hand)

    info = prefix + '/color/camera_info'
    def calibration(msg):
        body = calibration_body(msg, aligned)
        identity = (body, msg.header.frame_id)
        if latest.get('info') != identity:
            pub.sample('camera.calibration', body, stamp_ns(msg), info, msg.header.frame_id)
            latest['info'] = identity

    subscribe(CameraInfo, info, calibration)
    color = message_filters.Subscriber(node, Image, prefix + '/color/image_raw', qos_profile=qos)
    depth_path = '/aligned_depth_to_color/image_raw' if aligned else '/depth/image_rect_raw'
    depth = message_filters.Subscriber(node, Image, prefix + depth_path, qos_profile=qos)
    node.pairs = message_filters.ApproximateTimeSynchronizer([color, depth], 4, .04)
    pending = Queue(maxsize=1)
    dropped = 0

    def enqueue(rgb, z):
        nonlocal dropped
        if pending.full():
            try:
                pending.get_nowait()
                dropped += 1
            except Empty:
                pass
        pending.put_nowait((rgb, z))

    node.pairs.registerCallback(enqueue)

    def encode_pairs():
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='depth-encoder') as executor:
            encode_pending(executor)

    def encode_pending(executor):
        bridge = CvBridge()
        start, count = time.monotonic(), 0
        while not pub.done.is_set():
            try:
                rgb, z = pending.get(timeout=.2)
            except Empty:
                continue
            try:
                before = time.monotonic()
                if z.encoding != '16UC1':
                    raise ValueError('Expected 16UC1 millimetre depth')
                if aligned and (rgb.width, rgb.height) != (z.width, z.height):
                    raise ValueError('Aligned depth must match colour resolution')
                ns = stamp_ns(rgb)
                pub.images(bridge.imgmsg_to_cv2(rgb, 'bgr8'), bridge.imgmsg_to_cv2(z, 'passthrough'),
                           ns, stamp_ns(z), camera, aligned=aligned, executor=executor)
                count += 1
                end = time.monotonic()
                if end - start >= 1:
                    pub.sample('camera.status', dict(fps=count/(end-start), dropped=dropped,
                               syncMs=abs(ns-stamp_ns(z))/1e6, encodeMs=(end-before)*1000), ns, prefix)
                    start, count = end, 0
            except Exception as exc:
                node.get_logger().warning(str(exc), throttle_duration_sec=5.)

    worker = threading.Thread(target=encode_pairs, daemon=True)
    worker.start()
    return worker


def main():
    from utilities.config import load_device_profile, stream_address
    from .discovery import announce, endpoint_token, local_ip, stream_key

    profile, path = load_device_profile('scrub-nurse')
    host, port = stream_address(profile, path)
    if host is None:
        print('Scrub Nurse streaming disabled by profile.')
        return
    import rclpy
    pub = Publisher()
    rclpy.init()
    node = rclpy.create_node('scrub_stream_observer')
    try:
        auto = host == 'auto'
        mqtt = profile['mqtt']
        broker = node.declare_parameter('mqtt_host', mqtt['broker_host']).value
        broker_port = node.declare_parameter('mqtt_port', mqtt['broker_port']).value
        tls = node.declare_parameter('mqtt_tls', False).value
        ca = node.declare_parameter('mqtt_ca_file', '').value
        announce_enabled = node.declare_parameter('start_mqtt', True).value
        if auto:
            host = local_ip(broker, broker_port)
        token = None
        if auto or not ipaddress.ip_address(host).is_loopback:
            key = stream_key()
            if not key:
                node.get_logger().error('Streaming needs a paired key. See scrub_stream/README.md.')
                return
            token = endpoint_token(key, host, port) if auto else key
        with pub.serve(host, port, token=token) as server:
            worker = observe(node, pub)
            loop = threading.Thread(target=server.serve_forever, daemon=True)
            loop.start()
            beacon = None
            try:
                if auto and announce_enabled:
                    beacon = threading.Thread(target=announce, daemon=True,
                        args=(pub.done, broker, broker_port, host, port, key, tls, ca))
                    beacon.start()
                node.get_logger().info(f'Observation streams listening on {host}:{port}')
                rclpy.spin(node)
            except KeyboardInterrupt:
                pass
            finally:
                pub.done.set()
                server.shutdown()
                loop.join(2)
                worker.join(2)
                if beacon:
                    beacon.join(2)
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
