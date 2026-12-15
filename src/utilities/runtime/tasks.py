"""Shared task state and execution on the existing control coordinator."""

import logging
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass

import numpy as np

from utilities.runtime.events import record_event
from flex_endo_robo.flex_endo import flex_ipc as ipc


TASK_NAMES = (
    'Stop', 'Go forward', 'Go backward', 'Zoom in', 'Zoom out',
    'Look up', 'Look down', 'Look left', 'Look right', 'Rotate left',
    'Rotate right', 'Bird-eye view', 'Reset', 'Clean lens', 'Spray water',
    'Spray air', 'Tracking',
)
LOOK_DIRECTIONS = {5: (0., -1.), 6: (0., 1.), 7: (-1., 0.), 8: (1., 0.)}
log = logging.getLogger('Tasks')
DASHBOARD_CONFIRM_TIMEOUT_S = 10.0
ARM_INTERRUPT_CONFIRM_TIMEOUT_S = 2.0
FLEX_STOP_CONFIRM_TIMEOUT_S = 1.0


class TaskState:
    """Short, independent lock so status readers never wait for robot communication.

    Mutations are also serialized by the server's control lock. Revisions prevent
    a delayed request from affecting a newer invocation.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._state = {'id': 0, 'name': TASK_NAMES[0], 'revision': 0,
                       'simulated': False, 'error': None, 'phase': 'idle',
                       'message': 'Manual controls available when devices are ready.', 'zoom': 1.}

    def snapshot(self):
        with self._lock:
            return dict(self._state)

    def select(self, task_id):
        if type(task_id) is not int or not 0 <= task_id <= 16:
            raise ValueError('Expected a task ID from 0 to 16.')
        with self._lock:
            self._state = {'id': task_id, 'name': TASK_NAMES[task_id],
                           'revision': self._state['revision'] + 1,
                           'simulated': False, 'error': None,
                           'phase': 'starting' if task_id else 'idle',
                           'message': 'Waiting for motion to stop.' if task_id else 'Manual controls available when devices are ready.',
                           'zoom': self._state['zoom']}
            return dict(self._state)

    def fail(self, message):
        with self._lock:
            self._state = {**self._state, 'error': message,
                           'phase': 'error', 'message': message,
                           'revision': self._state['revision'] + 1}
            return dict(self._state)

    def update(self, **fields):
        with self._lock:
            self._state = {**self._state, **fields}
            return dict(self._state)


class TaskExecutor:
    """Nonblocking task steps, serialized with manual control and INTERRUPT.

    The coordinator owns execution and its heartbeats. HTTP handlers only start
    a task after the previous motion has confirmed stopping. No browser timers
    or completion claims can unlock robot controls.
    """

    def __init__(self, server):
        self.server = server
        self.node = server.node
        self.active = None

    def cancel(self):
        self.active = None

    def _event(self, reason):
        state = self.server.tasks.snapshot()
        record_event(self.server.recorder, 'task', {**state, 'reason': reason})
        return state

    def _note(self, message, phase='running'):
        state = self.server.tasks.snapshot()
        if state['message'] != message or state['phase'] != phase:
            self.server.tasks.update(message=message, phase=phase)
            self._event(phase)
            (log.warning if phase == 'limited' else log.info)('TASK %s · %s', state['id'], message)

    def fail(self, message):
        self.active = None
        try:
            self.node.cmd_stop()
        finally:
            self.server.tasks.fail(message)
            self._event('execution failed')
            log.error('Task stopped: %s', message)

    def activate(self, task_id, revision):
        n, f = self.node, self.node.flex
        arm = self.server.relay is not None
        if task_id == 16 and not getattr(self.server.camera, 'vision_enabled', True):
            raise ValueError('Tracking requires SCOPE vision, which is disabled.')
        if task_id not in (3, 4) and arm:
            n.require_task_arm()
        if task_id in (1, 2, 11, 16) and not arm:
            raise ValueError('This task requires the UR5 connection.')
        if task_id not in (3, 4) and not arm and f is None:
            raise ValueError('Robot hardware is disabled in camera preview.')
        if task_id in (13, 14, 15, 16) and f is None:
            raise ValueError('This task requires the Flex hardware interface.')
        if task_id in LOOK_DIRECTIONS and arm and (n.arm_mode != 'rcm' or not n.rcm_enabled):
            raise ValueError('Enable UR5 RCM before starting a look task.')
        if task_id == 12 and arm:
            reference = n.capture_reset_reference()
        if f is not None and task_id not in (3, 4):
            issue = f.connection_issue()
            if issue:
                raise ValueError(issue)
        now = time.monotonic()
        a = self.active = {'id': task_id, 'revision': revision, 'started': now,
                           'last_at': now, 'deadline': now + 120., 'arm': arm,
                           'key': None, 'request': None, 'limited': False}
        accepted = True
        if task_id in (1, 2):
            a['key'] = 'arm_fwd' if task_id == 1 else 'arm_bwd'
            accepted = n.set_key(a['key'], True)
        elif task_id in LOOK_DIRECTIONS:
            if f is not None:
                accepted = f.start_look(LOOK_DIRECTIONS[task_id], n)
            else:
                a['target'] = n.start_model_look(LOOK_DIRECTIONS[task_id])
        elif task_id in (9, 10):
            if f is not None:
                a['key'] = 'flex_roll_minus' if task_id == 9 else 'flex_roll_plus'
                accepted = n.set_key(a['key'], True)
            else:
                n.pause_model_horizon()
        elif task_id == 11:
            accepted = n.cmd_bird_eye_view()
            a['request'] = f.pending[0] if f is not None and f.pending else None
        elif task_id == 12:
            if arm:
                a['reference'] = reference
            if f is not None:
                accepted = f.return_to_zero()
                a['request'] = f.pending[0] if f.pending else None
                if f.pending:
                    a['deadline'] = max(a['deadline'], f.pending[2] + 2.)
            if f is None and accepted:
                n.start_model_reset()
        elif task_id in (13, 14, 15):
            action = {13: ipc.CLEAN_LENS, 14: ipc.WATER_SPRAY, 15: ipc.GAS_SPRAY}[task_id]
            accepted = f.start_spray(action, n, timed=task_id != 13)
            a['request'] = f.spray[0]
            a['deadline'] = now + 20.
        elif task_id == 16:
            accepted = f.set_tracking(True, n)
        if not accepted:
            raise ValueError('Task command was refused. Check device readiness and diagnostics.')
        self._note(f'{TASK_NAMES[task_id]} active.')

    def _native_done(self, a):
        f = self.node.flex
        s = f.status
        if s.app != f.client.app or s.request != a['request']:
            return False
        if s.result in (ipc.REFUSED, ipc.CANCELED, ipc.LIMIT):
            raise ValueError(f'{TASK_NAMES[a["id"]]} {ipc.RESULTS[s.result]}.')
        return s.result == ipc.DONE and not s.moving and not s.spray_phase

    def _finish(self):
        task_id = self.active['id']
        self.active = None
        self.node.clear_model_slew()
        self.server.tasks.select(0)
        self._event('completed')
        log.info('TASK %s · %s completed; ready.', task_id, TASK_NAMES[task_id])

    def step_motion(self):
        """Run inside the coordinator's servo accounting, after its tick flag resets."""
        a = self.active
        if (a is None or a['id'] != 12 or not a['arm']
                or self.server.interrupting or self.server.stopping):
            return
        try:
            self.node.step_rcm_reset(a['reference'])
        except (ValueError, RuntimeError, OSError) as error:
            self.fail(str(error))

    def tick(self):
        a = self.active
        if a is None or self.server.interrupting or self.server.stopping:
            return
        state = self.server.tasks.snapshot()
        if state['id'] != a['id'] or state['revision'] != a['revision']:
            self.cancel()
            return
        try:
            self._step(a)
        except (ValueError, RuntimeError, OSError) as error:
            self.fail(str(error))

    def _step(self, a):
        n, f = self.node, self.node.flex
        task_id = a['id']
        now = time.monotonic()
        dt = max(0., min(n.dt * 2, now - a['last_at']))
        a['last_at'] = now
        if a['arm'] and task_id not in (3, 4):
            n.require_task_arm()
        if f is not None and task_id not in (3, 4):
            issue = f.connection_issue()
            if issue:
                raise ValueError(issue)
            if f.status.spray_error:
                raise ValueError(ipc.SPRAY_ERRORS.get(f.status.spray_error, 'Pump fault.'))
            if (task_id in (5, 6, 7, 8, 9, 10) and f.status.sequence == f.client.sequence
                    and f.status.result == ipc.REFUSED):
                raise ValueError('The Flex driver refused the task movement.')
        if task_id in (11, 12, 13, 14, 15) and now >= a['deadline']:
            raise ValueError('Task completion timed out. Motion stopped; use INTERRUPT.')
        if task_id in (3, 4):
            zoom = self.server.tasks.snapshot()['zoom']
            zoom = float(np.clip(zoom + (1 if task_id == 3 else -1) * .2 * dt, 1., 2.))
            self.server.tasks.update(zoom=zoom)
            if zoom == (2. if task_id == 3 else 1.):
                self._note('Zoom limit reached; holding.', 'limited')
        elif task_id in LOOK_DIRECTIONS:
            if f is not None:
                if f.task_direction is None or f.tracking is None:
                    raise ValueError(f.tracking_state or 'Directional look stopped.')
                message = f.tracking_state.replace('Tracking limited', 'Look limited')
                self._note(message, 'limited' if f.tracking_state.startswith('Tracking limited') else 'running')
            else:
                self._model_look(a, now)
        elif task_id in (9, 10):
            if f is not None:
                s = f.status
                sign = -1 if task_id == 9 else 1
                if (f.at_roll_edge(sign) or
                        a['key'] not in f.keys or
                        (s.result == ipc.LIMIT and s.sequence == f.client.sequence)):
                    n.set_key(a['key'], False)
                    a['limited'] = True
                    self._note('Roll edge reached; holding.', 'limited')
            elif n.step_model_roll(-1 if task_id == 9 else 1, dt):
                self._note('Roll edge reached; holding.', 'limited')
        elif task_id == 11:
            done = self._native_done(a) if f is not None else n.model_slew_complete()
            if done:
                self._finish()
        elif task_id == 12:
            if f is not None:
                f.hold_reset_zero()
            flex_done = self._native_done(a) if f is not None else n.step_model_reset(dt)
            arm_done = not a['arm'] or n.reset_settled(a['reference'])
            if arm_done and flex_done:
                if f is not None and a['arm']:
                    f.hold_reset_zero(n.joint_positions)
                self._finish()
        elif task_id in (13, 14, 15):
            if self._native_done(a):
                self._finish()
        elif task_id == 16:
            if f.tracking is None:
                raise ValueError(f.tracking_state or 'Tracking stopped.')
            self._note(f.tracking_state, 'limited' if f.tracking_state.startswith('Tracking limited') else 'running')
        if self.active is not None and a['key'] and not a['limited']:
            n.refresh_keys([a['key']])

    def _model_look(self, a, now):
        n = self.node
        if a['limited'] or not n.model_look_reached(a['target']):
            return
        n.clear_model_slew()
        if a['key'] is None:
            a['key'] = {5: 'arm_up', 6: 'arm_down', 7: 'arm_left', 8: 'arm_right'}[a['id']]
            if not n.set_key(a['key'], True):
                raise ValueError('UR5 look assistance unavailable.')
            a['last_joints'], a['progress_at'] = n.joint_positions.copy(), now
            self._note('Flex edge reached; looking with UR5.')
        elif float(np.max(np.abs(n.joint_positions - a['last_joints']))) > 1e-4:
            a['last_joints'], a['progress_at'] = n.joint_positions.copy(), now
        elif now - a['progress_at'] > 1.:
            n.stop_look_assistance(a['key'])
            a['limited'] = True
            self._note('Flex and UR5 cannot advance farther; holding.', 'limited')


@dataclass
class _TrackingRequest:
    category: int
    name: str
    previous: int | None
    prior_revision: int
    selection: int | None = None

    def prepare(self, server, canceled, on_waiting):
        with server.node.control_lock:
            if canceled():
                return
            server.node.flex.check_tracking_ready(server.node)
            self.selection = server.camera.select_category(
                self.category, expected_revision=self.prior_revision)['revision']
            task = server.tasks.update(message='Waiting for a fresh camera observation.')
            record_event(server.recorder, 'task', {**task, 'reason': 'waiting for camera'})
        if on_waiting is not None:
            on_waiting(self.name)
        # CameraFeed also checks the exact category and revision. Never wait
        # under the motion lock, so Stop can take precedence during inference.
        if server.camera.wait_for_observation(self.selection, self.category, cancelled=canceled) is None:
            raise ValueError('Task canceled while waiting for the camera.')

    def restore(self, camera):
        if self.selection is not None and self.previous != self.category:
            try:
                camera.select_category(self.previous, expected_revision=self.selection)
            except ValueError:
                log.info('Camera changed during tracking preparation. Keeping the newer selection.')


class TaskCoordinator:
    """Shared task entry for HTTP and voice; hardware acknowledgements precede activation."""

    def __init__(self, server):
        self.server = server
        self._settled = threading.Event()
        self._settled.set()
        self._stop_error = None

    def _task_event(self, task, reason):
        record_event(self.server.recorder, 'task', {**task, 'reason': reason})
        log.info('TASK %s · %s (%s)', task['id'], task['name'], reason)

    def _tracking_target(self, target):
        """Resolve the request under control_lock without mutating camera or task state."""
        s = self.server
        if not s.camera.vision_enabled:
            raise ValueError('Tracking requires SCOPE vision, which is disabled.')
        if s.relay is None or s.node.flex is None:
            raise ValueError('Tracking requires both the UR5 and Flex hardware.')
        if target is not None and s.tasks.snapshot()['id'] != 0:
            raise ValueError('Interrupt the current task before changing the tracking target.')
        s.node.flex.check_tracking_ready(s.node, require_idle=False)
        camera = s.camera.status()
        if camera.get('error') or camera.get('detection_error'):
            raise ValueError(camera.get('error') or camera['detection_error'])
        categories = s.camera.categories()
        category = camera['category']
        if target is not None:
            category = next((key for key, name in categories.items()
                             if name.casefold() == target.casefold()), None)
            if category is None:
                raise ValueError(f'The current detector cannot track {target!r}.')
        if category not in categories:
            raise ValueError('Select one YOLO category before tracking.')
        return _TrackingRequest(category, categories[category], camera['category'], camera['revision'])

    def _request_interrupt(self):
        node = self.server.node
        arm = node.cmd_interrupt(self.server.relay is not None)
        flex = node.flex.stop_request if node.flex_stop_delivered else None
        return arm, flex

    def _confirm_interrupt(self, arm_result, flex_request, *, idle=False):
        flex = self.wait_for_flex_stop(flex_request, idle=idle)
        arm_failure = None
        if arm_result is not None:
            try:
                arm_failure = arm_result.result(timeout=ARM_INTERRUPT_CONFIRM_TIMEOUT_S)
            except FutureTimeoutError:
                arm_failure = 'The UR5 did not confirm that motion stopped.'
        error = ' '.join(filter(None, [arm_failure,
            'Flex did not confirm that motion stopped.' if flex == 'unconfirmed' else None]))
        arm = 'disabled' if arm_result is None else 'unconfirmed' if arm_failure else 'confirmed'
        return error, arm, flex

    def select_scrub(self, index, target, revision, *, valid=None, expected_revision=None):
        """Reserve a dashboard or voice operation. Only the MQTT worker may publish it."""
        s = self.server
        with s.node.control_lock:
            task = s.tasks.snapshot()
            if valid is not None and not valid():
                return {'error': 'Voice command expired.'}, 409
            if expected_revision is not None and task['revision'] != expected_revision:
                return {'error': 'Task changed after the voice command started.'}, 409
            if (s.stopping or s.interrupting or task['id'] or task['error']
                    or (s.relay is not None and s.relay.freedrive_busy())):
                return {'error': 'Wait for local tasks, stopping and Freedrive to finish.'}, 409
            try:
                s.scrub.reserve(index, target, revision)
            except ValueError as error:
                return {'error': str(error)}, 400
            except RuntimeError as error:
                return {'error': str(error)}, 409
        return {'ok': True}, 202

    def _stop_scrub(self):
        scrub = getattr(self.server, 'scrub', None)
        if scrub is not None:
            # Never make local hardware acknowledgement depend on MQTT.
            try:
                scrub.request_stop()
            except Exception:
                log.exception('Scrub Nurse STOP unconfirmed. Continuing local stop.')

    def _withdraw_scrub(self):
        scrub = getattr(self.server, 'scrub', None)
        if scrub is not None:
            scrub.interrupt()

    def begin_session_stop(self):
        """Called under control_lock by the dashboard before its PolyScope Stop."""
        self.server.stopping = True
        self._stop_scrub()
        self.server.executor.cancel()
        self._settled.clear()

    def finish_session_stop(self):
        self._settled.set()

    def shutdown(self):
        """Quiesce control before joining workers. Never replace an in-flight stop."""
        s = self.server
        with s.node.control_lock:
            dashboard_stop = s.stopping
            pending = dashboard_stop or s.interrupting
            s.stopping = True
            self._withdraw_scrub()
            s.executor.cancel()
            if not pending:
                requests = self._request_interrupt()
        if pending:
            # Both acknowledgement paths have bounded waits of their own.
            timeout = (DASHBOARD_CONFIRM_TIMEOUT_S if dashboard_stop else ARM_INTERRUPT_CONFIRM_TIMEOUT_S)
            if not self._settled.wait(FLEX_STOP_CONFIRM_TIMEOUT_S + timeout + 1):
                raise RuntimeError('Timed out waiting for the pending stop during shutdown.')
            if not dashboard_stop and self._stop_error:
                raise RuntimeError(self._stop_error)
            return
        error, _, _ = self._confirm_interrupt(*requests)
        with s.node.control_lock:
            if error:
                self._task_event(s.tasks.fail(error), 'shutdown stop failed')
                raise RuntimeError(error)
            self._task_event(s.tasks.select(0), 'shutdown')

    def select(self, task_id=0, zoom=None, *, valid=None, expected_revision=None,
               target=None, on_waiting=None):
        s = self.server
        node = s.node
        tracking = None
        if type(task_id) is not int or not 0 <= task_id < len(TASK_NAMES):
            return {'error': 'Expected a task ID from 0 to 16.'}, 400
        with node.control_lock:
            if valid is not None and not valid():
                return {'error': 'Voice command expired.'}, 409
            if expected_revision is not None and s.tasks.snapshot()['revision'] != expected_revision:
                return {'error': 'Task changed after the voice command started.'}, 409
            if not task_id and not s.stopping:
                self._stop_scrub()
            if s.interrupting and not task_id and not s.stopping:
                # The first requester still owns the hardware acknowledgement.
                task = s.tasks.select(0)
                s.executor.cancel()
                self._task_event(task, 'interrupt requested')
                return {'ok': True, 'pending': True, 'task': task}, 202
            if s.stopping or s.interrupting:
                return {'error': 'A stop request is already in progress.'}, 409
            if task_id and s.relay is not None and s.relay.freedrive_busy() is True:
                return {'error': 'Exit Freedrive before starting a task.'}, 409
            if task_id == 16:
                try:
                    tracking = self._tracking_target(target)
                except ValueError as exc:
                    return {'error': str(exc)}, 409
            self._settled.clear()
            self._stop_error = None
            s.interrupting = True
            s.executor.cancel()
            revision = None
            if task_id:
                task = s.tasks.select(task_id)
                revision = task['revision']
                if zoom is not None:
                    s.tasks.update(zoom=float(zoom))
                self._task_event(s.tasks.snapshot(), 'selected')
            try:
                requests = self._request_interrupt()
            except (OSError, RuntimeError) as exc:
                self._stop_error = str(exc)
                self._task_event(s.tasks.fail(str(exc)), 'stop failed')
                s.interrupting = False
                self._settled.set()
                return {'ok': False, 'error': str(exc), 'task': s.tasks.snapshot()}, 503

        def canceled():
            return (s.stopping or s.tasks.snapshot()['revision'] != revision
                    or (valid is not None and not valid()))

        # Commit activation and release the transition lock atomically. A Stop
        # must never see "pending" after a task has already started moving.
        error = 'Interrupted while waiting for stop confirmation.'
        preparation_error = None
        try:
            try:
                error, arm, flex = self._confirm_interrupt(*requests, idle=bool(task_id))
            except (OSError, RuntimeError) as exc:
                error, arm, flex = str(exc), 'unconfirmed', 'unconfirmed'
            if not error and tracking is not None:
                preparation_error = 'Camera preparation did not complete.'
                try:
                    tracking.prepare(s, canceled, on_waiting)
                    preparation_error = None
                except (ValueError, RuntimeError, OSError) as exc:
                    preparation_error = str(exc)
        finally:
            with node.control_lock:
                try:
                    self._stop_error = error
                    if error:
                        self._task_event(s.tasks.fail(error), 'stop failed')
                    elif not task_id:
                        self._task_event(s.tasks.select(0), 'interrupted')
                    elif canceled():
                        error = 'Task canceled during preparation.'
                        if s.tasks.snapshot()['revision'] == revision:
                            self._task_event(s.tasks.select(0), 'canceled')
                    elif tracking is not None and (
                            preparation_error or s.camera.status()['revision'] != tracking.selection):
                        error = preparation_error or 'Camera changed while preparing tracking.'
                        self._task_event(s.tasks.fail(error), 'camera preparation failed')
                    else:
                        try:
                            s.executor.activate(task_id, revision)
                        except (ValueError, RuntimeError, OSError) as exc:
                            error = str(exc)
                            s.executor.fail(error)
                    if error and tracking is not None:
                        tracking.restore(s.camera)
                    state = s.tasks.snapshot()
                finally:
                    s.interrupting = False
                    self._settled.set()
        return {'ok': not bool(error), 'error': error, 'arm': arm, 'flex': flex,
                'task': state}, 503 if error else 200

    def wait_for_flex_stop(self, flex_request, *, idle=False):
        flex = self.server.node.flex
        if flex is None:
            return 'disabled'
        if flex_request is not None:
            deadline = time.monotonic() + FLEX_STOP_CONFIRM_TIMEOUT_S
            while time.monotonic() < deadline:
                with self.server.node.control_lock:
                    if (flex.stop_acknowledged(flex_request) and
                            (not idle or (flex.status.action == 0 and flex.stop_request is None))):
                        return 'confirmed'
                time.sleep(0.01)
        return 'unconfirmed'
