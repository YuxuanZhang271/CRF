"""One persistent recognizer on an owned asyncio thread, with bounded event history."""

import asyncio
from collections import deque
from contextlib import aclosing
import copy
import json
import logging
from pathlib import Path
import threading
import time
import traceback

from utilities.runtime.events import record_event

from . import microphones
from .mapping import scrub_task, task_for
from .fast_stop import has_stop_word

DEFAULT_CONFIG = Path(__file__).with_name('settings.json')
log = logging.getLogger('LLM')


def describe_event(event):
    """Use the same full diagnostic text in the terminal and browser event feed."""
    kind = event['type']
    level = 'info'
    text = None
    if kind == 'models.loading':
        text = 'Loading cached speech and command models.'
    elif kind == 'models.ready':
        info = event.get('info', {})
        asr, command = info.get('asr') or {}, info.get('command') or {}
        text = f"Models ready. ASR: {asr.get('device', 'ready')}; LLM: {command.get('device', 'ready')}."
        if info.get('startup_seconds') is not None:
            text += f"\nTotal startup: {info['startup_seconds']:.1f}s; resource resolution/verification: {info.get('resource_seconds', 0):.1f}s."
        for name, backend in (('ASR', asr), ('LLM', command)):
            if backend.get('startup_seconds') is not None:
                text += f"\n{name} startup: {backend['startup_seconds']:.1f}s ({backend.get('num_workers', 'default')} loading workers)."
            if backend.get('log_path'):
                text += f"\n{name} worker log: {backend['log_path']}"
    elif kind == 'listen.changed':
        text = 'Task triggering enabled.' if event['enabled'] else 'Task triggering disabled; recognition remains active.'
    elif kind == 'session.started':
        text = 'Microphone recognition active.'
        if event.get('archive'):
            text += f"\nRecognition archive: {event['archive']['directory']}"
    elif kind == 'transcript.final':
        text = f"Segment {event.get('segment_id')}: {ascii(event.get('text', ''))}"
    elif kind in ('command.final', 'command.feedback'):
        # Acoustic command.final is an SDK detection, not a host task decision.
        # The labeled stop_detected/fast_stop events report its actual outcome.
        if event.get('source') == 'acoustic_stop':
            return None, level
        text = f"LLM result · Segment {event.get('segment_id')}: {event.get('status', 'Result')} {json.dumps(event.get('slots', {}), ensure_ascii=True)}"
        if event.get('question'):
            text += '\n' + event['question']
    elif kind == 'command.dispatch':
        result = event.get('result', {})
        text = f"Task {event.get('task_id')}: {result.get('error') or 'accepted'}"
        if event.get('remote'):
            text = f"Scrub Nurse Task {event['task_id']} · {result.get('error') or 'queued'}"
        if event.get('stop_path'):
            text = f"{event['stop_path'].upper()} Stop · {text}"
        if not result.get('ok'):
            level = 'warning'
    elif kind == 'command.stop_detected':
        text = f"{event['stop_path'].upper()} Stop detected."
    elif kind == 'command.fast_stop':
        text = f"Segment {event.get('segment_id')}: Stop accepted via {event.get('stop_path', 'text')}; requesting Task 0 and invalidating older voice commands."
    elif kind == 'command.waiting':
        text = event['message']
    elif kind == 'command.suppressed':
        text = f"Segment {event.get('segment_id')}: {event.get('message', 'task triggering disabled for this utterance.')}"
    elif kind == 'command.rejected' or kind.endswith('.error'):
        level = 'warning' if kind == 'command.rejected' else 'error'
        text = event.get('message', kind)
        for key, label in (('input_text_repr', 'Input'), ('worker_log_path', 'Worker log'),
                           ('traceback', 'Traceback')):
            if event.get(key):
                text += f"\n{label}: {event[key]}"
    return text, level


class LLMService:
    def __init__(self, server, config=DEFAULT_CONFIG, device=None, factory=None, *,
                 dual_mic=False, reference_microphone=None):
        self.server, self.config, self.device = server, Path(config), device
        self.coordinator = getattr(server, 'coordinator', None)
        if self.coordinator is None:
            from utilities.runtime.tasks import TaskCoordinator
            self.coordinator = TaskCoordinator(server)
        self.factory = factory
        self._dual = dual_mic
        self._reference = reference_microphone
        self._input_version = 0
        self._active_version = 0
        self._input_status = 'Waiting for models'
        self._primary_silent = False
        self._lock = threading.RLock()
        self._events = deque(maxlen=512)
        self._sequence = 0
        self._generation = 0
        self._desired = False
        self._closed = False
        self._phase = 'idle'
        self._error = None
        self._command_error = None
        self._thread = None
        self._loop = None
        self._wake = None
        self._listen_task = None
        self._runner_task = None
        self._stream_id = 0
        self._owned_revision = None
        self._model_info = None
        self._last_trigger = None
        self._model_loading_started = None
        self._model_loading = {'phase': 'idle', 'elapsed_s': None}

    def snapshot(self, after=0):
        with self._lock:
            error = self._error or self._command_error
            loading = dict(self._model_loading)
            if loading['phase'] == 'loading':
                loading['elapsed_s'] = time.monotonic() - self._model_loading_started
            return {'enabled': self._desired, 'phase': 'error' if error else self._phase, 'error': error,
                    'model_loading': loading,
                    'microphones': {'primary': self.device, 'reference': self._reference,
                                    'dual': self._dual, 'version': self._input_version,
                                    'status': self._input_status, 'primary_silent': self._primary_silent},
                    'last_trigger': copy.deepcopy(self._last_trigger),
                    'sequence': self._sequence, 'generation': self._generation,
                    'events': copy.deepcopy([e for e in self._events if e['sequence'] > after])}

    def recording_snapshot(self):
        """Retain current voice state even when recording starts mid-stream."""
        with self._lock:
            state = self.snapshot(after=self._sequence)
            state.pop('events')
            state['models'] = copy.deepcopy(self._model_info)
        return state

    def _publish(self, event, *, archive=None):
        diagnostic, level = describe_event(event)
        with self._lock:
            if event['type'] == 'command.error':
                self._command_error = event.get('message', 'Command parsing failed.')
            elif event['type'] in ('command.final', 'command.feedback', 'models.loading', 'models.ready'):
                self._command_error = None
            if event['type'] == 'models.ready':
                self._model_info = copy.deepcopy(event.get('info'))
                duration = (event.get('info') or {}).get('startup_seconds')
                self._finish_model_loading('ready', duration)
            elif event['type'] == 'models.loading':
                self._model_info = None
                self._model_loading_started = time.monotonic()
                self._model_loading = {'phase': 'loading', 'elapsed_s': 0.}
            elif event['type'] == 'llm.error' and self._model_loading['phase'] == 'loading':
                self._finish_model_loading('error')
            if event['type'] == 'command.dispatch' and event.get('result', {}).get('ok'):
                self._last_trigger = {
                    'path': event.get('stop_path') or 'llm', 'task_id': event['task_id'],
                    'task_name': event['result'].get('task', {}).get('name'),
                    'pending': bool(event['result'].get('pending')),
                }
                if event.get('remote'):
                    self._last_trigger['remote'] = True
            self._sequence += 1
            row = {**copy.deepcopy(event), 'sequence': self._sequence,
                   'received_monotonic_s': time.monotonic(),
                   'generation': event.get('generation', self._generation),
                   'stream_id': self._stream_id}
            if diagnostic:
                row.update(diagnostic=diagnostic, level=level)
            self._events.append(row)
        if archive is not None:
            archive(row)
        record_event(self.server.recorder, 'llm', row)
        if diagnostic:
            log.log({'error': logging.ERROR, 'warning': logging.WARNING}.get(level, logging.INFO),
                    '[%s] %s', event['type'], diagnostic)

    def _finish_model_loading(self, phase, duration=None):
        """Freeze this attempt's elapsed time; caller owns the service lock."""
        if duration is None and self._model_loading_started is not None:
            duration = time.monotonic() - self._model_loading_started
        self._model_loading = {'phase': phase, 'elapsed_s': duration}

    def start(self):
        """Preload models and start continuous recognition without enabling task triggers."""
        with self.server.node.control_lock, self._lock:
            if self._closed:
                raise ValueError('The control session is stopping.')
            if self._thread is None:
                self._phase = 'loading'
                self._thread = threading.Thread(target=self._run, name='llm-interaction')
                self._thread.start()
        return self

    def set_enabled(self, enabled):
        """Change only the task-trigger gate; keep models, audio and session memory alive."""
        if type(enabled) is not bool:
            raise ValueError('Expected a boolean enabled value.')
        with self.server.node.control_lock:
            if self.server.stopping or self._closed:
                raise ValueError('The control session is stopping.')
            self.start()
            with self._lock:
                if enabled == self._desired:
                    return self.snapshot()
                self._desired = enabled
                self._generation += 1
                if self._phase in ('ready', 'listening'):
                    self._phase = 'listening' if enabled else 'ready'
                loop = self._loop
            if loop and not loop.is_closed():
                loop.call_soon_threadsafe(self._signal)
        self._publish({'type': 'listen.changed', 'enabled': enabled})
        return self.snapshot()

    def set_microphones(self, primary, reference, dual):
        if type(dual) is not bool or any(v is not None and type(v) is not int for v in (primary, reference)):
            raise ValueError('Invalid microphone selection.')
        try:
            ids = {d['id'] for d in microphones.inputs()}
            if dual and reference in ids and (primary is None or primary in ids):
                microphones.resolve(primary, reference)
        except Exception as error:
            raise ValueError(str(error)) from error
        if (primary is not None and primary not in ids) or (dual and reference not in ids):
            raise ValueError('Select available microphones.')
        with self.server.node.control_lock, self._lock:
            if self._closed or self.server.stopping or self.server.interrupting or self.server.tasks.snapshot()['id']:
                raise ValueError('Switch microphones while idle.')
            self.device, self._reference, self._dual = primary, reference, dual
            self._input_version += 1
            self._generation += 1
            self._input_status = 'Switching microphones'
            if self._loop and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._restart_input, self._input_version)
            return self.snapshot(self._sequence)

    def _restart_input(self, version):
        if self._closed or version != self._input_version:
            return
        if self._listen_task and self._active_version != version and not self._listen_task.cancelling():
            self._listen_task.cancel()
        self._wake.set()

    def _signal(self):
        if self._closed and self._runner_task is not None:
            self._runner_task.cancel()
        self._wake.set()

    def _run(self):
        asyncio.run(self._main())

    async def _main(self):
        self._loop = asyncio.get_running_loop()
        self._runner_task = asyncio.current_task()
        self._wake = asyncio.Event()
        sdk = None
        try:
            while not self._closed:
                try:
                    if sdk is None:
                        self._phase = 'loading'
                        self._error = None
                        self._publish({'type': 'models.loading'})
                        if self.factory is None:
                            from streamingcommand import StreamingCommand, StreamingConfig
                            config = StreamingConfig.load(self.config)
                            # Weights are provisioned outside the control session.
                            config.offline = True
                            sdk = StreamingCommand(config=config)
                        else:
                            sdk = self.factory()
                        await sdk.start()
                        self._publish({'type': 'models.ready', 'info': sdk.info()})
                    if self._closed:
                        break
                    self._phase = 'listening' if self._desired else 'ready'
                    self._active_version = self._input_version
                    self._listen_task = asyncio.create_task(self._listen(sdk))
                    try:
                        await self._listen_task
                    except asyncio.CancelledError:
                        if self._closed or self._active_version == self._input_version:
                            raise
                        continue  # Only the input session changed. Keep the loaded models.
                    finally:
                        self._listen_task = None
                    if not self._closed:
                        raise RuntimeError('Microphone stream ended unexpectedly.')
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    self._wake.clear()
                    self._input_status = "Input unavailable"
                    message = str(error)
                    if isinstance(error, FileNotFoundError):
                        message += ' Download models first: python -m streamingcommand.cli --config src/llm/settings.json download'
                    with self._lock:
                        self._desired = False
                        self._generation += 1
                        self._error, self._phase = message, 'error'
                    self._publish({'type': 'llm.error', 'message': message, 'traceback': traceback.format_exc()})
                    await self._stop_owned()
                    if sdk is not None:
                        await sdk.close()
                        sdk = None
                    if not self._closed:
                        await self._wake.wait()
        except asyncio.CancelledError:
            if not self._closed:
                raise
        finally:
            await self._stop_owned()
            if sdk is not None:
                await sdk.close()
            with self._lock:
                if self._model_loading['phase'] == 'loading':
                    self._finish_model_loading('cancelled')
                self._phase = 'closed'

    async def _listen(self, sdk):
        # Keep the session archive open until in-flight dispatch acknowledgements arrive.
        with self._lock:
            primary, reference, dual = self.device, self._reference, self._dual
        if dual:
            try:
                if reference is None:
                    raise ValueError('Select a reference microphone')
                primary, reference = microphones.resolve(primary, reference)
            except Exception as exc:
                dual = False
                self._input_status = f'Single mic fallback · {exc}'
        if dual or not self._dual:
            self._input_status = 'Dual mic' if dual else 'Single mic'
        async with (sdk.session(dual_mic=True) if dual else sdk.session()) as session:
            await self._listen_session(session, primary, reference if dual else None)

    async def _listen_session(self, session, primary=None, reference=None):
        seen = set()
        segments = {}
        stopped_segments = set()
        detected_stops = set()
        stop_sequence = 0
        interrupted_through = None
        dispatches = set()
        failed = False
        archive = session.record_application_event
        def dispatch(event, generation, revision=None, scrub_revision=None):
            job = asyncio.create_task(self._dispatch(event, generation, revision,
                                                      scrub_revision=scrub_revision, archive=archive))
            dispatches.add(job)
            def completed(task):
                dispatches.discard(task)
                if not task.cancelled() and task.exception() is not None:
                    error = task.exception()
                    self._publish({'type': 'command.error', 'message': str(error),
                        'traceback': ''.join(traceback.format_exception(type(error), error, error.__traceback__))},
                        archive=archive)
            job.add_done_callback(completed)
        audio_origin = time.monotonic()
        audio_samples = silent_samples = 0
        with self._lock:
            self._stream_id += 1
            self._primary_silent = False

        def record_audio(pcm):
            nonlocal audio_samples, audio_origin, silent_samples
            samples = len(pcm) // 2
            # Some USB receivers emit digital silence with one bit of dither.
            # Report this to the UI only, without suppressing ASR or Stop detection.
            if any(abs(v) > 1 for v in memoryview(pcm).cast('h')):
                silent_samples = 0
            else:
                silent_samples += samples
            self._primary_silent = silent_samples >= 3 * 16000
            received = time.monotonic()
            if audio_samples == 0:
                audio_origin = received - samples / 16000
            record_event(self.server.recorder, 'microphone_audio', {
                'stream_id': self._stream_id, 'sample_start': audio_samples,
                'sample_count': samples, 'sample_rate': 16000, 'channels': 1,
                'sample_width_bytes': 2, 'encoding': 'pcm_s16le',
                'session_audio_origin_monotonic_s': audio_origin,
                'audio_start_monotonic_s': audio_origin + audio_samples / 16000,
                'received_monotonic_s': received,
                'clock': 'first_pcm_receive_minus_duration',
            }, pcm=pcm)
            audio_samples += samples
        async def recorded_microphone():
            from streamingcommand.audio import microphone
            def fallback(reason):
                self._input_status = f'Single mic fallback · {reason}'
                self._publish({'type': 'microphone.fallback', 'message': reason}, archive=archive)

            if reference is not None:
                async with aclosing(microphones.paired_audio(session, primary, reference, fallback)) as pair:
                    async for stamp, pcm in pair:
                        record_audio(pcm)
                        yield stamp, pcm
                return
            async with aclosing(microphone(primary)) as audio:
                async for pcm in audio:
                    record_audio(pcm)
                    yield pcm

        archive({'type': 'microphone.selected', 'primary': primary, 'reference': reference,
                 'stream_id': self._stream_id})
        source = recorded_microphone()
        events = session.stream(source)

        def suppress_stop(event):
            self._publish({'type': 'command.suppressed', 'segment_id': event.get('segment_id'),
                           'stop_id': event.get('stop_id'), 'stop_path': event.get('stop_path'),
                           'message': 'Stop already handled for this utterance.'}, archive=archive)

        def detect_stop(event, path):
            nonlocal stop_sequence
            # Audio detections need their own identity: several can occur while
            # ASR still points at the same segment (including segment -1).
            identity = (path, event.get('segment_id'))
            if path == 'audio':
                identity += (event.get('audio_end_ms'), event.get('revision'))
            if identity in detected_stops:
                return
            detected_stops.add(identity)
            stop_sequence += 1
            stop = {**event, 'stop_path': path, 'stop_id': stop_sequence}
            self._publish({**stop, 'type': 'command.stop_detected'}, archive=archive)
            if path != 'audio' and event.get('segment_id') in stopped_segments:
                suppress_stop(stop)
            else:
                request_stop(stop, path)

        def request_stop(event, path):
            nonlocal interrupted_through
            segment = event.get('segment_id')
            # A PCM detector can fire before ASR opens a segment, or after an
            # earlier segment ended. Its current LISTEN gate is authoritative.
            # Text/LLM results retain the utterance's original gate generation.
            with self._lock:
                generation = segments.get(segment, (None, None, None))[0]
                allowed = self._desired and not self._closed and (
                    path == 'audio' or generation is not None and generation == self._generation)
                if allowed:
                    self._generation += 1
                    stop_generation = self._generation
            if not allowed:
                reason = ('The control session is closing.' if self._closed else
                          'LISTEN is off.' if not self._desired else
                          'LISTEN changed since this utterance began.')
                self._publish({'type': 'command.suppressed', 'segment_id': segment, 'stop_path': path,
                               'stop_id': event['stop_id'], 'message': reason}, archive=archive)
                return
            cutoff = event.get('interrupted_through_segment_id', segment)
            if cutoff is not None:
                interrupted_through = cutoff if interrupted_through is None else max(interrupted_through, cutoff)
            if segment is not None:
                stopped_segments.add(segment)
                segments[segment] = (None, None, None)
            stop = {**event, 'type': 'command.fast_stop', 'source': event.get('source', event['type']),
                    'stop_path': path, 'generation': stop_generation, 'status': 'EXECUTE', 'resolved': True,
                    'slots': {'I': 'stop', 'T': 'none', 'P': 'none'}}
            self._publish(stop, archive=archive)
            dispatch(stop, stop_generation)

        try:
            async for event in events:
                if self._closed:
                    break
                segment = event.get('segment_id')
                if segment is not None and segment not in segments:
                    with self.server.node.control_lock, self._lock:
                        # An utterance must begin after the gate is enabled. Never
                        # execute speech from the disabled period on a later toggle.
                        eligible = (self._desired and self._active_version == self._input_version
                                    and (interrupted_through is None or segment > interrupted_through))
                        # A late result must not claim a newly idle or reconnected gateway.
                        scrub = getattr(self.server, 'scrub', None)
                        remote = scrub.snapshot() if scrub is not None and eligible else None
                        token = (remote['revision'] if remote and remote['connection'] == 'Online'
                                 and not remote['busy'] else None)
                        segments[segment] = (self._generation if eligible else None,
                                             self.server.tasks.snapshot()['revision'], token)
                    if len(segments) > 512:
                        oldest = next(iter(segments))
                        segments.pop(oldest)
                        stopped_segments.discard(oldest)
                if event['type'] in ('dual_mic.reference_dead', 'dual_mic.reference_stale', 'dual_mic.reference_noise'):
                    fallback = event.get('dead') or event.get('stale') or event.get('noise_only')
                    self._input_status = 'Single mic fallback · check reference' if fallback else 'Dual mic'
                # A cross-segment result must belong to one uninterrupted LISTEN
                # generation and task revision, including its unfinished prefix.
                prefix = event.get('merged_from_segment_id')
                if prefix is not None and segments.get(prefix) != segments.get(segment):
                    segments[segment] = (None, None, None)
                self._publish({**event, 'session_audio_origin_monotonic_s': audio_origin})
                if event['type'] in ('transcript.partial', 'transcript.final') and has_stop_word(event.get('text')):
                    detect_stop(event, 'text')
                    await asyncio.sleep(0)
                    continue
                if event['type'] == 'command.error':
                    continue  # One failed parse does not close the resident ASR/LLM workers.
                if event['type'].endswith('.error'):
                    raise RuntimeError(event.get('message', 'Recognition failed.'))
                if event['type'] not in ('command.final', 'command.feedback'):
                    continue
                if not (event.get('resolved') and event.get('execute') and
                        event.get('status') == 'EXECUTE' and not event.get('clarification_required')
                        and not event.get('is_fake') and not event.get('skipped_reason')):
                    continue
                if event.get('source') == 'acoustic_stop' and event.get('slots', {}).get('I') == 'stop':
                    detect_stop(event, 'audio')
                    await asyncio.sleep(0)
                    continue
                if event.get('slots', {}).get('I') == 'stop':
                    detect_stop(event, 'llm')
                    await asyncio.sleep(0)
                    continue
                if segment in stopped_segments:
                    suppress_stop(event)
                    continue
                identity = (event.get('segment_id'), event.get('revision'), event.get('candidate_version'))
                if identity in seen:
                    continue
                seen.add(identity)
                generation, revision, token = segments.get(segment, (None, None, None))
                if generation is not None and self._desired and generation == self._generation:
                    dispatch(event, generation, revision, token)
                    await asyncio.sleep(0)  # Keep receiving Stop while device acknowledgements wait.
                else:
                    self._publish({'type': 'command.suppressed', 'segment_id': segment,
                                   'message': 'Task triggering disabled for this utterance.'}, archive=archive)
        except BaseException:
            failed = True
            with self._lock:
                self._generation += 1
            raise
        finally:
            try:
                await events.aclose()
            finally:
                try:
                    await source.aclose()
                finally:
                    jobs = list(dispatches)
                    switching = self._active_version != self._input_version
                    if self._closed or (failed and not switching):
                        for job in jobs:
                            job.cancel()
                    await asyncio.gather(*jobs, return_exceptions=True)

    async def _dispatch(self, event, generation, expected_revision=None, *, scrub_revision=None, archive=None):
        try:
            remote = scrub_task(event['slots'])
            task_id = remote[0] if remote else task_for(event['slots'])

            def valid():
                # An accepted Stop keeps its acknowledgement across LISTEN changes.
                return not self._closed and (task_id == 0 or (
                    self._desired and generation == self._generation))

            def waiting(name):
                self._publish({'type': 'command.waiting', 'segment_id': event.get('segment_id'),
                    'generation': generation,
                    'message': f'Waiting for a fresh YOLO observation for {name}.'})

            def dispatch():
                if remote:
                    if scrub_revision is None:
                        raise ValueError('Scrub Nurse was offline or busy when the command started.')
                    return self.coordinator.select_scrub(task_id, remote[1], scrub_revision,
                                                         valid=valid, expected_revision=expected_revision)
                target = event['slots'].get('T', 'none')
                return self.coordinator.select(task_id, valid=valid,
                    expected_revision=expected_revision if task_id else None,
                    target=target if task_id == 16 and target != 'none' else None,
                    on_waiting=waiting if task_id == 16 else None)

            operation = asyncio.create_task(asyncio.to_thread(dispatch))
            cancelled = False
            try:
                result, code = await asyncio.shield(operation)
            except asyncio.CancelledError:
                # A hardware acknowledgement may already be in flight. Own its result
                # before closing the session, so disabling listening cannot orphan motion.
                cancelled = True
                result, code = await operation
            # Remote reservations have no local task revision to own or stop on teardown.
            if result.get('ok') and not remote:
                revision = result['task']['revision']
                self._owned_revision = revision if task_id and result['task']['id'] == task_id else None
            self._publish({'type': 'command.dispatch', 'segment_id': event.get('segment_id'),
                           'generation': generation, 'task_id': task_id, 'stop_path': event.get('stop_path'),
                           **({'remote': True, 'target': remote[1]} if remote else {}),
                           'stop_id': event.get('stop_id'),
                           'http_status': code, 'result': result}, archive=archive)
            if cancelled:
                raise asyncio.CancelledError()
        except (ValueError, RuntimeError, OSError) as error:
            self._publish({'type': 'command.rejected', 'segment_id': event.get('segment_id'),
                           'generation': generation, 'stop_path': event.get('stop_path'),
                           'stop_id': event.get('stop_id'),
                           'message': str(error)}, archive=archive)

    async def _stop_owned(self):
        revision, self._owned_revision = self._owned_revision, None
        if revision is None:
            return
        await asyncio.to_thread(self.coordinator.select, 0, expected_revision=revision)

    def close(self):
        with self.server.node.control_lock:
            with self._lock:
                self._desired = False
                self._closed = True
                self._generation += 1
                loop = self._loop
            if loop and not loop.is_closed():
                loop.call_soon_threadsafe(self._signal)
        if self._thread is not None:
            self._thread.join(timeout=30.)
            if self._thread.is_alive():
                raise RuntimeError('LLM workers did not finish closing within 30 seconds.')
