"""Offline checks for component failures, stop ordering and tracking arbitration."""

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import app
from flex_endo_robo.control_node import ControlNode
from flex_endo_robo.flex_endo.flex_control import FlexControl
from flex_endo_robo.flex_endo import flex_ipc as ipc
from llm import LLMService
from scope.camera import CameraFeed
from utilities.runtime.events import record_event
from utilities.runtime.status import Recorder
from utilities.runtime.tasks import TaskCoordinator, TaskExecutor, TaskState


def runtime():
    flex = Mock(stop_request=None)
    flex.status.action = 0
    flex.connection_issue.return_value = None
    flex.set_tracking.return_value = True
    node = Mock(control_lock=threading.RLock(), flex=flex, flex_stop_delivered=True, dt=.008)
    ack = Future()
    ack.set_result(None)
    # Model the driver consuming stop_request before the task entry check.
    def interrupt(arm):
        flex.stop_request = 7
        return ack if arm else None

    def acknowledged(request):
        flex.stop_request = None
        return request == 7

    node.cmd_interrupt.side_effect = interrupt
    flex.stop_acknowledged.side_effect = acknowledged
    camera = CameraFeed()
    camera.select_mode('test')  # The tracking fixtures use the Test detector's bottle category.
    camera.wait_for_observation = Mock(return_value=object())
    server = SimpleNamespace(node=node, relay=Mock(), tasks=TaskState(), camera=camera,
                             recorder=Mock(), stopping=False, interrupting=False)
    server.relay.freedrive_busy.return_value = False
    server.executor = TaskExecutor(server)
    server.coordinator = TaskCoordinator(server)
    return server


def voice_track(server):
    voice = LLMService(server)
    voice._desired = True
    asyncio.run(voice._dispatch({'slots': {'I': 'track', 'T': 'bottle', 'P': 'none'}}, 0, 0))
    return voice.snapshot()['events'][-1]


class Dashboard(unittest.TestCase):
    def test_external_broker_is_discovery_only(self):
        for host in ('auto', None, '127.0.0.1'):
            srv = SimpleNamespace(recorder=Mock())
            args = SimpleNamespace(mqtt_manage_broker=False, mqtt_broker_host='127.0.0.1',
                                   mqtt_broker_port=1883, mqtt_heartbeat_interval_s=30,
                                   stream_host=host, stream_port=8765)
            with patch.object(app, 'ScrubNurse') as managed, patch.object(app, 'Receiver') as receiver, \
                    patch.object(app, 'EndpointListener') as listener, ExitStack() as resources:
                receiver.return_value.start.return_value.auto = host == 'auto'
                app._start_scrub_control(srv, args, resources)
                app._start_scrub_streams(srv, args, resources)
                managed.assert_not_called()
                self.assertFalse(srv.scrub.snapshot()['broker_connected'])
                srv.scrub.request_stop()
                publish = Mock()
                srv.scrub.pump(publish)
                publish.assert_not_called()
                with self.assertRaises(RuntimeError):
                    srv.scrub.reserve(1, None, srv.scrub.revision)
                self.assertEqual(listener.called, host == 'auto')
            srv.streams.close.assert_called_once()
            if host == 'auto':
                listener.return_value.start.return_value.close.assert_called_once()

    def test_config_orders_runtime_tasks_by_dashboard_index(self):
        handler = SimpleNamespace(path='/api/config', server=SimpleNamespace(camera=CameraFeed()), _json=Mock())
        app._Handler.do_GET(handler)
        config = handler._json.call_args.args[0]
        self.assertEqual([task['id'] for task in config['tasks']], [12, *range(1, 12), 13, 14, 15, 16])
        self.assertEqual(config['tasks'][-1]['label'], 'Tracking')
        self.assertEqual(config['scrub_tools'], app.TOOLS)

    def test_dashboard_resources_are_served(self):
        import re
        page = (app.STATIC_DIR / 'index.html').read_text(encoding='utf-8')
        css = (app.STATIC_DIR / 'platform.css').read_text(encoding='utf-8')
        routes = re.findall(r'(?:src|href)="(/(?:static|imgs)/[^"]+)"', page)
        routes.extend('/static/' + url for url in re.findall(r'url\("([^"]+)"\)', css)
                      if not url.startswith('data:'))
        for route in routes:
            with self.subTest(route=route):
                file, mime = app.STATIC_ROUTES[route]
                self.assertTrue((app.STATIC_DIR / file).is_file())
                if route.endswith('.woff2'):
                    self.assertEqual(mime, 'font/woff2')


class Tracking(unittest.TestCase):
    def test_preflight_has_no_side_effects_for_voice_or_dashboard(self):
        for reason in ('no_robot', 'no_flex', 'freedrive', 'disabled', 'not_ready'):
            for voice in (False, True):
                with self.subTest(reason=reason, voice=voice):
                    s = runtime()
                    if reason == 'no_robot':
                        s.relay = s.node.flex = None
                    elif reason == 'no_flex':
                        s.node.flex = None
                    elif reason == 'freedrive':
                        s.relay.freedrive_busy.return_value = True
                    elif reason == 'disabled':
                        s.camera.vision_enabled = False
                    else:
                        s.node.flex.check_tracking_ready.side_effect = ValueError('not calibrated')
                    if s.camera.vision_enabled:
                        s.camera.select_category(0)
                    before = s.camera.status()
                    code = voice_track(s)['http_status'] if voice else s.coordinator.select(16)[1]
                    self.assertEqual(code, 409)
                    self.assertEqual(s.camera.status(), before)
                    self.assertEqual(s.tasks.snapshot(), TaskState().snapshot())
                    s.node.cmd_interrupt.assert_not_called()
                    s.camera.wait_for_observation.assert_not_called()

    def test_voice_and_dashboard_require_an_observation_of_the_requested_revision(self):
        for voice in (False, True):
            with self.subTest(voice=voice):
                s = runtime()
                if not voice:
                    s.camera.select_category(39)
                code = voice_track(s)['http_status'] if voice else s.coordinator.select(16)[1]
                self.assertEqual(code, 200)
                self.assertEqual(s.camera.wait_for_observation.call_args.args, (2, 39))
                s.node.flex.set_tracking.assert_called_once_with(True, s.node)
                self.assertEqual(s.tasks.snapshot()['phase'], 'running')

    def test_failed_preparation_restores_only_its_own_category(self):
        for newer in (False, True):
            s = runtime()
            s.camera.select_category(0)

            def wait(*args, **kwargs):
                if newer:
                    s.camera.select_category(41)
                raise ValueError('no observation')

            s.camera.wait_for_observation.side_effect = wait
            self.assertEqual(voice_track(s)['http_status'], 503)
            self.assertEqual(s.camera.status()['category'], 41 if newer else 0)
            s.node.flex.set_tracking.assert_not_called()

    def test_stop_during_camera_wait_preempts_activation(self):
        s = runtime()
        waiting, release = threading.Event(), threading.Event()

        def wait(*args, cancelled):
            waiting.set()
            release.wait(2)
            return None if cancelled() else object()

        s.camera.wait_for_observation.side_effect = wait
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(s.coordinator.select, 16, target='bottle')
            try:
                self.assertTrue(waiting.wait(2))
                self.assertEqual(s.coordinator.select(0)[1], 202)
            finally:
                release.set()
            self.assertFalse(result.result(timeout=2)[0]['ok'])
        s.node.flex.set_tracking.assert_not_called()
        self.assertEqual(s.tasks.snapshot()['id'], 0)
        self.assertIsNone(s.camera.status()['category'])
        self.assertFalse(s.interrupting)

    def test_listen_revocation_while_waiting_rolls_back_without_activation(self):
        s = runtime()
        valid = threading.Event()
        valid.set()
        result, _ = s.coordinator.select(16, target='bottle', valid=valid.is_set,
                                         on_waiting=lambda name: valid.clear())
        self.assertFalse(result['ok'])
        self.assertEqual(s.tasks.snapshot()['id'], 0)
        self.assertIsNone(s.camera.status()['category'])
        s.node.flex.set_tracking.assert_not_called()

    def test_stop_failure_keeps_camera_selection(self):
        s = runtime()
        s.node.cmd_interrupt.side_effect = None
        ack = Future()
        ack.set_result('UR5 did not confirm')
        s.node.cmd_interrupt.return_value = ack
        s.node.flex.stop_request = 7
        response, code = s.coordinator.select(16, target='bottle')
        self.assertEqual(code, 503)
        self.assertEqual(response['arm'], 'unconfirmed')
        self.assertEqual(s.camera.status()['revision'], 1)
        s.camera.wait_for_observation.assert_not_called()


class Shutdown(unittest.TestCase):
    def test_ctrl_c_and_server_error_quiesce_before_voice_join(self):
        for exc, rc in ((KeyboardInterrupt(), 0), (RuntimeError('test server exit'), 1)):
            with self.subTest(exc=exc), ExitStack() as stack:
                mocks = {name: stack.enter_context(patch.object(app, name)) for name in (
                    'ThreadingHTTPServer', 'RecordingArchive', 'DiagnosticLog', 'PerformanceMonitor',
                    'CameraFeed', 'ControlNode', 'Status', 'Recorder',
                    'LLMService', 'open_relay', 'FlexClient', 'ScrubNurse')}
                stack.enter_context(patch.object(sys, 'argv', ['app.py', '--no-flex-endo', '--no-scope']))
                stack.enter_context(patch.object(app.log, 'exception'))
                s = mocks['ThreadingHTTPServer'].return_value.__enter__.return_value
                node = mocks['ControlNode'].return_value
                node.flex = None
                node.flex_stop_delivered = False
                node.cmd_interrupt.return_value = None
                calls = []

                def serve():
                    self.assertEqual(s.coordinator.select(3)[1], 200)
                    self.assertIsNotNone(s.executor.active)
                    raise exc

                def join_voice():
                    self.assertTrue(s.stopping)
                    self.assertIsNone(s.executor.active)
                    self.assertEqual(s.coordinator.select(3)[1], 409)
                    calls.append('voice')

                s.serve_forever.side_effect = serve
                node.stop.side_effect = lambda: calls.append('node')
                mocks['LLMService'].return_value.close.side_effect = join_voice
                self.assertEqual(app._run_app(), rc)
                self.assertEqual(calls, ['node', 'voice'])
                mocks['ScrubNurse'].return_value.start.return_value.close.assert_called_once()
                self.assertEqual(node.cmd_interrupt.call_count, 2)
                mocks['open_relay'].assert_not_called()
                mocks['FlexClient'].assert_not_called()

    def test_shutdown_waits_for_inflight_ack_and_blocks_activation(self):
        s = runtime()
        ack = Future()
        started, closing = threading.Event(), threading.Event()

        def interrupt(arm):
            s.node.flex.stop_request = 7
            started.set()
            return ack

        s.node.cmd_interrupt.side_effect = interrupt
        with ThreadPoolExecutor(2) as pool:
            task = pool.submit(s.coordinator.select, 3)
            try:
                self.assertTrue(started.wait(2))
                s.executor.cancel = Mock(side_effect=closing.set)
                shutdown = pool.submit(s.coordinator.shutdown)
                self.assertTrue(closing.wait(2))
                self.assertFalse(shutdown.done())
                self.assertEqual(s.coordinator.select(4)[1], 409)
            finally:
                ack.set_result(None)
            shutdown.result(timeout=2)
            self.assertFalse(task.result(timeout=2)[0]['ok'])
        s.node.cmd_interrupt.assert_called_once()
        s.node.flex.stop_acknowledged.assert_called_once_with(7)
        self.assertIsNone(s.executor.active)
        self.assertEqual(s.tasks.snapshot()['id'], 0)

    def test_dashboard_stop_waits_for_flex_even_if_relay_fails_and_is_not_reissued(self):
        for relay_failure in (False, True):
            with self.subTest(relay_failure=relay_failure):
                s = runtime()
                s.shutdown = Mock()
                s.node.flex.stop_request = 7
                if relay_failure:
                    s.relay.submit.side_effect = RuntimeError('relay unavailable')
                else:
                    s.relay.submit.return_value.result.return_value = None
                handler = object.__new__(app._Handler)
                handler.server = s
                handler._json = Mock()
                handler._stop_session()
                s.coordinator.shutdown()
                s.shutdown.assert_called_once()
                s.relay.submit.assert_called_once_with('estop')
                s.node.flex.stop_acknowledged.assert_called_once_with(7)
                s.node.cmd_interrupt.assert_not_called()
                body, *status = handler._json.call_args.args
                self.assertEqual(body['flex'], 'confirmed')
                if relay_failure:
                    self.assertEqual(status, [503])
                else:
                    self.assertTrue(body['ok'])

    def test_unconfirmed_stop_is_reported(self):
        s = runtime()
        s.node.flex_stop_delivered = False
        with self.assertRaisesRegex(RuntimeError, 'Flex did not confirm'):
            s.coordinator.shutdown()
        self.assertTrue(s.stopping)
        self.assertIsNotNone(s.tasks.snapshot()['error'])


class RecordingIsolation(unittest.TestCase):
    def test_recorder_fault_does_not_break_preview_task_or_voice(self):
        s = runtime()
        s.recorder.event.side_effect = RuntimeError('broken event queue')
        s.recorder.status.side_effect = RuntimeError('broken status')
        camera = s.camera
        camera.recorder = s.recorder
        capture = Mock()

        def read():
            if camera.status()['ready']:
                camera._closed = True
            return True, np.zeros((64, 64, 3), np.uint8)

        capture.read.side_effect = read
        with patch.dict('utilities.runtime.events._last_warning', clear=True), \
                self.assertLogs('RecordingEvents', level='ERROR'):
            camera._capture(capture)
            self.assertTrue(camera.status()['ready'])
            self.assertIsNone(camera.status()['error'])
            self.assertEqual(voice_track(s)['http_status'], 200)
            self.assertEqual(s.coordinator.select(0)[1], 200)
        self.assertEqual(s.tasks.snapshot()['id'], 0)

    def test_log_sink_failure_does_not_recurse(self):
        recorder = Recorder(None)
        try:
            recorder.event = Mock(side_effect=RuntimeError('broken sink'))
            record_event(recorder, 'injected_failure', {})
            recorder.event.assert_called_once()
        finally:
            recorder.close()


class RobotTaskBoundary(unittest.TestCase):
    def test_reset_preserves_pivot_and_rejects_changed_reference(self):
        node = object.__new__(ControlNode)
        node.arm_mode, node.rcm_enabled = 'rcm', True
        node._arm_ready = Mock(return_value=True)
        node.rcm_ref_axis = np.array([0., 0., 1.])
        node.rcm_world_point = np.zeros(3)
        node.joint_positions = np.zeros(6)
        node._q_cmd = None
        node._teleop_servo_active = False
        node._arm_moving = False
        node._rcm_pose_is_valid = Mock(return_value=True)
        node.kin = Mock()
        node.kin.tube_axis_in_base.return_value = (node.rcm_ref_axis.copy(), None, np.array([0., 0., .2]))
        reference = node.capture_reset_reference()
        self.assertTrue(node.reset_settled(reference))
        node.rcm_world_point[1] = .01
        with self.assertRaisesRegex(ValueError, 'captured RCM changed'):
            node.step_rcm_reset(reference)
        node.kin.ik_along_axis.assert_not_called()

    def test_reset_step_uses_captured_depth_and_guards_the_ik_target(self):
        node = object.__new__(ControlNode)
        node.arm_mode, node.rcm_enabled = 'rcm', True
        node._arm_ready = Mock(return_value=True)
        node.rcm_ref_axis = np.array([0., 0., 1.])
        node.rcm_world_point = np.zeros(3)
        axis = np.array([.6, 0., .8])
        node.joint_positions = np.zeros(6)
        node._q_cmd = None
        node.dt, node.arm_linear_speed_m_s = .008, .01
        node._rcm_pose_is_valid = Mock(return_value=True)
        node.kin = Mock()
        node.kin.tube_axis_in_base.return_value = (axis, None, axis * .2)
        node.kin.rotate_about.return_value = axis
        node.kin.ik_along_axis.return_value = np.ones(6)
        node._send_servo = Mock(return_value=True)
        reference = node.capture_reset_reference()
        node.step_rcm_reset(reference)
        step = node.kin.rotate_about.call_args.args[2]
        self.assertAlmostEqual(step, min(np.deg2rad(4), .01 / .2) * .008)
        np.testing.assert_allclose(node.kin.ik_along_axis.call_args.args[0], axis * .2)
        guard = node._send_servo.call_args.kwargs['validate']
        node._rcm_pose_is_valid.return_value = False
        self.assertFalse(guard(np.ones(6)))
        self.assertAlmostEqual(node._rcm_pose_is_valid.call_args.args[1], .2)

    def test_model_look_roll_and_reset_respect_limits(self):
        node = object.__new__(ControlNode)
        node._model_bend = np.array([.1, 0.])
        node.flex_max_bend = .5
        node.flex_arc_len = .04
        node.flex_model_speed_deg_s = 30
        node.flex_base_yaw = np.pi - .001
        target = node.start_model_look((1., 0.))
        self.assertAlmostEqual(np.linalg.norm(target), node.flex_max_bend)
        self.assertFalse(node.model_look_reached(target))
        self.assertTrue(node.step_model_roll(1, .01))
        self.assertEqual(node.flex_base_yaw, np.pi)
        node.start_model_reset()
        self.assertFalse(node.step_model_reset(.01))
        node._model_bend[:] = 0
        node.flex_base_yaw = .001
        self.assertTrue(node.step_model_reset(.01))
        self.assertEqual(node.flex_base_yaw, 0.)

    def test_tracking_preflight_checks_calibration_capability_and_idle(self):
        flex = FlexControl(SimpleNamespace(status=SimpleNamespace(flags=0)), None)
        flex._rcm_ready = Mock(return_value=True)
        flex.ready = Mock(return_value=False)
        with self.assertRaisesRegex(ValueError, 'calibrated'):
            flex.check_tracking_ready(None, require_idle=False)
        flex.ready.return_value = True
        with self.assertRaisesRegex(ValueError, 'horizon'):
            flex.check_tracking_ready(None, require_idle=False)
        flex.status.flags = ipc.TRACK_HORIZON_SUPPORTED
        flex.stop_acknowledged = Mock(return_value=False)
        flex.check_tracking_ready(None, require_idle=False)
        with self.assertRaisesRegex(ValueError, 'idle'):
            flex.check_tracking_ready(None)


if __name__ == '__main__':
    unittest.main()
