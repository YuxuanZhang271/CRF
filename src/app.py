#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Internal web app launched by Start-FlexControl.ps1."""
import argparse
import json
import logging
import math
import threading
import uuid
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from flex_endo_robo.control_node import (
    FLEX_MAX_BEND,
    MAX_RCM_CONE_DEG,
    MIN_RCM_CONE_DEG,
    ControlNode,
)
from flex_endo_robo.flex_endo.flex_control import MAX_FLEX_BEND_DEG, MIN_FLEX_BEND_DEG, FlexControl
from flex_endo_robo.flex_endo.flex_ipc import MIN_SPEED_DEG_S, SPEED_PRESETS_DEG_S, FlexClient
from flex_endo_robo.ur5_rtde_server import TCP_HOST, open_relay, serve_relay
from scope.camera import CameraFeed
from utilities.mqtt_broker.client import ScrubNurse
from utilities.scrub_stream.receiver import Receiver
from utilities.mqtt_broker.session import RemoteTasks, TOOLS
from utilities.scrub_stream.listener import EndpointListener
from utilities.runtime.events import record_event
from utilities.runtime.status import COMMAND_NAMES, Recorder, Status, app_state
from utilities.runtime.tasks import (
    ARM_INTERRUPT_CONFIRM_TIMEOUT_S, DASHBOARD_CONFIRM_TIMEOUT_S,
    TASK_NAMES, TaskCoordinator, TaskExecutor, TaskState,
)
from llm import LLMService
from utilities.recording.server import RecordingArchive, serve_recording
from utilities.runtime.diagnostics import DiagnosticLog, RunLog
from utilities.runtime.performance import PerformanceMonitor
from utilities.config import load_flex_endo_settings

log = logging.getLogger("WindowsApp")
STATIC_DIR = Path(__file__).resolve().parent / "utilities" / "ui"
STATIC_ROUTES = {
    "/static/distortion.js": ("distortion.js", "text/javascript; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/live": ("live.html", "text/html; charset=utf-8"),
    "/static/live.css": ("live.css", "text/css; charset=utf-8"),
    "/static/live.js": ("live.js", "text/javascript; charset=utf-8"),
    "/static/stage.js": ("stage.js", "text/javascript; charset=utf-8"),
    "/static/status.js": ("status.js", "text/javascript; charset=utf-8"),
    "/static/performance.js": ("performance.js", "text/javascript; charset=utf-8"),
    "/static/performance.css": ("performance.css", "text/css; charset=utf-8"),
    "/static/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/static/platform.css": ("platform.css", "text/css; charset=utf-8"),
    "/static/fonts/lexend-latin.woff2": ("fonts/lexend-latin.woff2", "font/woff2"),
    "/static/fonts/libre-baskerville-latin.woff2": ("fonts/libre-baskerville-latin.woff2", "font/woff2"),
    "/static/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/static/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/static/keyboard.js": ("keyboard.js", "text/javascript; charset=utf-8"),
    "/static/llm.js": ("llm.js", "text/javascript; charset=utf-8"),
    "/imgs/ABML_logo.png": (Path(__file__).resolve().parents[1] / "imgs" / "ABML_logo.png", "image/png"),
}


def angle_limit(body, minimum, maximum, name):
    degrees = body.get('degrees')
    if type(degrees) not in (int, float) or not minimum <= degrees <= maximum or degrees != int(degrees):
        raise ValueError(f'{name} must be a whole number from {minimum}° to {maximum}°.')
    return int(degrees)



def parse_flex_speed_limit(body):
    speed = body.get('speed')
    if type(speed) in (int, float):
        try:
            if math.isfinite(speed) and speed >= MIN_SPEED_DEG_S:
                return float(speed)
        except OverflowError:
            pass
    raise ValueError('Enter a finite FlexEndo speed of at least 0.1°/s.')


class _Handler(BaseHTTPRequestHandler):
    timeout = 2.0

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        if getattr(self, '_audit', None) is not None:
            record_event(self.server.recorder, 'command_result', {
                **self._audit, 'http_status': code, 'response': obj,
            })
        self._send(code, 'application/json', json.dumps(obj).encode('utf-8'))

    def do_GET(self):
        url = urlsplit(self.path)
        archive = getattr(self.server, 'archive', None)
        if archive is not None and serve_recording(self, url, archive):
            return
        asset = STATIC_ROUTES.get(url.path)
        if asset is not None:
            filename, content_type = asset
            self._send(200, content_type, (STATIC_DIR / filename).read_bytes())
        elif url.path == '/api/scrub-nurse/streams':
            self._json(self.server.streams.snapshot())
        elif url.path in ('/api/scrub-nurse/rgb', '/api/scrub-nurse/depth'):
            stamp = parse_qs(url.query).get('stamp', [None])[0]
            image = self.server.streams.image(url.path.rsplit('/', 1)[1], stamp)
            self._send(200 if image else 404, 'image/jpeg', image or b'')
        elif url.path == '/api/state':
            try:
                state = app_state(self.server)
            except TimeoutError as error:
                return self._json({'error': str(error)}, 503)
            self._json({**state, 'scrub_nurse': self.server.scrub.snapshot()})
        elif url.path == '/api/performance':
            monitor = getattr(self.server, 'performance', None)
            sample = monitor.snapshot() if monitor else {
                'status': 'unavailable', 'sampled_at': None, 'error': 'Performance monitor unavailable.'}
            self._json({**sample, 'mqtt_latency': self.server.scrub.latency()})
        elif url.path == '/api/llm/microphones':
            if getattr(self.server, 'llm', None) is None:
                return self._json({'error': 'Voice service disabled.'}, 503)
            from llm.microphones import inputs
            try:
                self._json({'devices': inputs()})
            except Exception as error:
                self._json({'error': str(error)}, 503)
        elif url.path == '/api/recording':
            self._json(self.server.recorder.status())
        elif url.path in ('/api/llm', '/api/diagnostics'):
            try:
                after = int(parse_qs(url.query).get('after', ['0'])[0])
                if after < 0:
                    raise ValueError()
            except ValueError:
                return self._json({'error': 'Expected a nonnegative event cursor.'}, 400)
            if url.path == '/api/diagnostics':
                diagnostics = getattr(self.server, 'diagnostics', None)
                return self._json(diagnostics.snapshot(after) if diagnostics else {'sequence': 0, 'messages': []})
            service = getattr(self.server, 'llm', None)
            self._json(service.snapshot(after) if service else {
                'enabled': False, 'disabled': True, 'phase': 'disabled',
                'reason': 'ASR+LLM disabled by launch option.',
                'sequence': 0, 'events': []})
        elif url.path == '/api/config':
            camera = self.server.camera.status()
            self._json({
                'tasks': [{'id': i, 'label': TASK_NAMES[i]} for i in (12, *range(1, 12), 13, 14, 15, 16)],
                'scrub_tools': TOOLS,
                'categories': camera.get('categories', []) if camera.get('scope_enabled', True) else [],
            })
        elif url.path == '/api/camera/state':
            task = self.server.tasks.snapshot()
            self._json({**self.server.camera.status(), 'zoom': task['zoom'],
                        'correction_locked': (task['id'] == 16 or self.server.stopping
                                              or self.server.interrupting)})
        elif url.path == '/api/camera/stream':
            try:
                query = parse_qs(url.query)
                revision = int(query.get('revision', [''])[0])
            except ValueError:
                return self._json({'error': 'Expected a camera revision'}, 400)
            self._stream_camera(revision, semseg=query.get('semseg') != ['0'])
        else:
            self._send(404, 'text/plain', b'not found')

    def _stream_camera(self, revision, *, semseg=True):
        state = self.server.camera.status()
        if revision != state['revision'] or not state['ready']:
            return self._json({'error': 'Camera frame unavailable'}, 503)
        self.send_response(200)
        self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            for jpeg in self.server.camera.frames(revision, semseg=semseg):
                header = f'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n'
                self.wfile.write(header.encode('ascii') + jpeg + b'\r\n')
        except OSError:
            pass

    def do_POST(self):
        try:
            n = int(self.headers.get('Content-Length') or 0)
            maximum = 16384 if self.path == '/api/recording/console' else 4096
            if not 0 <= n <= maximum:
                raise ValueError("Invalid Content-Length")
            if n and self.headers.get_content_type() != 'application/json':
                raise ValueError("Expected application/json")
            body = json.loads(self.rfile.read(n).decode('utf-8')) if n else {}
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object")
        except (ValueError, TimeoutError) as error:
            return self._json({'error': str(error)}, 400)

        origin = self.headers.get('Origin')
        if origin is not None and origin != f"http://{self.headers.get('Host')}":
            return self._json({'error': 'Request must come from the control panel'}, 403)

        if self.path == '/api/scrub-nurse/task':
            self._audit_command(body)
            if set(body) != {'index', 'target', 'revision'}:
                return self._json({'error': 'Expected index, target and revision.'}, 400)
            response, code = self.server.coordinator.select_scrub(
                body['index'], body['target'], body['revision'])
            return self._json(response, code)

        if self.path in ('/api/llm/listen', '/api/llm/microphones'):
            self._audit_command(body)
            service = getattr(self.server, 'llm', None)
            if service is None:
                return self._json({'error': 'ASR+LLM is disabled by the launch option.'}, 503)
            try:
                if self.path == '/api/llm/microphones':
                    return self._json(service.set_microphones(body.get('primary'), body.get('reference'), body.get('dual')))
                return self._json(service.set_enabled(body.get('enabled')))
            except (ValueError, RuntimeError) as error:
                return self._json({'error': str(error)}, 409)

        if self.path in ('/api/recording/start', '/api/recording/stop'):
            # Serialize recording changes with task entry, including direct API calls.
            with self.server.node.control_lock:
                if self._task_locked():
                    return self._json({'error': 'This control requires Task 0.'}, 409)
                return self._recording_command(body)
        if self.path == '/api/recording/console':
            if (not all(isinstance(body.get(key), str) for key in ('source', 'message', 'level'))
                    or len(body['message']) > 3000):
                return self._json({'error': 'Expected a console source, message and level.'}, 400)
            record_event(self.server.recorder, 'console', {**body, 'origin': 'dashboard'})
            level = {'error': logging.ERROR, 'warning': logging.WARNING}.get(body['level'], logging.INFO)
            log.log(level, '[%s] %s', body['source'][:80], body['message'],
                    extra={'from_dashboard': True})
            return self._json({'ok': True})

        self._control_command(body)

    def _task_locked(self):
        task = self.server.tasks.snapshot()
        return (task['id'] != 0 or bool(task['error']) or self.server.interrupting
                or self.server.stopping)

    def _recording_command(self, body):
        if self.path == '/api/recording/start':
            if self.server.stopping:
                return self._json({'error': 'Control session is stopping.'}, 409)
            try:
                return self._json({'ok': True, **self.server.recorder.start()})
            except (OSError, RuntimeError, ValueError) as error:
                return self._json({'error': str(error)}, 503)
        if self.path == '/api/recording/stop':
            if body.get('confirmed') is not True:
                return self._json({'error': 'Confirm before stopping the recording.'}, 400)
            try:
                state = self.server.recorder.stop()
                return self._json({'ok': state['error'] is None, **state})
            except RuntimeError as error:
                return self._json({'error': str(error)}, 503)

    def _audit_command(self, body):
        if getattr(self.server, 'recorder', None) is not None:
            self._audit = {'id': uuid.uuid4().hex, 'path': self.path,
                           'command': COMMAND_NAMES.get(self.path, self.path), 'body': body}
            if self.path == '/api/flex/calibrate':
                try:
                    self._audit['pose_at_request'] = app_state(self.server)
                except TimeoutError as error:
                    self._audit['pose_at_request'] = {'error': str(error)}
            record_event(self.server.recorder, 'command', self._audit)

    def _control_command(self, body):
        if self.path == '/api/freedrive/heartbeat':
            lease = body.get('lease')
            if not isinstance(lease, str) or not 1 <= len(lease) <= 100:
                return self._json({'error': 'Expected a Freedrive lease.'}, 400)
            relay = self.server.relay
            accepted = relay is not None and relay.refresh_freedrive(lease)
            return self._json({'ok': accepted}, 200 if accepted else 409)
        self._audit_command(body)

        if self.path == '/api/cmd/freedrive':
            return self._freedrive_command(body)

        if self.path == '/api/camera/zoom':
            zoom = body.get('zoom')
            if type(zoom) not in (int, float) or not 1 <= zoom <= 2:
                return self._json({'error': 'Expected a zoom ratio from 1 to 2.'}, 400)
            with self.server.node.control_lock:
                task = self.server.tasks.snapshot()
                if (type(body.get('revision')) is not int or body['revision'] != task['revision']
                        or task['id'] in (3, 4) or self.server.stopping or self.server.interrupting):
                    return self._json({'error': 'Zoom ownership changed; wait for current task state.'}, 409)
                self.server.tasks.update(zoom=float(zoom))
            return self._json({'ok': True, 'zoom': float(zoom)})

        if self.path in ('/api/camera/category', '/api/camera/mode', '/api/camera/flow', '/api/camera/undistort'):
            switching = self.path == '/api/camera/mode'
            flow_change = self.path == '/api/camera/flow'
            correction_change = self.path == '/api/camera/undistort'
            if correction_change and type(body.get('revision')) is not int:
                return self._json({'error': 'Expected an integer camera revision.'}, 400)
            if self.path == '/api/camera/category' and 'category' not in body:
                return self._json({'error': 'Expected a category ID or null'}, 400)
            if (flow_change or correction_change) and type(body.get('enabled')) is not bool:
                return self._json({'error': 'Expected enabled to be true or false.'}, 400)
            try:
                with self.server.node.control_lock:
                    if self.server.tasks.snapshot()['id'] == 16:
                        return self._json({'error': 'Use INTERRUPT before changing camera settings during tracking.'}, 409)
                    if self.server.stopping or self.server.interrupting:
                        return self._json({'error': 'Wait for stopping to finish before changing camera perception settings.'}, 409)
                    prior = self.server.camera.status()['revision']
                    if 'revision' in body and (type(body['revision']) is not int or body['revision'] != prior):
                        return self._json({'error': 'Camera selection changed. Retry with the current state.'}, 409)
                    if correction_change:
                        state = self.server.camera.select_undistort(body['enabled'])
                    elif flow_change:
                        state = self.server.camera.select_flow(body['enabled'])
                    elif switching:
                        state = self.server.camera.select_mode(body.get('mode'))
                    else:
                        state = self.server.camera.select_category(body['category'])
                    if (not flow_change and self.server.node.flex
                            and self.server.node.flex.task_direction is None
                            and state['revision'] != prior):
                        self.server.node.stop_camera_tracking()
            except ValueError as error:
                return self._json({'error': str(error)}, 400)
            return self._json(state)

        if self.path == '/api/cmd/interrupt':
            return self._interrupt_motion()
        if self.path == '/api/task':
            task_id = body.get('id')
            if type(task_id) is not int or not 0 <= task_id <= 16:
                return self._json({'error': 'Expected a task ID from 0 to 16.'}, 400)
            zoom = body.get('zoom')
            if zoom is not None and (type(zoom) not in (int, float) or not 1 <= zoom <= 2):
                return self._json({'error': 'Expected a zoom ratio from 1 to 2.'}, 400)
            return self._interrupt_motion(task_id, zoom)
        if self.path == '/api/task/complete':
            return self._json({'error': 'Tasks complete from device feedback. Use INTERRUPT to cancel.'}, 409)
        if self.path == '/api/flex/tracking':
            if type(body.get('enabled')) is not bool:
                return self._json({'error': 'Expected a boolean enabled value.'}, 400)
            return self._interrupt_motion(16 if body['enabled'] else 0)

        # A release may always clean up ownership; heartbeats cannot revive a held key.
        release = self.path == '/api/key' and body.get('down') is False
        if self.path == '/api/cmd/stop':
            return self._stop_session()
        with self.server.node.control_lock:
            if self._task_locked() and not release:
                return self._json({'error': 'This control requires Task 0. Use INTERRUPT.'}, 409)

        if self.server.relay is None and self.server.node.flex is None:
            return self._json({'error': 'Robot controls are disabled in camera preview.'}, 503)

        with self.server.node.control_lock:
            if self._task_locked() and not release:
                return self._json({'error': 'This control requires Task 0. Use INTERRUPT.'}, 409)
            if self.server.stopping:
                return self._json({'error': 'Control session is stopping.'}, 503)
            if self.server.interrupting and not release:
                return self._json({'error': 'Waiting for motion to stop.'}, 409)
            try:
                accepted = self._dispatch(body)
            except ValueError as error:
                return self._json({'error': str(error)}, 400)
            except KeyError:
                return self._json({'error': 'Unknown endpoint'}, 404)
        if accepted is False:
            if self.path == '/api/cmd/reset':
                return self._json({'error': 'The UR5 relay did not receive RESET.'}, 409)
            return self._json({'error': 'Command unavailable. Check the current mode and diagnostics.'}, 409)
        self._json({'ok': True})

    def _freedrive_command(self, body):
        enabled, lease = body.get('enabled'), body.get('lease')
        if type(enabled) is not bool or (enabled and (
                not isinstance(lease, str) or not 1 <= len(lease) <= 100)):
            return self._json({'error': 'Expected enabled (boolean) and a Freedrive lease for entry.'}, 400)
        node, relay = self.server.node, self.server.relay
        with node.control_lock:
            if relay is None:
                return self._json({'error': 'The UR5 is disabled for this session.'}, 503)
            if enabled and self._task_locked():
                return self._json({'error': 'Freedrive requires TASK 0. Use INTERRUPT.'}, 409)
            if self.server.stopping or self.server.interrupting:
                return self._json({'error': 'Waiting for motion to stop.'}, 409)
            if enabled:
                flex = node.flex
                if (not node._arm_ready() or node._arm_moving is not False
                        or any(node._key_state.values()) or node._teleop_servo_active
                        or node.pull_out_active or (flex and (
                            not flex.ready(calibrated=False) or flex.status.moving
                            or flex.snapshot()['busy'] or flex.tracking or flex.spray_busy))):
                    return self._json({'error': 'Stop motion and release the controls before entering Freedrive.'}, 409)
            try:
                result = relay.request_freedrive(enabled, lease)
            except ValueError as error:
                return self._json({'error': str(error)}, 409)
            if enabled:
                node.prepare_freedrive()
        try:
            failure = result.result(timeout=ARM_INTERRUPT_CONFIRM_TIMEOUT_S)
        except FutureTimeoutError:
            relay.submit('stop')
            return self._json({'error': 'The UR5 did not confirm the Freedrive change. Stop requested.'}, 504)
        return self._json({'ok': not bool(failure), 'error': failure}, 503 if failure else 200)

    def _interrupt_motion(self, task_id=0, zoom=None):
        body, code = self.server.coordinator.select(task_id, zoom)
        self._json(body, code)

    def _stop_session(self):
        node = self.server.node
        with node.control_lock:
            if self._task_locked():
                return self._json({'error': 'This control requires Task 0. Use INTERRUPT.'}, 409)
            if self.server.stopping:
                return self._json({'error': 'Control session is already stopping.'}, 503)
            self.server.coordinator.begin_session_stop()
            try:
                node.cancel_motion()
                flex_request = (node.flex.stop_request
                                if node.flex is not None and node.flex_stop_delivered else None)
            except (OSError, RuntimeError):
                log.exception('Could not send Flex stop. Continuing with UR5 shutdown.')
                flex_request = None
        try:
            self._confirm_stop(flex_request)
        finally:
            self.server.coordinator.finish_session_stop()
            self.server.shutdown()

    def _confirm_stop(self, flex_request):
        relay = self.server.relay
        try:
            result = relay.submit('estop') if relay is not None else None
        except (RuntimeError, OSError) as error:
            flex_state = self.server.coordinator.wait_for_flex_stop(flex_request)
            return self._json({'error': str(error), 'arm': 'unconfirmed', 'flex': flex_state,
                               'flex_stop_sent': flex_request is not None}, 503)
        flex_state = self.server.coordinator.wait_for_flex_stop(flex_request)
        flex_stopped = flex_state != 'unconfirmed'
        if result is None:
            return self._json({'ok': True, 'arm': 'disabled', 'flex': flex_state} if flex_stopped else
                              {'error': 'Flex did not confirm Stop.', 'arm': 'disabled', 'flex': flex_state},
                              200 if flex_stopped else 503)
        try:
            failure = result.result(timeout=DASHBOARD_CONFIRM_TIMEOUT_S)
        except FutureTimeoutError:
            return self._json({'error': 'PolyScope did not confirm Dashboard Stop before the timeout.',
                               'flex': flex_state}, 504)
        if failure:
            return self._json({'error': failure, 'flex': flex_state}, 502)
        if not flex_stopped:
            return self._json({'error': 'PolyScope stopped. Flex did not confirm Stop.'}, 503)
        self._json({'ok': True, 'arm': 'confirmed', 'flex': flex_state})

    def _dispatch(self, body):
        node = self.server.node
        flex = node.flex
        release = self.path == '/api/key' and body.get('down') is False
        if (self.server.relay is not None and self.server.relay.freedrive_busy() is True
                and not release):
            raise ValueError('Exit Freedrive before moving or changing robot settings.')
        if self.path == '/api/cmd/clean_lens':
            if flex is None:
                raise ValueError('The Flex hardware interface is disabled.')
            return flex.clean_lens(node)
        if flex is not None and flex.spray_busy and not (
                self.path == '/api/key/heartbeat' or
                (self.path == '/api/key' and body.get('down') is False)):
            raise ValueError('Release the spray control or cancel CLEAN LENS before moving or changing settings.')
        if self.path in ('/api/speed/arm/linear', '/api/limits/arm'):
            if self.server.relay is None:
                raise ValueError('The arm is disabled for this session.')
            if self.path == '/api/limits/arm' and 'degrees' in body:
                degrees = angle_limit(body, MIN_RCM_CONE_DEG, MAX_RCM_CONE_DEG, 'RCM tip limit')
                if 'speed' in body and body['speed'] is None:
                    raise ValueError('Choose a UR5 speed preset.')
                return node.set_rcm_cone_limit(degrees, speed=body.get('speed'), relay=self.server.relay)
            if (any(node._key_state.values()) or node.pull_out_active
                    or (flex and flex.tracking)):
                raise ValueError('Finish the current motion and release the controls before changing speed.')
            return self.server.relay.set_speed_limit(body.get('speed'))
        if self.path == '/api/speed/flex':
            speed = parse_flex_speed_limit(body)
            return flex.set_speed_limit(speed) if flex else node.set_model_flex_speed(speed)
        if self.path == '/api/limits/flex':
            speed = parse_flex_speed_limit(body) if 'speed' in body else None
            if speed is not None and speed not in SPEED_PRESETS_DEG_S:
                raise ValueError('Choose a FlexEndo speed preset.')
            if speed is not None and 'degrees' not in body:
                return flex.set_speed_limit(speed) if flex else node.set_model_flex_speed(speed)
            maximum = MAX_FLEX_BEND_DEG if flex else round(math.degrees(FLEX_MAX_BEND))
            degrees = angle_limit(body, MIN_FLEX_BEND_DEG, maximum, 'Flex bend limit')
            return flex.set_bend_limit(degrees, speed=speed) if flex else node.set_model_bend_limit(degrees, speed=speed)
        if flex is not None and (
                self.path in ('/api/cmd/bird_eye', '/api/cmd/pull_out', '/api/flex/calibrate',
                              '/api/flex/return_zero', '/api/flex/confirm_pull_out')
                or (self.path == '/api/flex/tracking' and body.get('enabled') is True)
                or (self.path == '/api/key' and body.get('down') is True and
                    isinstance(body.get('key'), str) and body['key'].startswith('flex_'))):
            issue = flex.connection_issue()
            if issue:
                raise ValueError(issue)
        if self.path.startswith('/api/flex/'):
            if node.flex is None:
                raise ValueError("The Flex hardware interface is disabled.")
            if self.path == '/api/flex/calibrate':
                degrees = (angle_limit(body, MIN_FLEX_BEND_DEG, MAX_FLEX_BEND_DEG, 'Flex bend limit')
                           if 'degrees' in body else None)
                return node.flex.calibrate(degrees)
            if self.path == '/api/flex/return_zero':
                return node.flex.return_to_zero()
            if self.path == '/api/flex/recheck_startup':
                return node.flex.recheck_startup_inputs()
            if self.path == '/api/flex/confirm_pull_out':
                return node.flex.confirm_pull_out(node)
        if self.path == '/api/key':
            key, down = body.get('key'), body.get('down')
            if not isinstance(key, str) or type(down) is not bool:
                raise ValueError("Expected a key name and a boolean down value")
            return node.set_key(key, down)
        if self.path == '/api/key/heartbeat':
            held = body.get('held')
            if not isinstance(held, list) or not all(isinstance(key, str) for key in held):
                raise ValueError("Expected a list of held keys")
            return node.refresh_keys(held)
        if self.path == '/api/cmd/pull_out':
            return node.cmd_pull_out()
        commands = {
            '/api/mode/arm': node.toggle_arm_mode,
            '/api/cmd/reset': node.cmd_reset,
            '/api/cmd/bird_eye': node.cmd_bird_eye_view,
        }
        return commands[self.path]()

    def log_message(self, *args):
        pass


def main():
    logging.basicConfig(level=logging.INFO,
                        format='[Windows] %(asctime)s - %(message)s')
    with RunLog(Path(__file__).resolve().parents[1] / 'logs') as run_log:
        log.info('Run warnings/errors log: %s', run_log.path)
        try:
            return _run_app()
        except KeyboardInterrupt:
            return 0
        except Exception:
            log.exception('Windows app failed')
            return 1


def _start_scrub_control(srv, args, resources):
    if args.mqtt_manage_broker:
        srv.scrub = ScrubNurse(args.mqtt_broker_host, args.mqtt_broker_port,
                               args.mqtt_heartbeat_interval_s,
                               allow_anonymous=args.mqtt_allow_anonymous).start()
        resources.callback(srv.scrub.close)
    else:
        srv.scrub = RemoteTasks(args.mqtt_heartbeat_interval_s)
        srv.scrub.link('Disabled', 'External broker discovery only. Remote controls unavailable.')


def _start_scrub_streams(srv, args, resources):
    srv.streams = Receiver(args.stream_host, args.stream_port, srv.recorder).start()
    resources.callback(srv.streams.close)
    if srv.streams.auto:
        if args.mqtt_manage_broker:
            srv.scrub.streams = srv.streams
        else:
            listener = EndpointListener(srv.streams, args.mqtt_broker_host, args.mqtt_broker_port)
            resources.callback(listener.start().close)


def _run_app():

    settings = load_flex_endo_settings()
    ap = argparse.ArgumentParser(description='Internal web app; launch through Start-FlexControl.ps1.')
    ap.add_argument('--no-flex-endo', action='store_true',
                    help='Do not connect to either FlexEndo or UR5 hardware')
    ap.add_argument('--no-llm', action='store_true',
                    help='Do not start speech recognition or the language model')
    ap.add_argument('--no-scope', '--NoSCOPE', dest='no_scope', action='store_true',
                    help='Keep camera preview but disable computer-vision inference')
    ap.set_defaults(**settings.app_defaults())
    args = ap.parse_args()
    if not -180.0 <= args.camera_roll_offset_deg <= 180.0:
        ap.error('--camera-roll-offset-deg must be between -180 and 180')

    try:
        with ExitStack() as resources:
            srv = resources.enter_context(ThreadingHTTPServer((args.host_web, args.port_web), _Handler))
            srv.diagnostics = DiagnosticLog().start()
            resources.callback(srv.diagnostics.close)
            _start_scrub_control(srv, args, resources)
            srv.performance = PerformanceMonitor().start()
            resources.callback(srv.performance.close)
            srv.stopping = False
            srv.interrupting = False
            srv.tasks = TaskState()
            srv.archive = RecordingArchive(args.recordings_dir)
            srv.relay = None
            relay_port = args.relay_port
            if not args.no_flex_endo:
                relay_server, srv.relay = resources.enter_context(open_relay(
                    args.robot_ip, TCP_HOST, relay_port, urdf_path=args.urdf,
                    rcm_point_local=args.rcm_local, tip_local=args.tip_local))
                relay_port = relay_server.getsockname()[1]
            srv.camera = resources.enter_context(CameraFeed(args.camera_index, args.model,
                surgical_model=args.surgical_model, temporal_model=args.temporal_model,
                stage_tips=args.stage_tips, vision_enabled=not args.no_scope,
                capture_width=args.camera_width, capture_height=args.camera_height,
                capture_fps=args.camera_fps, capture_fourcc=args.camera_fourcc,
                calibration_path=args.camera_intrinsics_path))
            flex = (None if args.no_flex_endo else
                    FlexControl(FlexClient(), srv.camera,
                                camera_roll_offset_deg=args.camera_roll_offset_deg))
            srv.node = ControlNode(
                relay_host=TCP_HOST,
                relay_port=relay_port,
                urdf_path=args.urdf,
                rcm_point_local=args.rcm_local,
                tip_local=args.tip_local,
                jog_speed_scale=args.jog_speed_scale,
                flex=flex,
            )
            srv.recorder = Recorder(Status(srv, vars(args)), args.recordings_dir,
                                    segment_seconds=args.recording_segment_seconds,
                                    state_hz=args.recording_state_hz,
                                    mqtt_source=srv.scrub if args.mqtt_manage_broker else None)
            srv.executor = TaskExecutor(srv)
            srv.coordinator = TaskCoordinator(srv)
            srv.node.task_executor = srv.executor
            srv.camera.recorder = srv.recorder
            srv.scrub.recorder = srv.recorder
            resources.callback(srv.recorder.close)
            _start_scrub_streams(srv, args, resources)
            if srv.relay is not None:
                relay_shutdown = threading.Event()
                relay_thread = threading.Thread(
                    name='rtde-relay', target=serve_relay,
                    args=(relay_server, srv.relay, relay_shutdown),
                )
                relay_thread.start()
                resources.callback(relay_thread.join)
                resources.callback(relay_shutdown.set)
            srv.llm = None
            if not args.no_llm:
                srv.llm = LLMService(srv, args.llm_config, args.microphone,
                                     dual_mic=args.dual_mic, reference_microphone=args.reference_microphone)
                resources.callback(srv.llm.close)
            # ExitStack runs in reverse. Keep control feedback alive through the
            # stop acknowledgement, then stop the node before joining speech.
            resources.callback(srv.node.stop)
            srv.node.start(connect_arm=srv.relay is not None)
            resources.callback(srv.coordinator.shutdown)
            if srv.llm is not None:
                srv.llm.start()
            log.info("Web panel: http://%s:%d", args.host_web, srv.server_port)
            try:
                srv.serve_forever()
            finally:
                log.info("Shutting down...")
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, OverflowError) as error:
        log.exception("Windows app failed: %s", error)
        return 1
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
