"""Hardware-free WebSocket transport, RGB-D round trip and recording."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from utilities.scrub_stream.publisher import Publisher
from utilities.scrub_stream.receiver import Receiver
from utilities.scrub_stream.simulator import simulate
from utilities.scrub_stream.wire import media, unpack
from utilities.recording.server import RecordingArchive
from utilities.runtime.status import Recorder


class StreamTests(unittest.TestCase):
    def wait_for(self, ready, timeout=6):
        end = time.monotonic() + timeout
        while not ready():
            if time.monotonic() > end:
                self.fail('Timed out waiting for stream')
            time.sleep(.02)

    def test_profile_and_ros_joint_order(self):
        from utilities.config import stream_address
        from utilities.scrub_stream.ros_observer import ordered
        from utilities.scrub_stream.wire import JOINTS
        self.assertEqual(stream_address({'device': 'flex-endo'}, 'profile'), ('auto', 8765))
        cfg = dict(enabled=True, host='127.0.0.1', port=8765)
        self.assertEqual(stream_address(dict(streaming=cfg), 'profile'), ('127.0.0.1', 8765))
        for override in [dict(enabled=1), dict(port=0), dict(host='ws://127.0.0.1/')]:
            with self.assertRaises(ValueError):
                stream_address(dict(streaming={**cfg, **override}), 'profile')
        self.assertEqual(ordered(JOINTS[::-1], [1., 2., float('nan'), 4., 5.]), [None, 5., 4., None, 2., 1.])

    def test_camera_info_with_ros_numpy_scalars(self):
        from utilities.scrub_stream.ros_observer import calibration_body
        msg = SimpleNamespace(k=np.eye(3, dtype=np.float64).flatten(), d=np.zeros(5, np.float32),
                              width=1280, height=720)
        pub = Publisher()
        body = calibration_body(msg, False)
        pub.sample('camera.calibration', body, time.time_ns(), '/camera/camera1/color/camera_info')
        receiver = Receiver(None, None)
        self.assertTrue(receiver.receive('system', pub.latest['camera.calibration'][1]))
        self.assertEqual(receiver.snapshot()['telemetry']['camera.calibration']['body'], body)
        msg.k[0] = np.nan
        with self.assertRaises(ValueError):
            pub.sample('camera.calibration', calibration_body(msg, False), time.time_ns(), '/camera_info')

    @patch.dict(os.environ, {'SN_STREAM_TOKEN': 'private-test-token'})
    def test_handshake_failure_visible_until_reconnect(self):
        pub = Publisher()
        with pub.serve('127.0.0.1', 0, token='different-token') as server:
            port = server.socket.getsockname()[1]
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            with self.assertLogs('utilities.scrub_stream.receiver', level='WARNING') as logs:
                client = Receiver('127.0.0.1', port, images=False).start()
                try:
                    self.wait_for(lambda: len(client.snapshot()['errors']) == 3)
                    snapshot = client.snapshot()
                    self.assertEqual(snapshot['endpoint'], dict(host='127.0.0.1', port=port))
                    self.assertIn('HTTP 401', snapshot['errors']['robot'])
                    self.assertNotIn('private-test-token', json.dumps(snapshot))
                    client.key = 'different-token'
                    self.wait_for(lambda: set(client.snapshot()['channels'].values()) == {'Connected'})
                    self.assertFalse(client.snapshot()['errors'])
                finally:
                    pub.done.set()
                    client.close()
                    server.shutdown()
                    worker.join(2)
            self.assertNotIn('private-test-token', str(logs.output))

    def test_http_preview_is_bound_to_the_requested_frame(self):
        from http.server import ThreadingHTTPServer
        from http.client import HTTPConnection
        from app import _Handler
        receiver = Receiver(None, None)
        depth = np.arange(100, dtype=np.uint16).reshape(10, 10)
        for i in range(2):
            self.assertTrue(receiver.receive('depth', media('depth', depth + 20*i, i, 100+i, i, 'camera')))
        with ThreadingHTTPServer(('127.0.0.1', 0), _Handler) as server:
            server.streams = receiver
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            client = HTTPConnection(*server.server_address, timeout=3)
            try:
                client.request('GET', '/api/scrub-nurse/streams')
                result = json.loads(client.getresponse().read())
                self.assertEqual(result['frames']['depth']['sequenceId'], 1)
                for stamp in ('100', '101', '102'):
                    client.request('GET', '/api/scrub-nurse/depth?stamp=' + stamp)
                    response = client.getresponse()
                    self.assertEqual(response.status, 404 if stamp == '102' else 200)
                    self.assertEqual(response.read(), receiver.image('depth', stamp) or b'')
            finally:
                client.close()
                server.shutdown()
                worker.join(2)

    def test_reconnect_only_resets_affected_channel(self):
        from websockets.sync.server import serve
        from utilities.scrub_stream.wire import encode, observation
        receiver = None
        first = threading.Event()
        release = threading.Event()
        def serve_once(ws):
            if ws.request.path == '/stream/robot':
                ws.send(encode(observation('robot.gripper', dict(command='RESET', state='UNKNOWN'),
                                           0, time.time_ns(), '/test')))
                release.wait(5)
            elif ws.request.path == '/stream/system':
                if not first.is_set():
                    first.set()
                    return
                ws.send(encode(observation('system.performance', dict(inferenceMs=2), 0,
                                           time.time_ns(), '/test')))
                release.wait(5)
            else:
                release.wait(5)
        with serve(serve_once, '127.0.0.1', 0) as server:
            loop = threading.Thread(target=server.serve_forever, daemon=True)
            loop.start()
            receiver = Receiver('127.0.0.1', server.socket.getsockname()[1], images=False).start()
            try:
                self.wait_for(lambda: first.is_set() and 'robot.gripper' in receiver.snapshot()['telemetry'])
                self.wait_for(lambda: 'system.performance' in receiver.snapshot()['telemetry'])
                self.assertIn('robot.gripper', receiver.snapshot()['telemetry'])
            finally:
                release.set()
                receiver.close()
                server.shutdown()
                loop.join(2)

    def test_defaults_and_discovery_validation(self):
        from utilities.config import load_device_profile, stream_address
        from utilities.scrub_stream.discovery import announcement, verify, stream_key
        for device in ('flex-endo', 'scrub-nurse'):
            profile, path = load_device_profile(device)
            settings = {'device': device}
            self.assertEqual(stream_address(settings, path), ('auto', 8765))
            settings.update(streaming=dict(host='auto', port=9001, enabled=False))
            self.assertEqual(stream_address(settings, path), (None, 9001))
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'SN_STREAM_TOKEN':'','SN_MQTT_PASSWORD':''}):
            directory = Path(folder)
            self.assertIsNone(stream_key(directory))
            (directory / 'scrub-nurse.mqtt.secret').write_text('paired')
            key = stream_key(directory)
            self.assertNotEqual(key, 'paired')
            (directory / 'scrub-nurse.stream.secret').write_text('dedicated')
            self.assertEqual(stream_key(directory), 'dedicated')
        message = announcement('127.0.0.1', 8765, key)
        self.assertEqual(verify(message, 8765, key), '127.0.0.1')
        self.assertIsNone(verify(message, 8766, key))
        self.assertIsNone(verify(message, 8765, 'other'))
        self.assertIsNone(verify(message.replace(b'127.0.0.1', b'127.0.0.2'), 8765, key))
        with patch('time.time', return_value=time.time()+70):
            self.assertIsNone(verify(message, 8765, key))

    def test_install_launch_extension_twice(self):
        from scrub_nurse_robo.ros2_ws.install_streaming import integrate
        repo = Path(__file__).resolve().parents[1]
        for prefix in ('install', 'install/sn_bringup'):
            with tempfile.TemporaryDirectory() as folder:
                workspace = Path(folder)
                launch = workspace / prefix / 'share/sn_bringup/bringup/full_system.launch.py'
                launch.parent.mkdir(parents=True)
                launch.write_text('def generate_launch_description():\n    return Description()\n')
                integrate(workspace, repo)
                first = launch.read_text()
                integrate(workspace, repo)
                self.assertEqual(first, launch.read_text())
                self.assertEqual(first.count('utilities.scrub_stream.ros_observer'), 1)
                self.assertIn("LaunchConfiguration('align_depth')", first)
                self.assertIn("LaunchConfiguration('mqtt_host')", first)
                self.assertNotIn('SN_STREAM_TOKEN', first)

    def test_bundled_no_mic_install(self):
        from scrub_nurse_robo.ros2_ws.install_streaming import integrate, WORKSPACE

        def write(path, data='fixture'):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data, encoding="utf-8")

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            ws = repo / 'src/scrub_nurse_robo/ros2_ws'
            install = ws / 'install'
            write(repo / 'src/utilities/scrub_stream/ros_observer.py')
            launch = install / 'sn_bringup/share/sn_bringup/bringup/full_system.launch.py'
            original = (WORKSPACE / 'src/sn_bringup/bringup/full_system.launch.py').read_text(encoding="utf-8")
            write(launch, original)
            with self.assertRaisesRegex(ValueError, 'bundled ur_dashboard_msgs'):
                integrate(ws, repo, crf_no_mic=True)
            for pkg in ('ur_dashboard_msgs', 'ur_controllers', 'ur_robot_driver'):
                write(install / pkg / 'share' / pkg / 'package.sh')
            for name in ('hand_landmarker.task', 'yolo26-obbpose-cadaver.pt'):
                write(repo / 'models/scrub-nurse' / name)
            hand = install / 'sn_hand_detect/share/sn_hand_detect'
            write(hand / 'package.xml')
            detector = install / 'sn_detection/lib/python3.10/site-packages/ultralytics'
            vendor = repo / 'donor'
            for name in ('__init__.py', 'nn/tasks.py', 'cfg/default.yaml'):
                write(detector / name)
                write(vendor / name)
            for name in ('models/__init__.py', 'models/yolo/model.py', 'cfg/models/example.yaml'):
                write(vendor / name)
            with self.assertRaisesRegex(ValueError, 'ultralytics.models'):
                integrate(ws, repo, crf_no_mic=True)
            write(vendor / 'nn/tasks.py', 'different')
            with self.assertRaisesRegex(ValueError, 'Incompatible'):
                integrate(ws, repo, crf_no_mic=True, vendor=vendor)
            self.assertEqual(launch.read_text(encoding="utf-8"), original)
            write(vendor / 'nn/tasks.py')
            integrate(ws, repo, crf_no_mic=True, vendor=vendor)
            first = launch.read_text(encoding="utf-8")
            integrate(ws, repo, crf_no_mic=True)
            self.assertEqual(launch.read_text(encoding="utf-8"), first)
            self.assertIn("'start_mic', default_value='false'", first)
            self.assertNotIn('get_package_share_directory("wheeltec_mic_aiui")', first)
            self.assertIn('"ros2", "run", "sn_detection", "grasp_pose_detect_node"', first)
            self.assertEqual(first.count('additional_env={"SN_MODEL_PATH"'), 1)
            self.assertEqual(first.count('utilities.scrub_stream.ros_observer'), 1)
            self.assertTrue((hand / 'models/hand_landmarker.task').is_file())
            self.assertTrue((detector / 'models/yolo/model.py').is_file())
            self.assertTrue((detector / 'cfg/models/example.yaml').is_file())

    def test_delivery_phases_and_feedback_only_recordings(self):
        from utilities.runtime.status import scrub_readings
        pub = Publisher()
        receiver = Receiver(None, None)
        for phase in ('BRAKING', 'FINAL_APPROACH'):
            pub.sample('perception.hand', dict(phase=phase, side='right', visible=False, pose=None),
                       time.time_ns(), '/delivery/hand_pose', 'world')
            self.assertTrue(receiver.receive('perception', pub.latest['perception.hand'][1]))
            snapshot = scrub_readings(None, receiver)
            self.assertEqual(snapshot['telemetry']['perception.hand']['body']['phase'], phase)
            self.assertIsNone(snapshot['stop'])

    @patch.dict(os.environ, {'SN_STREAM_TOKEN': 'test-key', 'SN_MQTT_USERNAME': 'scrub-nurse',
                             'SN_MQTT_PASSWORD': 'loopback-test'})
    def test_automatic_pairing_through_managed_broker(self):
        import socket
        from utilities.mqtt_broker.client import ScrubNurse
        from utilities.mqtt_broker.broker import mosquitto_runtime
        from utilities.scrub_stream.discovery import announce, endpoint_token
        try:
            mosquitto_runtime()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        host = '127.0.0.1'
        def free_port():
            with socket.socket() as sock:
                sock.bind((host, 0))
                return sock.getsockname()[1]
        port = free_port()
        pub = Publisher(simulated=True)
        token = endpoint_token('test-key', host, port)
        with tempfile.TemporaryDirectory() as folder, pub.serve(host, port, token=token) as server:
            broker_port = free_port()
            remote = ScrubNurse(host, broker_port, 30, state_dir=Path(folder), allow_anonymous=False)
            receiver = Receiver('auto', port).start()
            remote.streams = receiver
            remote.start()
            threads = [threading.Thread(target=server.serve_forever, daemon=True),
                       threading.Thread(target=announce, args=(pub.done, host, broker_port, host,
                                                              port, 'test-key'), daemon=True),
                       threading.Thread(target=simulate, args=(pub,), daemon=True)]
            try:
                self.wait_for(lambda: remote.snapshot()['connection'] == 'Waiting')
                for worker in threads:
                    worker.start()
                self.wait_for(lambda: len(receiver.snapshot()['telemetry']) == 10 and
                              len(receiver.snapshot()['frames']) == 2)
                self.assertEqual(receiver.endpoint, host)
                self.assertEqual(remote.snapshot()['connection'], 'Waiting')
                self.assertIsNone(remote.snapshot()['task'])
            finally:
                pub.done.set()
                receiver.close()
                if threads[0].is_alive():
                    server.shutdown()
                for worker in threads:
                    if worker.ident is not None:
                        worker.join(3)
                remote.close()
            self.assertFalse(any(t.is_alive() for t in threads + receiver.threads))

    @patch.dict(os.environ, {'SN_STREAM_TOKEN': 'test-key', 'SN_MQTT_USERNAME': '',
                             'SN_MQTT_PASSWORD': ''})
    def test_discovery_with_existing_standalone_broker(self):
        import socket
        import subprocess
        from utilities.mqtt_broker.broker import mosquitto_runtime
        from utilities.scrub_stream.discovery import announce
        from utilities.scrub_stream.listener import EndpointListener

        try:
            executable = mosquitto_runtime()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        host = '127.0.0.1'
        with socket.socket() as sock:
            sock.bind((host, 0))
            port = sock.getsockname()[1]
        acl = Path(__file__).resolve().parents[1] / 'src/scrub_nurse_robo/ros2_ws/mqtt_broker/acl.conf'
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'mosquitto.conf'
            config.write_text(f'listener {port} {host}\nallow_anonymous true\nacl_file acl.conf\n')
            (Path(directory) / 'acl.conf').write_bytes(acl.read_bytes())
            child = subprocess.Popen([executable, '-c', config.name], cwd=directory,
                                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            receiver = Receiver('auto', 8765)
            receiver.set_discovery_key('test-key')
            listener = EndpointListener(receiver, host, port).start()
            done = threading.Event()
            beacon = threading.Thread(target=announce, args=(done, host, port, host, 8765, 'test-key'))
            beacon.start()
            try:
                self.wait_for(lambda: receiver.endpoint == host, timeout=12)
            finally:
                done.set()
                beacon.join(3)
                listener.close()
                try:
                    self.assertIsNone(child.poll(), 'Listener stopped an externally owned broker')
                finally:
                    child.terminate()
                    child.wait(timeout=5)

    def test_unaligned_rgb_and_depth_preserve_native_dimensions(self):
        pub = Publisher()
        pub.images(np.zeros((24, 36, 3), np.uint8), np.zeros((12, 16), np.uint16),
                   100, 102, aligned=False)
        rgb = unpack('rgb', pub.latest['rgb'][1])[0]
        depth = unpack('depth', pub.latest['depth'][1])[0]
        self.assertEqual((rgb['width'], depth['width']), (36, 16))
        self.assertEqual(rgb['pairId'], depth['pairId'])
        self.assertIs(depth['aligned'], False)

    def test_disabled_and_invalid(self):
        r = Receiver(None, None).start()
        self.assertFalse(r.threads)
        self.assertFalse(r.snapshot()['channels'])
        for raw in (b'', b'\x00\x00\x02\x00', 'bad', b'not-an-image'):
            self.assertFalse(r.receive('rgb', raw))
        for raw in ('{}', '{"type":"Command"}', '{"type":"Data","type":"Data"}', b'{}'):
            self.assertFalse(r.receive('robot', raw))
        self.assertFalse(r.snapshot()['telemetry'])
        with patch.dict(os.environ, {'SN_STREAM_TOKEN': ''}):
            with self.assertRaises(ValueError):
                Publisher().serve('0.0.0.0', 0)

    def test_lossless_depth_replay(self):
        depth = np.array([[0, 125, 5025], [65535, 32, 4096]], dtype=np.uint16)
        packet = media('depth', depth, 1, time.time_ns(), 'pair1', 'camera')
        header, payload, jpeg = unpack('depth', packet)
        self.assertEqual(header['pairId'], 'pair1')
        self.assertTrue(jpeg.startswith(b'\xff\xd8'))
        np.testing.assert_array_equal(cv2.imdecode(np.frombuffer(payload, np.uint8), -1), depth)
        r = Receiver(None, None)
        self.assertFalse(r.receive('rgb', packet))
        self.assertTrue(r.receive('depth', packet))
        self.assertFalse(r.receive('depth', packet))
        self.assertEqual(r.image('depth'), jpeg)
        with patch('utilities.scrub_stream.receiver.time.monotonic', return_value=time.monotonic()+2):
            self.assertIsNone(r.image('depth'))

    @patch.dict(os.environ, {'SN_STREAM_TOKEN': 'local-test-only'})
    def test_loopback_and_recording(self):
        pub = Publisher(simulated=True)
        with tempfile.TemporaryDirectory() as folder, pub.serve('127.0.0.1', 0) as server:
            recorder = Recorder(SimpleNamespace(snapshot=lambda: dict(config={}, robot={}, camera={})), folder)
            recorder.start()
            threads = [threading.Thread(target=server.serve_forever, daemon=True),
                       threading.Thread(target=simulate, args=(pub,), daemon=True)]
            for worker in threads:
                worker.start()
            client = Receiver('127.0.0.1', server.socket.getsockname()[1], recorder).start()
            try:
                self.wait_for(lambda: len(client.snapshot()['telemetry']) == 10 and
                              len(client.snapshot()['frames']) == 2)
                self.assertEqual(set(client.snapshot()['channels'].values()), {'Connected'})
                self.assertTrue(client.image('rgb').startswith(b'\xff\xd8'))
                self.assertTrue(client.image('depth').startswith(b'\xff\xd8'))
                time.sleep(.25)
            finally:
                pub.done.set()
                client.close()
                server.shutdown()
                for worker in threads:
                    worker.join(2)
                recorder.close()
            self.assertFalse(any(t.is_alive() for t in client.threads))
            archive = RecordingArchive(folder)
            session = archive.sessions()[0]['id']
            window = archive.window(session, 0, 10)
            self.assertTrue(window['ended'])
            self.assertGreater(window['counts']['scrub_data'], 10)
            self.assertTrue({v['pair'] for _, v in window['rgb']} &
                            {v['pair'] for _, v in window['depth']})
            for channel in ('rgb', 'depth'):
                self.assertTrue(archive.scrub_image(session, channel, 0).startswith(b'\xff\xd8'))
                with self.assertRaises(ValueError):
                    archive.scrub_image(session, channel, -1)
