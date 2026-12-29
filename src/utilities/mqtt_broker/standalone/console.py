"""Serve the local broker console and exchange protocol messages over MQTT."""

import argparse
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
from pathlib import Path
import socket
import sys
from threading import Event, RLock, Thread
from time import monotonic, time_ns
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from utilities.mqtt_broker.protocol import (MAX_PACKET_BYTES, confirmed_grasp, confirmed_stop,
                                            previous_session_stop, unique_object)
from utilities.mqtt_broker.session import RELEASE_TIMEOUT, STOP_TIMEOUT, TTL_MS
from utilities.mqtt_broker.standalone.presence import HEARTBEAT_TOPICS, PEERS, PRESENCE_TOPIC, valid_heartbeat
from utilities.scrub_stream.discovery import TOPIC as ENDPOINT
from utilities.scrub_stream.receiver import Receiver
from utilities.scrub_stream.telemetry import Telemetry
from utilities.scrub_stream.wire import MAX_JSON

HERE = Path(__file__).resolve().parent
DEFAULT_MQTT_ADDRESS = ('127.0.0.1', 1883)
CONSOLE_SOURCE = 'broker-console'
ACTIONS = {
    'scrub-nurse': {'move_to_startup_pose': '回原位', 'grasp': '抓取器械', 'deliver': '仅递送（当前持械）',
                    'give': '递送＋器械（同械免抓）', 'stop': '停止并松爪'},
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
TOPICS.update({topic: (peer, 'heartbeat') for topic, peer in HEARTBEAT_TOPICS.items()})
TELEMETRY = {
    '/device/scrub-nurse/v1/telemetry/state': ('robot', ('robot.state', 'robot.gripper')),
    '/device/scrub-nurse/v1/telemetry/perception': ('perception', ('perception.hand', 'perception.instrument')),
}
REQUIRED = [(topic, 0 if channel == 'heartbeat' else 1)
            for topic, (_, channel) in TOPICS.items()] + [(PRESENCE_TOPIC, 0)]
SUBSCRIPTIONS = REQUIRED + [(topic, 1) for topic in TELEMETRY] + [(ENDPOINT, 0)]
QUERY_INTERVAL = 5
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
        self.lock = RLock()
        self.args = args
        self.done = Event()
        self.worker = Thread(target=self._run, name='broker-console', daemon=True)
        self.client = None
        self.telemetry = Telemetry()
        self.last_joint = None
        self.stop_request = None
        self.chain = None
        self.streams = Receiver(getattr(args, 'stream_host', None), getattr(args, 'stream_port', None),
                                images=False)
        self.connected = False
        self.connection_message = '正在连接 Broker'
        self.entries = deque(maxlen=300)
        self.manual_ids = OrderedDict()
        self.sequence = {device: 0 for device in ACTIONS}
        self.presence = None
        self.presence_received = None
        self.next_entry = 1

    def _new_client(self):
        options = {'client_id': f'{CONSOLE_SOURCE}-{uuid4().hex[:8]}', 'protocol': mqtt.MQTTv5}
        if hasattr(mqtt, 'CallbackAPIVersion'):
            options['callback_api_version'] = mqtt.CallbackAPIVersion.VERSION2
        client = mqtt.Client(**options)
        client.connect_timeout = 3
        client.max_queued_messages_set(16)
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
        client.on_subscribe = self.on_subscribe
        client.on_message = self.on_message
        client.on_socket_open = self.on_socket_open
        if self.args.mqtt_tls:
            client.tls_set(ca_certs=self.args.ca_file)
        return client

    def start(self):
        self.streams.start()
        self.worker.start()

    def close(self):
        self.done.set()
        self.worker.join(timeout=5)
        self.streams.close()

    def _run(self):
        # A Paho client owns its QoS 1 retry queue. Never reconnect a used
        # client, even if publish() reported NO_CONN on the last command.
        while not self.done.is_set():
            try:
                client = self._new_client()
            except (OSError, ValueError) as exc:
                self.set_connection(False, f'MQTT 配置错误 · {exc}')
                return
            try:
                with self.lock:
                    self.client = client
                client.connect(self.args.mqtt_host, self.args.mqtt_port, keepalive=30, clean_start=True)
                deadline = monotonic() + 5
                while not self.done.is_set() and client.loop(timeout=.1) == mqtt.MQTT_ERR_SUCCESS:
                    if not self.connected and monotonic() >= deadline:
                        break
                    self._query_stop()
            except (OSError, RuntimeError) as exc:
                self.set_connection(False, str(exc))
            finally:
                with self.lock:
                    self.client = None
                    self.set_connection(False, 'Broker 已断开，正在重连')
                client.disconnect()
            self.done.wait(1)

    def _query_stop(self):
        with self.lock:
            stop = self.stop_request
            now = monotonic()
            if not self.connected or not stop or now < stop['query_at']:
                return
            stop['query_at'] = now + QUERY_INTERVAL
            packet = dict(Device='scrub-nurse', type='Query', timestamp=now_ms(),
                          sequenceId=stop['sequenceId'], body={},
                          data=dict(requestId=stop['requestId'], ttlMs=TTL_MS))
            self._publish(packet, 'query')

    def set_connection(self, connected, message):
        with self.lock:
            self.connected, self.connection_message = connected, message
            if not connected:
                self.presence_received = None
                self.telemetry = Telemetry()
                self.last_joint = None
                if self.stop_request:
                    self.stop_request['query_at'] = 0
                    self.stop_request['deadline'] = 0
                self.abort_chain('连接中断，已取消自动衔接')

    def on_connect(self, client, userdata, flags, reason, properties=None):
        if reason != 0:
            self.set_connection(False, f'Broker 拒绝连接 · {reason}')
            return
        result, _ = client.subscribe([
            (topic, mqtt.SubscribeOptions(qos=qos, retainAsPublished=True, retainHandling=2))
            for topic, qos in SUBSCRIPTIONS
        ])
        self.set_connection(False, '正在订阅报文' if result == mqtt.MQTT_ERR_SUCCESS else '订阅请求失败')

    def on_disconnect(self, client, userdata, *args):
        self.set_connection(False, 'Broker 已断开，正在重连')

    def on_subscribe(self, client, userdata, mid, codes, properties=None):
        ready = len(codes) == len(SUBSCRIPTIONS) and all(
            code == qos for code, (_, qos) in zip(codes, REQUIRED))
        self.set_connection(ready, 'Broker 已连接' if ready else 'Broker 未授予所需的 Topic 订阅')

    def on_socket_open(self, client, userdata, sock):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def on_message(self, client, userdata, message):
        if message.topic == ENDPOINT:
            if not message.retain:
                self.streams.discover(message.payload)
            return
        if message.topic == PRESENCE_TOPIC:
            self.update_presence(message)
            return
        telemetry = TELEMETRY.get(message.topic)
        route = ('scrub-nurse', 'telemetry') if telemetry else TOPICS.get(message.topic)
        if route is None:
            return
        device, channel = route
        captured = now_ms()
        limit = MAX_JSON if telemetry else MAX_PACKET_BYTES
        try:
            if len(message.payload) > limit:
                raise ValueError('Packet too large')
            raw = message.payload.decode('utf-8')
            packet = json.loads(raw, object_pairs_hook=unique_object)
            json.dumps(packet, ensure_ascii=False, allow_nan=False).encode('utf-8')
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
            if telemetry:
                group, streams = telemetry
                if (message.retain or not isinstance(data, dict) or data.get('stream') not in streams
                        or not self.telemetry.accept(group, packet, mqtt=True)):
                    return
                # Keep every latest reading but cap joint history at one row per second.
                if data['stream'] == 'robot.state':
                    now = monotonic()
                    if self.last_joint is not None and now - self.last_joint < 1:
                        return
                    self.last_joint = now
            if (device == 'scrub-nurse' and channel == 'heartbeat' and not message.retain
                    and valid_heartbeat(packet, device) and packet['sequenceId'] == 0):
                self.telemetry = Telemetry()
                self.last_joint = None
                self.abort_chain('网关重启，已取消自动衔接')
            if device == 'scrub-nurse' and channel == 'command':
                if body.get('action') == 'stop':
                    self.abort_chain('STOP 已中断组合任务')
                elif self.chain and request_id not in (self.chain['grasp'], self.chain['current']):
                    self.abort_chain('已收到其他指令')
            if device == 'scrub-nurse' and channel == 'query' and self.chain and request_id == self.chain['current']:
                self.abort_chain('查询恢复不自动递送')
            if device == 'scrub-nurse' and channel == 'response' and not message.retain:
                correlation = getattr(getattr(message, 'properties', None), 'CorrelationData', None)
                if correlation is not None and correlation != request_id.encode():
                    return
                if type(packet.get('timestamp')) is not int or not 0 < packet['timestamp'] < 2**63:
                    return
                self.advance_chain(packet, body, request_id)
            if channel == 'command' and (device, request_id) in self.manual_ids:
                source = CONSOLE_SOURCE
            stopped = confirmed_stop(body)
            sequence = packet.get('sequenceId')
            event = body.get('eventSeq')
            if (self.stop_request and device == 'scrub-nurse' and channel == 'response'
                    and not message.retain and packet.get('Device') == device
                    and packet.get('type') == 'Response' and body.get('action') == 'stop'
                    and type(sequence) is int and request_id == self.stop_request['requestId']
                    and sequence == self.stop_request['sequenceId']
                    and type(event) is int and event > self.stop_request['eventSeq']):
                stop = self.stop_request
                stop['eventSeq'] = event
                if stopped or previous_session_stop(body):
                    self.stop_request = None
                elif body.get('state') == 'RUNNING' and body.get('code') == 'RELEASING' and not stop['releasing']:
                    stop['releasing'] = True
                    stop['deadline'] = stop['query_at'] = monotonic() + RELEASE_TIMEOUT
                elif body.get('state') not in ('ACCEPTED', 'RUNNING'):
                    stop['deadline'] = 0
            self.entries.append({
                'sequenceId': sequence, 'retained': message.retain, 'packetDevice': packet.get('Device'),
                'stopConfirmed': stopped,
                'id': self.next_entry, 'time': captured, 'topic': message.topic,
                'device': device, 'channel': channel, 'source': source, 'qos': message.qos,
                'type': text(packet.get('type')),
                'action': data['stream'] if telemetry else text(body.get('action')), 'target': target,
                'state': '' if telemetry else text(body.get('state')), 'code': text(body.get('code')),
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
        if (packet.get('Device') != 'scrub-nurse' or type(packet.get('sequenceId')) is not int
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
        if state == 'REJECTED' and body.get('code') == 'PRECONDITION_FAILED':
            held = text(result.get('heldTarget')) if isinstance(result, dict) else ''
            self.abort_chain('当前持有' + TOOLS[held] + '，与目标不符' if held in TOOLS else '持械条件未满足')
        elif state != 'SUCCEEDED' or body.get('code') != 'OK' or not isinstance(result, dict):
            self.abort_chain('任务未成功')
        elif chain['step'] == 'deliver':
            chain.update(active=False, message='递送完成 · ' + text(result.get('outcome')))
        elif not confirmed_grasp(body, chain['target'], reuse_held=True):
            self.abort_chain('抓取确认不匹配')
        else:
            chain['active'] = False
            try:
                sent = self._send_locked('scrub-nurse', 'deliver', None, params={'expectedTarget': chain['target']})
            except (ConnectionError, ValueError):
                chain['message'] = '递送未发送，请核实持械状态'
                return
            packet = sent['packet']
            progress = '已持有目标器械，跳过抓取' if result['gripConfirmation'] == 'HELD_RECORD' else '抓取完成'
            chain.update(step='deliver', current=packet['data']['requestId'], sequence=packet['sequenceId'],
                         event=0, deadline=monotonic() + 120.0, active=sent['status'] == 'PENDING',
                         message=progress + '，正在递送' if sent['status'] == 'PENDING' else '递送状态未知，请核实持械状态')

    def _samples(self):
        # Independent sequence spaces. Prefer fresh MQTT data, and keep
        # WebSocket feedback usable during broker outages.
        samples = self.streams.snapshot()['telemetry']
        for sample in samples.values():
            sample['transport'] = 'WebSocket'
        for key, sample in self.telemetry.snapshot().items():
            if key not in samples or samples[key]['stale'] or not sample['stale']:
                samples[key] = dict(sample, transport='MQTT')
        return samples

    def snapshot(self, after):
        with self.lock:
            self.expire_chain()
            fresh = (self.connected and self.presence_received is not None
                     and monotonic() - self.presence_received < PRESENCE_MAX_AGE_SECONDS)
            return {
                'chain': dict(self.chain) if self.chain else None, 'samples': self._samples(),
                'stopPending': self.stop_request is not None,
                'stopStatus': (None if not self.stop_request else
                               'UNKNOWN' if monotonic() >= self.stop_request['deadline'] else
                               'RELEASING' if self.stop_request['releasing'] else 'PENDING'),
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
            sent = self._send_locked(device, 'grasp', target, params={'reuseHeld': True})
            packet = sent['packet']
            key = packet['data']['requestId']
            self.chain = dict(grasp=key, current=key, sequence=packet['sequenceId'], step='grasp',
                              target=target, event=0, active=sent['status'] == 'PENDING',
                              deadline=monotonic() + 120.0, message='正在核对持械或抓取' if sent['status'] == 'PENDING'
                              else '抓取状态未知，已取消自动递送')
            return sent

    def _send_locked(self, device, action, target, *, params=None):
        # Serialize STOP with the decision to issue a follow-up delivery.
        if self.done.is_set() or not self.client or not self.client.is_connected() or (not self.connected and action != 'stop'):
            raise ConnectionError('Broker 未连接，请连接后再发送')
        if device == 'scrub-nurse' and self.stop_request and action != 'stop':
            raise ValueError('尚未确认停稳和松爪，仅允许再次发送 STOP')
        self.sequence[device] = (self.sequence[device] + 1) % 2**32
        sequence = self.sequence[device]
        request_id = str(uuid4())
        if action == 'stop':
            deadline = monotonic() + STOP_TIMEOUT
            self.stop_request = dict(requestId=request_id, sequenceId=sequence, eventSeq=0,
                                     releasing=False, deadline=deadline, query_at=deadline)
        key = (device, request_id)
        self.manual_ids[key] = None
        if len(self.manual_ids) > 300:
            self.manual_ids.popitem(last=False)

        packet = {
            'Device': device, 'type': 'Command', 'timestamp': now_ms(), 'sequenceId': sequence,
            'data': {'requestId': request_id, 'ttlMs': TTL_MS},
            'body': {'action': action, 'target': target},
        }
        if params:
            packet['body']['params'] = params
        topic, receipt = self._publish(packet, 'command')
        if receipt.rc in (mqtt.MQTT_ERR_NO_CONN, mqtt.MQTT_ERR_CONN_LOST):
            return {'topic': topic, 'packet': packet, 'status': 'UNKNOWN'}
        if receipt.rc != mqtt.MQTT_ERR_SUCCESS:
            self.manual_ids.pop(key, None)
            raise ConnectionError(f'MQTT 发送未确认 · {mqtt.error_string(receipt.rc)}')
        return {'topic': topic, 'packet': packet, 'status': 'PENDING'}

    def _publish(self, packet, channel):
        prefix = f"/device/{packet['Device']}/v1/"
        properties = Properties(PacketTypes.PUBLISH)
        properties.ResponseTopic = prefix + 'response'
        properties.CorrelationData = packet['data']['requestId'].encode()
        properties.MessageExpiryInterval = TTL_MS // 1000
        topic = prefix + channel
        receipt = self.client.publish(topic, json.dumps(packet), qos=1, retain=False, properties=properties)
        return topic, receipt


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
            self.respond(200, (self.server.web / filename).read_bytes(), content_type)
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


def main(*, home=HERE, http_port=8082, websocket=True):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mqtt-host', help='MQTT broker host (default: local broker listener)')
    parser.add_argument('--mqtt-port', type=int, help='MQTT broker port (default: local listener port or 1883)')
    parser.add_argument('--state-dir', type=Path, default=home / '.state', help='Local broker runtime configuration directory')
    parser.add_argument('--mqtt-tls', action='store_true')
    parser.add_argument('--ca-file')
    parser.add_argument('--http-port', type=int, default=http_port)
    args = parser.parse_args()
    _, default_port = DEFAULT_MQTT_ADDRESS
    if args.mqtt_host is None:
        args.mqtt_host, default_port = local_broker_address(args.state_dir.expanduser())
    if args.mqtt_port is None:
        args.mqtt_port = default_port
    if not 1 <= args.http_port <= 65535 or not 1 <= args.mqtt_port <= 65535:
        parser.error('端口须在 1 至 65535 之间')
    if websocket:
        from utilities.config import load_flex_endo_settings
        settings = load_flex_endo_settings()
        args.stream_host, args.stream_port = settings.stream_host, settings.stream_port
    console = Console(args)
    with ThreadingHTTPServer(('127.0.0.1', args.http_port), Handler) as server:
        server.console = console
        server.web = home / 'web'
        console.start()
        print(f'Broker 控制台已启动 · http://127.0.0.1:{args.http_port}/', flush=True)
        print(f'MQTT Broker · {console.endpoint}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            console.close()


if __name__ == '__main__':
    main()
