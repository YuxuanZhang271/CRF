"""Bridge MQTT v1 commands to the robot controller's task interface."""

import json
import os
from queue import Empty, Full, Queue, SimpleQueue
import re
import socket
import sqlite3
from time import monotonic

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
import rclpy
from action_msgs.srv import CancelGoal
from std_msgs.msg import String
from rclpy.clock import Clock, ClockType
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile
from sn_control_interfaces.msg import ArmCommand, ArmCommandEvent

from .journal import Journal
from .telemetry import Telemetry
from .protocol import (
    HEARTBEAT_INTERVAL_SECONDS, MAX_PACKET_BYTES, TASK_STATES, TERMINAL_STATES, ProtocolError,
    decode, expires_at, heartbeat, now_ms, reply, request_key,
)


class MqttBridge(Node):
    def __init__(self):
        super().__init__('sn_mqtt_bridge')
        device = self.declare_parameter('device', 'scrub-nurse').value
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', device):
            raise ValueError('device must be a single MQTT topic segment')
        host = self.declare_parameter('mqtt_host', '10.13.116.85').value
        port = self.declare_parameter('mqtt_port', 1883).value
        version = self.declare_parameter('mqtt_version', '5.0').value
        if version not in ('5.0', '3.1.1'):
            raise ValueError('mqtt_version must be 5.0 or 3.1.1')
        use_tls = self.declare_parameter('mqtt_tls', False).value
        ca_file = self.declare_parameter('mqtt_ca_file', '').value
        journal_path = self.declare_parameter(
            'journal_path', f'~/.ros/sn_mqtt/{device}.sqlite3'
        ).value
        client_id = self.declare_parameter('mqtt_client_id', f'{device}-bridge').value

        self.device = device
        self.v5 = version == '5.0'
        prefix = f'/device/{device}/v1'
        self.command_topic = prefix + '/command'
        self.query_topic = prefix + '/query'
        self.response_topic = prefix + '/response'
        self.heartbeat_topic = prefix + '/heartbeat'
        self.heartbeat_sequence = 0
        self._start_session(journal_path)
        self.incoming = Queue(maxsize=64)
        self.priority = SimpleQueue()
        self.fallback_halt = self.create_publisher(String, '/trajectory_execution_event', 10)
        self.fallback_cancel = [self.create_client(CancelGoal, name + '/_action/cancel_goal')
                                for name in ('/Move', '/Robmove',
                                             '/scaled_joint_trajectory_controller/follow_joint_trajectory')]
        self.arm_commands = self.create_publisher(
            ArmCommand, 'arm_task/command', QoSProfile(history=HistoryPolicy.KEEP_ALL))
        event_qos = QoSProfile(depth=16, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.arm_events = self.create_subscription(
            ArmCommandEvent, 'arm_task/event', self.on_arm_event, event_qos
        )
        self.incoming_guard = self.create_guard_condition(self.drain_incoming)
        self.heartbeat_connected = self.create_guard_condition(self.start_heartbeat)
        steady_clock = Clock(clock_type=ClockType.STEADY_TIME)
        self.heartbeat_timer = self.create_timer(
            HEARTBEAT_INTERVAL_SECONDS, self.publish_heartbeat, clock=steady_clock,
        )
        self.heartbeat_timer.cancel()
        self.check_timer = self.create_timer(
            0.25, self.check_inflight, clock=steady_clock,
        )

        kwargs = {'client_id': client_id, 'protocol': mqtt.MQTTv5 if self.v5 else mqtt.MQTTv311}
        if hasattr(mqtt, 'CallbackAPIVersion'):
            kwargs['callback_api_version'] = mqtt.CallbackAPIVersion.VERSION2
        if not self.v5:
            kwargs['clean_session'] = True
        self.client = mqtt.Client(**kwargs)
        self.data_client = mqtt.Client(**dict(kwargs, client_id=client_id + '-data'))
        self.telemetry = Telemetry(self, self.data_client)
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        self.client.on_disconnect = self.on_disconnect
        self.client.on_connect_fail = self.on_connect_fail
        self.client.on_socket_open = self.on_socket_open
        username = os.getenv('SN_MQTT_USERNAME')
        for link in (self.client, self.data_client):
            link.max_queued_messages_set(128)
            link.reconnect_delay_set(min_delay=1, max_delay=15)
            if username is not None:
                link.username_pw_set(username, os.getenv('SN_MQTT_PASSWORD'))
            if use_tls:
                link.tls_set(ca_certs=ca_file or None)
            connect_options = {'clean_start': True} if self.v5 else {}
            link.connect_async(host, port, keepalive=30, **connect_options)
            link.loop_start()
        self.get_logger().info(f'Connecting MQTT {version} at {host}:{port} for {device}')

    def _start_session(self, journal_path):
        # Only STOPs accepted by this gateway process can block its commands.
        # MQTT reconnects reuse this session.
        self.journal = Journal(journal_path)
        self.inflight = None
        self.stops = {}
        self.stop_cutoff = -1.

    def on_socket_open(self, client, userdata, sock):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code != 0:
            self.get_logger().error(f'MQTT connection rejected: {reason_code}')
            return
        topics = (self.command_topic, self.query_topic)
        if self.v5:
            options = mqtt.SubscribeOptions(qos=1, retainAsPublished=True, retainHandling=2)
            result, _ = client.subscribe([(topic, options) for topic in topics])
        else:
            result, _ = client.subscribe([(topic, 1) for topic in topics])
        if result == mqtt.MQTT_ERR_SUCCESS:
            self.get_logger().info(f'Connected to MQTT, subscribing to {topics[0]} and {topics[1]}')
            try:
                self.heartbeat_connected.trigger()
            except rclpy.exceptions.InvalidHandle:
                pass
        else:
            self.get_logger().error(f'Could not subscribe to MQTT topics: {result}')

    def on_connect_fail(self, client, userdata):
        self.get_logger().warning('MQTT broker unavailable, retrying', throttle_duration_sec=5.0)

    def on_disconnect(self, client, userdata, *args):
        self.get_logger().info('MQTT connection closed')

    def start_heartbeat(self):
        self.heartbeat_timer.reset()
        self.publish_heartbeat()

    def publish_heartbeat(self):
        if self.client.is_connected():
            packet = heartbeat(self.device, self.heartbeat_sequence)
            self.heartbeat_sequence = (self.heartbeat_sequence + 1) % 2**32
            self.client.publish(self.heartbeat_topic, json.dumps(packet), qos=0, retain=False)

    def on_message(self, client, userdata, message):
        if message.retain or len(message.payload) > MAX_PACKET_BYTES:
            self.get_logger().warning('Ignored retained or oversized MQTT message', throttle_duration_sec=5.0)
            return
        try:
            received = monotonic()
            urgent = False
            if message.topic == self.command_topic:
                try:
                    urgent = decode(message.payload, self.device, 'Command')['body']['action'] == 'stop'
                except ProtocolError:
                    pass  # Normal error reporting and bounded queue for malformed messages.
            queue = self.priority if urgent else self.incoming
            queue.put_nowait((received, message))
        except Full:
            self.get_logger().warning('MQTT input queue is full', throttle_duration_sec=5.0)
            return
        try:
            self.incoming_guard.trigger()
        except rclpy.exceptions.InvalidHandle:
            pass  # A final network callback may race with ROS shutdown.

    def drain_incoming(self):
        for _ in range(32):
            try:
                queue = self.incoming if self.priority.empty() else self.priority
                received, message = queue.get_nowait()
            except Empty:
                return
            try:
                self.handle_message(message, received)
            except sqlite3.Error as error:
                self.get_logger().error(f'MQTT journal error: {error}')
            except ProtocolError as error:
                if error.request is None:
                    self.get_logger().warning(str(error), throttle_duration_sec=5.0)
                else:
                    self.send_error(error.request, error.code, str(error))
        if not self.incoming.empty() or not self.priority.empty():
            self.incoming_guard.trigger()

    def handle_message(self, message, received=None):
        if message.topic not in (self.command_topic, self.query_topic):
            return
        kind = 'Command' if message.topic == self.command_topic else 'Query'
        request = decode(message.payload, self.device, kind)
        properties = getattr(message, 'properties', None)
        if getattr(properties, 'ResponseTopic', self.response_topic) != self.response_topic:
            raise ProtocolError('Response Topic does not match the device', request)
        request_id = request['data']['requestId'].encode()
        if getattr(properties, 'CorrelationData', request_id) != request_id:
            raise ProtocolError('Correlation Data does not match requestId', request)
        key = request_key(request)
        if kind == 'Query':
            if now_ms() >= expires_at(request):
                self.send_error(request, 'EXPIRED', '查询已过期')
            else:
                self.replay(request, self.journal.get(key))
            return

        stop = request['body']['action'] == 'stop'
        try:
            if stop:
                existing = self.journal.get(key)
            else:
                existing = None if self.journal.remember(key, request) else self.journal.get(key)
        except sqlite3.Error:
            if not stop:
                self.send_error(request, 'JOURNAL_UNAVAILABLE', '无法记录任务，未下发')
                return
            existing = None
        if existing is not None:
            if existing[0] != request:
                self.send_error(request, 'ID_CONFLICT', '同一 requestId 已用于另一条报文')
            else:
                self.replay(request, existing)
            return

        if stop:
            # Already received STOPs never wait for normal inflight or fail a motion TTL.
            self.stop_cutoff = monotonic() if received is None else received
            self.stops[key] = monotonic()
            self.arm_commands.publish(ArmCommand(request_id=key, action='stop'))
            if not self.arm_commands.get_subscription_count():
                self.halt_without_controller()
            # The ROS stop has already gone out before the first disk write.
            self.journal.remember_stop(key, request)
            self.publish(self.journal.save_event(key, request, None, 'ACCEPTED', 'OK', '已受理停止请求'))
        elif self.stops or (received is not None and received <= self.stop_cutoff):
            self.reject(key, request, 'STOPPING', '停止中或该指令已被 STOP 中断')
        elif now_ms() >= expires_at(request):
            self.reject(key, request, 'EXPIRED', '指令已过期')
        elif self.inflight is not None:
            self.reject(key, request, 'BUSY', '本机已有在途任务')
        elif self.arm_commands.get_subscription_count() == 0:
            self.reject(key, request, 'NOT_READY', '本机控制节点未就绪')
        else:
            self.inflight = key
            # Keep the MQTT action in the journal and all replies. The existing
            # ROS command uses a separate action for opt-in reuse and its target
            # field for the delivery precondition.
            body = request['body']
            params = body.get('params', {})
            self.arm_commands.publish(ArmCommand(
                request_id=key, expires_at_ms=expires_at(request),
                action='grasp_or_reuse' if params.get('reuseHeld') else body['action'],
                target=params.get('expectedTarget') or body['target'] or '',
            ))

    def halt_without_controller(self):
        self.fallback_halt.publish(String(data='stop'))
        for client in self.fallback_cancel:
            try:
                if client.service_is_ready():
                    client.call_async(CancelGoal.Request())
            except Exception as error:
                self.get_logger().error(f'Fallback cancellation failed: {error}')

    def replay(self, request, record):
        if record is None:
            self.send_error(request, 'NOT_FOUND', '设备网关未查到这条请求')
        elif record[1] is None:
            self.send_error(request, 'PENDING', '正在等待控制节点受理')
        else:
            self.publish(record[1])

    def reject(self, key, request, code, message):
        self.publish(self.journal.save_event(key, request, None, 'REJECTED', code, message))

    def send_error(self, request, code, message):
        self.publish(reply(request, 'Error', {'code': code, 'message': message}))

    def on_arm_event(self, event):
        try:
            record = self.journal.get(event.request_id)
        except sqlite3.Error as error:
            self.get_logger().error(f'Cannot correlate task event: {error}')
            return
        if record is None or event.state not in TASK_STATES:
            return
        command, previous = record
        state = previous['body']['state'] if previous is not None else None
        stop = command['body']['action'] == 'stop'
        if stop and event.request_id not in self.stops:
            # TRANSIENT_LOCAL may replay old controller events after a restart.
            # An old acknowledgement must never clear a current STOP.
            return
        releasing = stop and event.state == 'RUNNING' and event.code == 'RELEASING'
        if state in TERMINAL_STATES or (event.state == state and
                not (releasing and previous['body']['code'] != 'RELEASING')):
            return
        if state == 'UNKNOWN' and event.state in ('ACCEPTED', 'RUNNING'):
            return
        if state == 'RUNNING' and event.state == 'ACCEPTED':
            return
        try:
            result = json.loads(event.result_json)
            if not isinstance(result, dict):
                raise ValueError('expected an object')
        except ValueError:
            self.get_logger().error(f'Invalid result for arm task {event.request_id}')
            return
        if releasing:
            self.stops[event.request_id] = monotonic()
        if stop and event.state == 'UNKNOWN':
            self.stops[event.request_id] = None
        if stop and event.state == 'SUCCEEDED':
            stamp = result.get('releaseStampNs')
            if (result.get('stopped') is not True or result.get('gripperReleased') is not True
                    or result.get('releaseAck') != 'RELEASE_DONE' or type(stamp) is not int or stamp <= 0):
                self.get_logger().error('STOP missing standstill or gripper confirmation')
                return
            self.telemetry.stop_released(result.get('releaseRequestId') or event.request_id, stamp)
            self.stops.pop(event.request_id, None)
            for key in list(self.stops):
                if self.stops[key] is None:
                    del self.stops[key]
        response = self.journal.save_event(
            event.request_id, command, previous, event.state, event.code, event.message, result
        )
        if event.request_id == self.inflight and event.state in TERMINAL_STATES:
            self.inflight = None
        self.publish(response)

    def check_inflight(self):
        try:
            self.check_timeouts()
        except sqlite3.Error as error:
            self.get_logger().error(f'Cannot read task journal: {error}', throttle_duration_sec=5.)

    def check_timeouts(self):
        for key, started in list(self.stops.items()):
            if started is None:
                continue
            age = monotonic() - started
            if .25 <= age < .5 and self.journal.get(key)[1]['body']['state'] == 'ACCEPTED':
                self.halt_without_controller()
            if age < 4.:
                continue
            command, previous = self.journal.get(key)
            releasing = previous['body']['code'] == 'RELEASING'
            if releasing and age < 11.:  # Default 10 s release service timeout plus transport margin.
                continue
            self.stops[key] = None
            if previous['body']['state'] != 'UNKNOWN':
                self.publish(self.journal.save_event(
                    key, command, previous, 'UNKNOWN',
                    'RELEASE_UNCONFIRMED' if releasing else 'STOP_UNCONFIRMED',
                    '未确认松爪，请核查夹爪反馈' if releasing else '未确认停稳，请核查控制器和关节反馈',
                    previous['body']['result'] if releasing else {'stopped': None}))

        if self.inflight is None:
            return
        command, previous = self.journal.get(self.inflight)
        controller_lost = self.arm_commands.get_subscription_count() == 0
        no_acceptance = previous is None and now_ms() >= expires_at(command) + 1000
        if controller_lost or no_acceptance:
            if previous is None or previous['body']['state'] != 'UNKNOWN':
                self.publish(self.journal.save_event(
                    self.inflight, command, previous, 'UNKNOWN', 'OUTCOME_UNKNOWN',
                    '暂未收到控制节点的任务状态',
                ))
            self.inflight = None

    def publish(self, response):
        if not self.client.is_connected():
            return  # The latest task event is available via query after reconnecting.
        properties = None
        if self.v5:
            properties = Properties(PacketTypes.PUBLISH)
            properties.CorrelationData = response['data']['requestId'].encode()
        status = self.client.publish(
            self.response_topic, json.dumps(response, ensure_ascii=False),
            qos=1, retain=False, properties=properties,
        )
        if status.rc != mqtt.MQTT_ERR_SUCCESS:
            self.get_logger().warning(f'MQTT response publish returned {status.rc}')

    def close(self):
        self.data_client.disconnect()
        self.data_client.loop_stop()
        self.client.disconnect()
        self.client.loop_stop()
        self.journal.close()


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = MqttBridge()
        rclpy.spin(node)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        if node is not None:
            node.close()
            node.destroy_node()
        rclpy.try_shutdown()
