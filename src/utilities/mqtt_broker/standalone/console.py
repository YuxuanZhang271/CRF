"""Serve the local broker console and exchange protocol messages over MQTT."""

import argparse
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
from pathlib import Path
import socket
import sys
from threading import Lock
from time import monotonic, time_ns
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

if __package__:
    from ..protocol import confirmed_stop, unique_object
    from .presence import HEARTBEAT_TOPICS, PEERS, PRESENCE_TOPIC
else:
    from presence import HEARTBEAT_TOPICS, PEERS, PRESENCE_TOPIC
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from protocol import confirmed_stop, unique_object

HERE = Path(__file__).resolve().parent
DEFAULT_MQTT_ADDRESS = ('127.0.0.1', 1883)
CONSOLE_SOURCE = 'broker-console'
ACTIONS = {
    'scrub-nurse': {'move_to_startup_pose': '回原位', 'grasp': '抓取器械', 'deliver': '递送',
                    'give': '递送＋器械（先抓取）', 'stop': '停止运动'},
    'arm-02': {'look_down': '朝下查看'},
}
TOOLS = {
    'clip': '手术夹', 'curved_grasper': '弯抓钳', 'forceps': '镊子', 'gauze': '纱布',
    'laparoscopic_scissors': '腹腔镜剪刀', 'mayo_scissors': '梅奥剪',
    'needle_holder': '持针器', 'straight_grasper': '直抓钳',
}
TOPICS = {
    f'/device/{device}/v1/{channel}': (device, channel)
    for device in ACTIONS for channel in ('command', 'query', 'response')
}
STREAMS = {'state': ('robot.state', 'robot.gripper'),
           'perception': ('perception.hand', 'perception.instrument')}
TOPICS.update({topic: (peer, 'heartbeat') for topic, peer in HEARTBEAT_TOPICS.items()})
for group in STREAMS:
    TOPICS[f'/device/scrub-nurse/v1/telemetry/{group}'] = ('scrub-nurse', 'telemetry')
SUBSCRIPTIONS = [
    (topic, 0 if channel == 'heartbeat' else 1)
    for topic, (_, channel) in TOPICS.items() if channel != 'telemetry'
] + [(PRESENCE_TOPIC, 0)]
CONTROL_COUNT = len(SUBSCRIPTIONS)
SUBSCRIPTIONS.extend((topic, 1) for topic, (_, channel) in TOPICS.items() if channel == 'telemetry')
PRESENCE_MAX_AGE_SECONDS = 5
ASSETS = {
    '/': ('index.html', 'text/html'),
    '/styles.css': ('styles.css', 'text/css'),
    '/console.js': ('console.js', 'text/javascript'),
}


def now_ms():
    return time_ns() // 1_000_000


def text(value):
    return value if isinstance(value, str) else ''


def local_broker_address(state_dir):
    try:
        config = (state_dir / 'mosquitto.conf').read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return DEFAULT_MQTT_ADDRESS

    for line in config.splitlines():
        fields = line.partition('#')[0].split()
        if len(fields) != 3 or fields[0] != 'listener':
            continue
        try:
            port = int(fields[1])
            address = ip_address(fields[2])
        except ValueError:
            continue
        if 1 <= port <= 65535:
            host = str(address)
            if address.is_unspecified:
                host = '127.0.0.1' if address.version == 4 else '::1'
            return host, port

    return DEFAULT_MQTT_ADDRESS


class Console:
    def __init__(self, args):
        host = f'[{args.mqtt_host}]' if ':' in args.mqtt_host else args.mqtt_host
        self.endpoint = f'{host}:{args.mqtt_port}'
        self.lock = Lock()
        self.stop_request = None
        self.chain = None
        self.samples = {}
        self.last_joint = None
        self.connected = False
        self.connection_message = '正在连接 Broker'
        self.entries = deque(maxlen=300)
        self.manual_ids = OrderedDict()
        self.sequence = {device: 0 for device in ACTIONS}
        self.presence = None
        self.presence_received = None
        self.next_entry = 1

        options = {'client_id': f'{CONSOLE_SOURCE}-{uuid4().hex[:8]}', 'protocol': mqtt.MQTTv5}
        if hasattr(mqtt, 'CallbackAPIVersion'):
            options['callback_api_version'] = mqtt.CallbackAPIVersion.VERSION2
        self.client = mqtt.Client(**options)
        self.client.reconnect_delay_set(1, 10)
        self.client.max_queued_messages_set(16)
        self.client.on_connect = self.on_connect
        self.client.on_connect_fail = self.on_connect_fail
        self.client.on_disconnect = self.on_disconnect
        self.client.on_subscribe = self.on_subscribe
        self.client.on_message = self.on_message
        self.client.on_socket_open = self.on_socket_open
        if args.mqtt_tls:
            self.client.tls_set(ca_certs=args.ca_file)
        self.client.connect_async(args.mqtt_host, args.mqtt_port, keepalive=30, clean_start=True)

    def set_connection(self, connected, message):
        with self.lock:
            self.connected, self.connection_message = connected, message
            if not connected:
                self.presence_received = None
                self.samples.clear()
                self.last_joint = None
                self.abort_chain('连接中断，已取消自动衔接')

    def on_connect(self, client, userdata, flags, reason, properties=None):
        if reason != 0:
            self.set_connection(False, f'Broker 拒绝连接 · {reason}')
            return
        result, _ = client.subscribe(SUBSCRIPTIONS)
        self.set_connection(False, '正在订阅报文' if result == mqtt.MQTT_ERR_SUCCESS else '订阅请求失败')

    def on_connect_fail(self, client, userdata):
        self.set_connection(False, '等待 Broker 上线')

    def on_disconnect(self, client, userdata, *args):
        self.set_connection(False, 'Broker 已断开，正在重连')

    def on_subscribe(self, client, userdata, mid, codes, properties=None):
        # Older brokers can deny telemetry without disabling the command console.
        granted = [code == qos for code, (_, qos) in zip(codes, SUBSCRIPTIONS)]
        ready = len(codes) == len(SUBSCRIPTIONS) and all(granted[:CONTROL_COUNT])
        if not ready:
            self.set_connection(False, 'Broker 未授予所需的 Topic 订阅')
        else:
            self.set_connection(True, 'Broker 已连接' if all(granted) else '已连接 · 遥测订阅受限')

    def on_socket_open(self, client, userdata, sock):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def on_message(self, client, userdata, message):
        if message.topic == PRESENCE_TOPIC:
            self.update_presence(message)
            return
        route = TOPICS.get(message.topic)
        if route is None:
            return
        device, channel = route
        captured = now_ms()
        limit = 65536 if channel == 'telemetry' else 16384
        try:
            if len(message.payload) > limit:
                raise ValueError('Packet too large')
            raw = message.payload.decode('utf-8')
            packet = json.loads(raw, object_pairs_hook=unique_object)
            json.dumps(packet, allow_nan=False)
        except (ValueError, RecursionError):
            raw = message.payload[:limit].decode('utf-8', errors='replace')
            if len(message.payload) > limit:
                raw += '\n… 报文预览已截断'
            packet = None
        packet = packet if isinstance(packet, dict) else {}
        body = packet.get('body')
        body = body if isinstance(body, dict) else {}
        result = body.get('result')
        target = text(body.get('target')) or (text(result.get('target')) if isinstance(result, dict) else '')
        data = packet.get('data')
        request_id = text(data.get('requestId')) if isinstance(data, dict) else ''

        with self.lock:
            source = device if channel in ('response', 'heartbeat', 'telemetry') else 'voice-host'
            if channel == 'telemetry':
                if (message.retain or message.qos != 1 or not isinstance(packet.get('body'), dict)
                        or type(packet.get('sequenceId')) is not int or not 0 <= packet['sequenceId'] < 2**32
                        or type(packet.get('timestamp')) is not int or packet['timestamp'] <= 0
                        or packet.get('Device') != device or packet.get('type') != 'Data'
                        or not isinstance(data, dict) or type(data.get('schemaVersion')) is not int
                        or data['schemaVersion'] != 1
                        or data.get('stream') not in STREAMS[message.topic.rsplit('/', 1)[1]]):
                    return
                stream = data['stream']
                self.samples[stream] = dict(time=captured, body=body)
                # Keep the command history usable at high joint rates.
                if stream == 'robot.state':
                    if self.last_joint is not None and monotonic() - self.last_joint < 1.:
                        return
                    self.last_joint = monotonic()
            if device == 'scrub-nurse' and channel == 'command':
                if body.get('action') == 'stop':
                    self.abort_chain('STOP 已中断组合任务')
                elif self.chain and request_id not in (self.chain['grasp'], self.chain['current']):
                    self.abort_chain('已收到其他指令')
            if device == 'scrub-nurse' and channel == 'query' and self.chain and request_id == self.chain['current']:
                self.abort_chain('查询恢复不自动递送')
            if device == 'scrub-nurse' and channel == 'response' and not message.retain:
                self.advance_chain(packet, body, request_id)
            if channel == 'command' and (device, request_id) in self.manual_ids:
                source = CONSOLE_SOURCE
            stopped = confirmed_stop(body)
            sequence = packet.get('sequenceId')
            event = body.get('eventSeq')
            if (self.stop_request and device == 'scrub-nurse' and channel == 'response'
                    and not message.retain and packet.get('Device') == device
                    and packet.get('type') == 'Response' and body.get('action') == 'stop'
                    and type(sequence) is int and (request_id, sequence) == self.stop_request[:2]
                    and type(event) is int and event > self.stop_request[2]):
                self.stop_request = (request_id, sequence, event)
                if stopped:
                    self.stop_request = None
            self.entries.append({
                'sequenceId': sequence, 'retained': message.retain, 'packetDevice': packet.get('Device'),
                'stopConfirmed': stopped,
                'id': self.next_entry, 'time': captured, 'topic': message.topic,
                'device': device, 'channel': channel, 'source': source, 'qos': message.qos,
                'type': text(packet.get('type')),
                'action': stream if channel == 'telemetry' else text(body.get('action')), 'target': target,
                'state': '' if channel == 'telemetry' else text(body.get('state')), 'code': text(body.get('code')),
                'eventSeq': body.get('eventSeq') if type(body.get('eventSeq')) is int else None,
                'requestId': request_id, 'raw': raw,
            })
            self.next_entry += 1

    def update_presence(self, message):
        if message.retain or len(message.payload) > 1024:
            return
        try:
            peers = json.loads(message.payload.decode('utf-8'))
        except (ValueError, RecursionError):
            return
        if not isinstance(peers, dict) or peers.keys() != set(PEERS):
            return
        for status in peers.values():
            if not isinstance(status, dict):
                return
            state, timestamp = status.get('state'), status.get('lastHeartbeat')
            if state == 'waiting' and timestamp is None:
                continue
            if (state not in ('online', 'offline') or type(timestamp) is not int
                    or not 0 < timestamp <= 8_640_000_000_000_000):
                return
        with self.lock:
            self.presence = peers
            self.presence_received = monotonic()

    def abort_chain(self, reason):
        if self.chain and self.chain['active']:
            self.chain.update(active=False, message=reason + '，请核实持械状态')

    def expire_chain(self):
        if self.chain and self.chain['active'] and monotonic() >= self.chain['deadline']:
            self.abort_chain('等待任务回包超时')

    def advance_chain(self, packet, body, request_id):
        self.expire_chain()
        chain = self.chain
        if not chain or not chain['active'] or request_id != chain['current']:
            return
        if (packet.get('Device') != 'scrub-nurse' or type(packet.get('timestamp')) is not int
                or packet['timestamp'] <= 0 or type(packet.get('sequenceId')) is not int
                or packet['sequenceId'] != chain['sequence']):
            return
        if packet.get('type') == 'Error':
            self.abort_chain('网关返回错误')
            return
        seq = body.get('eventSeq')
        if (packet.get('type') != 'Response' or body.get('action') != chain['step']
                or type(seq) is not int or seq <= chain['event']):
            return
        chain['event'] = seq
        state = body.get('state')
        if state in ('ACCEPTED', 'RUNNING'):
            return
        result = body.get('result')
        if state != 'SUCCEEDED' or body.get('code') != 'OK' or not isinstance(result, dict):
            self.abort_chain('任务未成功')
        elif chain['step'] == 'deliver':
            chain.update(active=False, message='递送完成 · ' + text(result.get('outcome')))
        elif result.get('target') != chain['target'] or result.get('gripConfirmation') != 'ACTUATOR_ACK':
            self.abort_chain('抓取确认不匹配')
        else:
            chain['active'] = False
            try:
                sent = self._send_locked('scrub-nurse', 'deliver', None)
            except (ConnectionError, ValueError):
                chain['message'] = '递送未发送，请核实持械状态'
                return
            packet = sent['packet']
            chain.update(step='deliver', current=packet['data']['requestId'], sequence=packet['sequenceId'],
                         event=0, deadline=monotonic() + 120.0, active=sent['status'] == 'PENDING',
                         message='抓取完成，正在递送' if sent['status'] == 'PENDING' else '递送状态未知，请核实持械状态')

    def snapshot(self, after):
        with self.lock:
            self.expire_chain()
            fresh = (self.connected and self.presence_received is not None
                     and monotonic() - self.presence_received < PRESENCE_MAX_AGE_SECONDS)
            return {
                'chain': dict(self.chain) if self.chain else None, 'samples': dict(self.samples),
                'stopPending': self.stop_request is not None,
                'broker': {'connected': self.connected, 'message': self.connection_message, 'address': self.endpoint},
                'presence': self.presence if fresh else None, 'total': self.next_entry - 1,
                'entries': [entry for entry in self.entries if entry['id'] > after],
            }

    def submit(self, command):
        if not isinstance(command, dict):
            raise ValueError('请求必须是 JSON 对象')
        device, action, target = command.get('device'), command.get('action'), command.get('target')
        if not isinstance(device, str) or device not in ACTIONS:
            raise ValueError('请选择机械臂')
        if not isinstance(action, str) or action not in ACTIONS[device]:
            raise ValueError('请选择该机械臂支持的动作')
        if action in ('grasp', 'give'):
            if not isinstance(target, str) or target not in TOOLS:
                raise ValueError('请选择要抓取的器械')
        elif target is not None:
            raise ValueError('该动作的目标应为空')

        with self.lock:
            self.expire_chain()
            if action == 'stop':
                self.abort_chain('STOP 已中断组合任务')
            elif device == 'scrub-nurse' and self.chain and self.chain['active']:
                raise ValueError('组合任务进行中，可按 STOP 中断')
            if action != 'give':
                return self._send_locked(device, action, target)
            sent = self._send_locked(device, 'grasp', target)
            packet = sent['packet']
            key = packet['data']['requestId']
            self.chain = dict(grasp=key, current=key, sequence=packet['sequenceId'], step='grasp',
                              target=target, event=0, active=sent['status'] == 'PENDING',
                              deadline=monotonic() + 120.0, message='正在抓取' if sent['status'] == 'PENDING'
                              else '抓取状态未知，已取消自动递送')
            return sent

    def _send_locked(self, device, action, target):
        # Serialize STOP with the decision to issue a follow-up delivery.
        if not self.client.is_connected() or (not self.connected and action != 'stop'):
            raise ConnectionError('Broker 未连接，请连接后再发送')
        if device == 'scrub-nurse' and self.stop_request and action != 'stop':
            raise ValueError('尚未确认停稳，仅允许再次发送 STOP')
        self.sequence[device] = (self.sequence[device] + 1) % 2**32
        sequence = self.sequence[device]
        request_id = str(uuid4())
        if action == 'stop':
            self.stop_request = (request_id, sequence, 0)
        key = (device, request_id)
        self.manual_ids[key] = None
        if len(self.manual_ids) > 300:
            self.manual_ids.popitem(last=False)

        packet = {
            'Device': device, 'type': 'Command', 'timestamp': now_ms(), 'sequenceId': sequence,
            'data': {'requestId': request_id, 'ttlMs': 5000},
            'body': {'action': action, 'target': target},
        }
        topic = f'/device/{device}/v1/command'
        properties = Properties(PacketTypes.PUBLISH)
        properties.ResponseTopic = f'/device/{device}/v1/response'
        properties.CorrelationData = request_id.encode()
        properties.MessageExpiryInterval = 5
        receipt = self.client.publish(topic, json.dumps(packet), qos=1, retain=False, properties=properties)
        if receipt.rc in (mqtt.MQTT_ERR_NO_CONN, mqtt.MQTT_ERR_CONN_LOST):
            return {'topic': topic, 'packet': packet, 'status': 'UNKNOWN'}
        if receipt.rc != mqtt.MQTT_ERR_SUCCESS:
            self.manual_ids.pop(key, None)
            raise ConnectionError(f'MQTT 发送未确认 · {mqtt.error_string(receipt.rc)}')
        return {'topic': topic, 'packet': packet, 'status': 'PENDING'}


class Handler(BaseHTTPRequestHandler):
    def allowed_host(self):
        port = self.server.server_port
        suffix = '' if port == 80 else f':{port}'
        return self.headers.get('Host') in (f'localhost{suffix}', f'127.0.0.1{suffix}')

    def respond(self, code, payload, content_type):
        self.send_response(code)
        self.send_header('Content-Type', content_type + '; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, code, payload):
        self.respond(code, json.dumps(payload).encode(), 'application/json')

    def do_GET(self):
        if not self.allowed_host():
            self.send_json(403, {'error': '请从本机地址打开控制台'})
            return
        url = urlsplit(self.path)
        if url.path in ASSETS:
            filename, content_type = ASSETS[url.path]
            self.respond(200, (HERE / 'web' / filename).read_bytes(), content_type)
        elif url.path == '/api/options':
            self.send_json(200, {'actions': ACTIONS, 'tools': TOOLS})
        elif url.path == '/api/state':
            after = parse_qs(url.query).get('after', ['0'])[0]
            try:
                after = max(0, int(after))
            except ValueError:
                self.send_json(400, {'error': '无效的消息序号'})
                return
            self.send_json(200, self.server.console.snapshot(after))
        else:
            self.send_json(404, {'error': '页面不存在'})

    def do_POST(self):
        if not self.allowed_host() or self.headers.get('Origin') != f'http://{self.headers.get("Host")}':
            self.send_json(403, {'error': '请在本机控制台页面发送命令'})
            return
        if self.path != '/api/command':
            self.send_json(404, {'error': '接口不存在'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if self.headers.get_content_type() != 'application/json' or not 0 < length <= 2048:
                raise ValueError('请发送有效的 JSON 命令')
            request = json.loads(self.rfile.read(length))
            result = self.server.console.submit(request)
        except (ValueError, RecursionError) as error:
            self.send_json(400, {'error': str(error)})
        except ConnectionError as error:
            self.send_json(503, {'error': str(error)})
        else:
            self.send_json(202, result)

    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mqtt-host', help='MQTT broker host (default: local broker listener)')
    parser.add_argument('--mqtt-port', type=int, help='MQTT broker port (default: local listener port or 1883)')
    parser.add_argument('--state-dir', type=Path, default=HERE / '.state', help='Local broker runtime configuration directory')
    parser.add_argument('--mqtt-tls', action='store_true')
    parser.add_argument('--ca-file')
    parser.add_argument('--http-port', type=int, default=8082)
    args = parser.parse_args()
    _, default_port = DEFAULT_MQTT_ADDRESS
    if args.mqtt_host is None:
        args.mqtt_host, default_port = local_broker_address(args.state_dir.expanduser())
    if args.mqtt_port is None:
        args.mqtt_port = default_port
    if not 1 <= args.http_port <= 65535 or not 1 <= args.mqtt_port <= 65535:
        parser.error('端口须在 1 至 65535 之间')
    console = Console(args)
    with ThreadingHTTPServer(('127.0.0.1', args.http_port), Handler) as server:
        server.console = console
        console.client.loop_start()
        print(f'Broker 控制台已启动 · http://127.0.0.1:{args.http_port}/', flush=True)
        print(f'MQTT Broker · {console.endpoint}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            console.client.disconnect()
            console.client.loop_stop()


if __name__ == '__main__':
    main()
