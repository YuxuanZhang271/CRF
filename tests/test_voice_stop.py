"""Hardware-free coverage of the three independent voice Stop paths."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'src/llm/streamingcommand_sdk/src')]

from llm.fast_stop import has_stop_word
from llm.service import DEFAULT_CONFIG, LLMService
from llm.mapping import TOOLS
from utilities.mqtt_broker.session import COMMAND, DEVICE, HEARTBEAT, RESPONSE, RemoteTasks
from utilities.runtime.status import Recorder
from utilities.runtime.tasks import TaskCoordinator, TaskState
from streamingcommand import StreamingCommand, StreamingConfig
from streamingcommand._runtime.asr_backend import FakeASR


def command(intent='stop', segment=0, **extra):
    return {'type': 'command.final', 'segment_id': segment, 'revision': 0,
            'candidate_version': 0, 'execute': True, 'resolved': True, 'status': 'EXECUTE',
            'slots': {'I': intent, 'T': 'none', 'P': 'none'}, **extra}


def transcript(text, segment=0, final=False):
    return {'type': 'transcript.final' if final else 'transcript.partial',
            'segment_id': segment, 'revision': 0, 'text': text}


class MockSDK:
    def __init__(self, stream):
        self.stream = stream

    @asynccontextmanager
    async def session(self):
        yield SimpleNamespace(stream=self.stream, record_application_event=lambda event: None)


class VoiceStop(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.records, self.accepted = [], []
        self.server = SimpleNamespace(
            node=SimpleNamespace(control_lock=threading.RLock()), tasks=TaskState(),
            stopping=False, camera=SimpleNamespace(),
            recorder=SimpleNamespace(event=lambda *args, **kwargs: self.records.append((args, kwargs))))
        self.service = LLMService(self.server)
        self.service._desired = True
        self.move_started, self.release_move = threading.Event(), threading.Event()
        self.stop_started, self.release_stop = threading.Event(), threading.Event()
        self.release_move.set()
        self.release_stop.set()
        self.mic_closed = False
        self.pcm = [bytes(640), b'\x01\x00' * 7]

        async def microphone(device):
            self.assertEqual(device, self.service.device)
            try:
                for pcm in self.pcm:
                    yield pcm
            finally:
                self.mic_closed = True

        self.real_select = self.service.coordinator.select

        def select(coordinator, task_id, *, valid=lambda: True, expected_revision=None, **kwargs):
            if task_id:
                self.move_started.set()
                if not self.release_move.wait(3):
                    raise RuntimeError('Test move was not released')
            with self.server.node.control_lock:
                if not valid() or (expected_revision is not None and
                                  expected_revision != self.server.tasks.snapshot()['revision']):
                    return {'ok': False, 'error': 'expired'}, 409
                self.accepted.append(task_id)
                task = self.server.tasks.select(task_id)
            if task_id == 0:
                self.stop_started.set()
                if not self.release_stop.wait(3):
                    raise RuntimeError('Test stop was not acknowledged')
            return {'ok': True, 'task': task}, 200

        for p in (patch('streamingcommand.audio.microphone', microphone),
                  patch.object(TaskCoordinator, 'select', select),
                  patch.dict(sys.modules, {'scope.yolo': SimpleNamespace(CATEGORIES={})})):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.release_move.set)
        self.addCleanup(self.release_stop.set)

    async def run_events(self, items):
        async def stream(source):
            async for pcm in source:
                pass
            for item in items:
                if callable(item):
                    await item()
                else:
                    yield item
                    await asyncio.sleep(0)
        await self.service._listen(MockSDK(stream))
        return [e for e in self.service.snapshot()['events'] if e['type'] == 'command.fast_stop']

    async def wait_for(self, event):
        self.assertTrue(await asyncio.to_thread(event.wait, 2))

    def setup_scrub(self):
        self.server.interrupting = False
        self.server.relay = None
        remote = self.server.scrub = RemoteTasks()
        remote.link('Waiting')
        remote.receive(HEARTBEAT, dict(Device=DEVICE, type='Heartbeat', sequenceId=1,
                                       timestamp=1, data={}, body={}))
        self.sent = []

        def publish(topic, packet):
            self.assertEqual(topic, COMMAND)
            self.sent.append(packet)
        self.publish = publish
        return remote

    async def test_integrated_voice_reset_grab_give(self):
        from llm.voice_mqtt import voice_config
        pool = StreamingConfig.load(DEFAULT_CONFIG).command.candidates
        self.assertEqual(pool, voice_config(DEFAULT_CONFIG).command.candidates)
        self.assertEqual([len(pool[key]) for key in 'ITP'], [14, 45, 7])
        self.assertTrue({'grab', 'give', 'reset'} <= set(pool['I']))
        self.assertTrue({*TOOLS, 'scrub nurse', 'endoscope', 'bottle', 'liver'} <= set(pool['T']))
        for index, intent, target, action, tool in (
                (1, 'reset', 'scrub nurse', 'move_to_startup_pose', None),
                (17, 'grab', 'surgical clip', 'grasp', 'clip'),
                (18, 'give', 'forceps', 'grasp', 'forceps')):
            with self.subTest(intent=intent):
                remote = self.setup_scrub()
                event = command(slots={'I': intent, 'T': target, 'P': 'none'})
                await self.run_events([event, event])
                self.assertEqual(self.accepted, [])
                self.assertEqual(self.server.tasks.snapshot()['revision'], 0)
                self.assertIsNone(self.service._owned_revision)
                last = self.service.snapshot()['last_trigger']
                self.assertTrue(last['remote'])
                self.assertEqual(last['task_id'], index)
                self.assertEqual(remote.snapshot()['task']['index'], index)
                remote.pump(self.publish)
                remote.pump(self.publish)
                self.assertEqual(len(self.sent), 1)
                request = self.sent[0]
                expected = dict(action=action, target=tool)
                if index == 18:
                    expected['params'] = {'reuseHeld': True}
                self.assertEqual(request['body'], expected)
                remote.receive(RESPONSE, dict(type='Response', data=request['data'],
                    sequenceId=request['sequenceId'], body=dict(action=action, eventSeq=1,
                    state='SUCCEEDED', code='OK', message='', result=dict(
                        target=tool, gripConfirmation='ACTUATOR_ACK'))))
                remote.pump(self.publish)
                self.assertEqual(len(self.sent), 2 if index == 18 else 1)
                if index == 18:
                    self.assertEqual(self.sent[-1]['body'], dict(action='deliver', target=None,
                                                               params={'expectedTarget': 'forceps'}))
                    self.assertNotEqual(self.sent[-1]['data']['requestId'], request['data']['requestId'])

    async def test_busy_remote_cannot_become_eligible_mid_utterance(self):
        remote = self.setup_scrub()
        remote.reserve(1, None, remote.snapshot()['revision'])
        remote.pump(self.publish)

        async def complete():
            request = self.sent[0]
            remote.receive(RESPONSE, dict(type='Response', data=request['data'],
                sequenceId=request['sequenceId'], body=dict(action='move_to_startup_pose',
                eventSeq=1, state='SUCCEEDED', code='OK', message='', result={})))

        await self.run_events([transcript('grab'), complete,
                               command(slots=dict(I='grab', T='forceps', P='none'))])
        remote.pump(self.publish)
        self.assertFalse(remote.snapshot()['busy'])
        self.assertEqual(len(self.sent), 1)

    async def test_remote_voice_stop_cancels_delivery(self):
        remote = self.setup_scrub()
        await self.run_events([command(slots=dict(I='give', T='forceps', P='none'))])
        remote.pump(self.publish)
        grasp = self.sent[0]
        # Exercise both Stop paths with the real coordinator and a hardware-free local node.
        self.server.executor = Mock()
        self.server.node = Mock(control_lock=self.server.node.control_lock, flex=None,
                                flex_stop_delivered=False)
        self.server.node.cmd_interrupt.return_value = None
        with patch.object(self.service.coordinator, 'select', self.real_select):
            await self.run_events([transcript('Stop.', 1, final=True)])
        self.server.node.cmd_interrupt.assert_called_once()
        remote.receive(RESPONSE, dict(type='Response', data=grasp['data'],
            sequenceId=grasp['sequenceId'], body=dict(action='grasp', eventSeq=1,
            state='SUCCEEDED', code='OK', message='', result=dict(
                target='forceps', gripConfirmation='ACTUATOR_ACK'))))
        remote.pump(self.publish)
        remote.pump(self.publish)
        self.assertEqual([p['body']['action'] for p in self.sent], ['grasp', 'stop'])
        self.assertEqual(remote.snapshot()['task']['state'], 'CANCELED')

    async def test_local_reset_and_invalid_remote_targets(self):
        remote = self.setup_scrub()
        for target in ('none', 'endoscope'):
            await self.run_events([command(slots=dict(I='reset', T=target, P='none'))])
        self.assertEqual(self.accepted, [12, 12])
        self.server.tasks.select(0)
        for intent, target, direction in [('reset', 'scrub nurse', 'left'), ('reset', 'forceps', 'none'),
                                          ('give', 'scissor', 'none'), ('grab', 'none', 'none')]:
            await self.run_events([command(slots=dict(I=intent, T=target, P=direction))])
        self.assertEqual(self.accepted, [12, 12])
        self.assertIsNone(remote.snapshot()['task'])

    async def test_remote_voice_gate_and_revision(self):
        remote = self.setup_scrub()
        reset = command(slots=dict(I='reset', T='scrub nurse', P='none'))

        async def change_remote():
            remote.interrupt()

        async def change_local():
            self.server.tasks.select(0)

        for change in (change_remote, change_local):
            await self.run_events([transcript('reset'), change, reset])
            self.assertIsNone(remote.snapshot()['task'])
        self.service._desired = False
        await self.run_events([reset])
        self.service._desired = True
        await self.service._dispatch(reset, self.service._generation - 1,
                                     self.server.tasks.snapshot()['revision'],
                                     scrub_revision=remote.snapshot()['revision'])
        self.server.relay = SimpleNamespace(freedrive_busy=lambda: True)
        await self.run_events([reset])
        self.server.relay = None
        remote.link('Waiting')
        await self.run_events([reset])
        remote.pump(self.publish)
        self.assertIsNone(remote.snapshot()['task'])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.accepted, [])

    async def test_audio_stop_without_transcript(self):
        stops = await self.run_events([command(segment=-1, source='acoustic_stop',
                                              audio_end_ms=160, interrupted_through_segment_id=-1)])
        self.assertEqual(self.accepted, [0])
        self.assertEqual([s['stop_path'] for s in stops], ['audio'])

    async def test_continuation_cannot_cross_listen_generation(self):
        self.service._desired = False

        async def enable():
            with patch.object(self.service, 'start'):
                self.service.set_enabled(True)

        await self.run_events([transcript('bend', 0, True), enable, transcript('left', 1, True),
                               command('bend', 1, merged_from_segment_id=0,
                                       slots={'I': 'bend', 'T': 'none', 'P': 'left'})])
        self.assertEqual(self.accepted, [])
        await self.run_events([transcript('bend', 2, True), transcript('left', 3, True),
                               command('bend', 3, merged_from_segment_id=2,
                                       slots={'I': 'bend', 'T': 'none', 'P': 'left'})])
        self.assertEqual(self.accepted, [7])

    async def test_dual_session_survives_reference_loss_and_archives_primary(self):
        from streamingcommand.config import ASRConfig, RecordingConfig, CommandConfig
        with tempfile.TemporaryDirectory() as directory:
            config = StreamingConfig(asr=ASRConfig(backend='fake'), command=CommandConfig(enabled=False),
                recording=RecordingConfig(root_dir=directory, enabled=True, events=True))
            sdk = StreamingCommand(config, asr_backend=FakeASR())
            self.server.interrupting = False
            frame = bytes(640)

            async def mic(device, *, timestamped):
                self.assertTrue(timestamped)
                for i in range(10 if device == 1 else 5):
                    await asyncio.sleep(0)
                    yield i * 20, frame
                if device == 2:
                    raise OSError('Reference unplugged')

            with patch('llm.microphones.inputs', return_value=[{'id': 1}, {'id': 2}]), \
                 patch('llm.microphones.resolve', return_value=(1, 2)), \
                 patch('streamingcommand.audio.microphone', mic):
                self.service.set_microphones(1, 2, True)
                async with sdk:
                    await self.service._listen(sdk)
            state = self.service.snapshot()
            self.assertIn('fallback', state['microphones']['status'])
            self.assertTrue(any(e['type'] == 'dual_mic.reference_dead' for e in state['events']))
            self.assertTrue(any(e['type'] == 'microphone.fallback' for e in state['events']))
            with wave.open(str(next(Path(directory).glob('session-*/audio.wav')))) as wav:
                self.assertEqual(wav.getnframes(), 3200)

    async def test_switch_input_reuses_loaded_sdk_and_releases_previous_stream(self):
        from streamingcommand.config import ASRConfig, RecordingConfig, CommandConfig
        config = StreamingConfig(asr=ASRConfig(backend='fake'), command=CommandConfig(enabled=False),
                                 recording=RecordingConfig(events=False))
        sdk = StreamingCommand(config, asr_backend=FakeASR())
        self.server.interrupting = False
        self.service.factory = lambda: sdk
        opened = asyncio.Queue()
        closed = []

        async def mic(device, *, timestamped=False):
            await opened.put(device)
            try:
                yield (0, bytes(640)) if timestamped else bytes(640)
                await asyncio.Event().wait()
            finally:
                closed.append(device)

        with patch('llm.microphones.inputs', return_value=[{'id': 1}, {'id': 2}]), \
             patch('llm.microphones.resolve', return_value=(1, 2)), \
             patch('streamingcommand.audio.microphone', mic):
            runner = asyncio.create_task(self.service._main())
            try:
                self.assertIsNone(await asyncio.wait_for(opened.get(), 2))
                self.service.set_microphones(1, 2, True)
                self.assertEqual({await asyncio.wait_for(opened.get(), 2) for _ in range(2)}, {1, 2})
                self.assertEqual(closed, [None])
                self.service.set_microphones(2, None, False)
                self.assertEqual(await asyncio.wait_for(opened.get(), 2), 2)
                self.assertCountEqual(closed, [None, 1, 2])
                state = self.service.snapshot()
                self.assertTrue(state['enabled'])
                self.assertEqual(sum(e['type'] == 'models.ready' for e in state['events']), 1)
            finally:
                self.service.close()
                await asyncio.wait_for(runner, 3)

    async def test_all_stop_paths_clear_current_task_and_identify_the_trigger(self):
        for path, event in (
            ('audio', command(segment=-1, source='acoustic_stop', audio_end_ms=160)),
            ('text', transcript('stop')),
            ('llm', command()),
        ):
            with self.subTest(path=path):
                self.server.tasks.select(1)
                self.server.tasks.update(phase='running')
                await self.run_events([event])
                state = self.service.snapshot()
                self.assertEqual(self.server.tasks.snapshot()['id'], 0)
                self.assertEqual(self.server.tasks.snapshot()['phase'], 'idle')
                self.assertEqual(state['last_trigger'], {
                    'path': path, 'task_id': 0, 'task_name': 'Stop', 'pending': False})
                detected = next(e for e in reversed(state['events']) if e['type'] == 'command.stop_detected')
                dispatched = next(e for e in reversed(state['events']) if e['type'] == 'command.dispatch')
                self.assertEqual(detected['stop_path'], path)
                self.assertEqual(dispatched['stop_path'], path)
                self.assertEqual(detected['stop_id'], dispatched['stop_id'])

    async def test_text_stop_without_llm(self):
        for text in ('STOP!', '請停低', '停'):
            with self.subTest(text=text):
                self.accepted.clear()
                stops = await self.run_events([transcript(text)])
                self.assertEqual(self.accepted, [0])
                self.assertEqual(stops[-1]['stop_path'], 'text')

    async def test_llm_stop_without_stop_text(self):
        stops = await self.run_events([transcript('cancel this movement'), command()])
        self.assertEqual(self.accepted, [0])
        self.assertEqual(stops[-1]['stop_path'], 'llm')

    async def test_all_paths_remain_gated_by_listen(self):
        self.service._desired = False
        await self.run_events([command(segment=-1, source='acoustic_stop', audio_end_ms=160),
                               transcript('stop', segment=0), command(segment=1)])
        self.assertEqual(self.accepted, [])
        state = self.service.snapshot()
        self.assertIsNone(state['last_trigger'])
        detected = [e for e in state['events'] if e['type'] == 'command.stop_detected']
        self.assertEqual([e['stop_path'] for e in detected], ['audio', 'text', 'llm'])
        suppressed = [e for e in state['events'] if e['type'] == 'command.suppressed']
        self.assertEqual([e['stop_id'] for e in detected], [e['stop_id'] for e in suppressed])
        self.assertTrue(all(e['message'] == 'LISTEN is off.' for e in suppressed))

    async def test_same_utterance_is_not_restarted_by_late_results(self):
        audio = command(source='acoustic_stop', audio_end_ms=160)
        await self.run_events([audio, audio, transcript('stop'), command(), command('zoom in')])
        self.assertEqual(self.accepted, [0])
        state = self.service.snapshot()
        self.assertEqual(state['last_trigger']['path'], 'audio')
        detected = [e for e in state['events'] if e['type'] == 'command.stop_detected']
        self.assertEqual([e['stop_path'] for e in detected], ['audio', 'text', 'llm'])

    async def test_distinct_audio_matches_can_stop_again_without_an_asr_segment(self):
        await self.run_events([command(segment=-1, source='acoustic_stop', audio_end_ms=160),
                               command(segment=-1, source='acoustic_stop', audio_end_ms=800)])
        self.assertEqual(self.accepted, [0, 0])
        events = self.service.snapshot()['events']
        detected = [e for e in events if e['type'] == 'command.stop_detected']
        dispatched = [e for e in events if e['type'] == 'command.dispatch']
        self.assertEqual(len({e['stop_id'] for e in detected}), 2)
        self.assertEqual({e['stop_id'] for e in detected}, {e['stop_id'] for e in dispatched})

    async def test_priority_stop_invalidates_unseen_older_segments(self):
        await self.run_events([command(segment=3, source='acoustic_stop', audio_end_ms=1000,
                                       interrupted_through_segment_id=3),
                               command('zoom in', segment=1), command('zoom in', segment=3)])
        self.assertEqual(self.accepted, [0])

    async def test_each_stop_path_invalidates_a_pending_dispatch(self):
        for stop in (command(segment=1, source='acoustic_stop', audio_end_ms=1000),
                     transcript('stop', segment=1), command(segment=1)):
            with self.subTest(stop=stop):
                self.accepted.clear()
                self.move_started.clear()
                self.release_move.clear()
                self.stop_started.clear()

                async def wait_move():
                    await self.wait_for(self.move_started)

                async def release_after_stop():
                    await self.wait_for(self.stop_started)
                    self.release_move.set()

                await self.run_events([command('zoom in'), wait_move, stop, release_after_stop])
                self.assertEqual(self.accepted, [0])

    async def test_new_utterance_can_execute_after_stop_acknowledgement(self):
        async def stop_finished():
            await self.wait_for(self.stop_started)
            # Wait for the service to publish the acknowledgement, not just its request.
            for _ in range(100):
                if any(e['type'] == 'command.dispatch' for e in self.service.snapshot()['events']):
                    return
                await asyncio.sleep(.001)
            self.fail('Stop acknowledgement missing')
        await self.run_events([command(source='acoustic_stop', audio_end_ms=160),
                               stop_finished, command('zoom in', segment=1)])
        self.assertEqual(self.accepted, [0, 3])
        self.assertEqual(self.service.snapshot()['last_trigger'], {
            'path': 'llm', 'task_id': 3, 'task_name': 'Zoom in', 'pending': False})

    async def test_accepted_stop_finishes_after_listen_is_disabled(self):
        self.release_stop.clear()

        async def disable():
            await self.wait_for(self.stop_started)
            self.service._desired = False
            self.service._generation += 1
            self.release_stop.set()

        await self.run_events([command(), disable])
        self.assertEqual(self.accepted, [0])
        dispatched = [e for e in self.service.snapshot()['events'] if e['type'] == 'command.dispatch']
        self.assertTrue(dispatched[-1]['result']['ok'])

    async def test_gate_toggle_cannot_execute_an_old_utterance(self):
        self.service._desired = False

        async def enable():
            self.service._desired = True
            self.service._generation += 1

        await self.run_events([transcript('cancel movement'), enable, command()])
        self.assertEqual(self.accepted, [])

    async def test_unresolved_or_fake_llm_stop_is_not_executed(self):
        await self.run_events([command(resolved=False), command(segment=1, is_fake=True),
                               command(segment=2, clarification_required=True)])
        self.assertEqual(self.accepted, [])

    async def test_primary_silence_warning_clears_on_signal(self):
        self.pcm = [b'\x01\x00' * 320] * 150 + [b'\x20\x00' * 320]
        warnings = []

        async def stream(source):
            async for pcm in source:
                warnings.append(self.service.snapshot()['microphones']['primary_silent'])
            if False:
                yield

        await self.service._listen(MockSDK(stream))
        self.assertEqual(warnings, [False] * 149 + [True, False])
        self.assertTrue(self.service.snapshot()['enabled'])

    async def test_microphone_packets_keep_sample_clock_and_tail(self):
        await self.run_events([])
        packets = [(args[1], kw['pcm']) for args, kw in self.records if args[0] == 'microphone_audio']
        self.assertEqual([p[0]['sample_start'] for p in packets], [0, 320])
        self.assertEqual([p[0]['sample_count'] for p in packets], [320, 7])
        self.assertEqual(b''.join(p[1] for p in packets), b''.join(self.pcm))
        self.assertTrue(self.mic_closed)

    async def test_cancellation_waits_for_an_inflight_stop_acknowledgement(self):
        self.release_stop.clear()

        async def stream(source):
            async for pcm in source:
                pass
            yield command()
            await asyncio.Event().wait()

        task = asyncio.create_task(self.service._listen(MockSDK(stream)))
        try:
            await self.wait_for(self.stop_started)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            self.release_stop.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            dispatched = [e for e in self.service.snapshot()['events'] if e['type'] == 'command.dispatch']
            self.assertTrue(dispatched[-1]['result']['ok'])
            self.assertTrue(self.mic_closed)
        finally:
            self.release_stop.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_default_sdk_archive_keeps_pcm_and_stop_outcomes_with_record_off(self):
        class ASR(FakeASR):
            async def request(self, op, **kwargs):
                if op == 'transcribe':
                    self.text = ('stop', 'cancel this movement')[kwargs['segment_id']]
                return await super().request(op, **kwargs)

        class Commands:
            status = {'model_id': 'clarification-calibrated'}
            default_candidates = {'I': ['stop'], 'T': ['none'], 'P': ['none']}

            async def start(self):
                pass

            async def close(self):
                pass

            async def parse(self, text, candidates, history):
                return {'status': 'EXECUTE', 'resolved': True, 'execute': True,
                        'slots': {'I': 'stop', 'T': 'none', 'P': 'none'}}

        class Detector:
            matched = False

            def step(self, frame):
                if not self.matched:
                    self.matched = True
                    return {'label': 'stop'}

        async def wait_for_events(kind, count):
            while sum(e['type'] == kind for e in self.service.snapshot()['events']) < count:
                await asyncio.sleep(.001)

        silence = bytes(640)
        voice = b'\x01\x00' * 320
        utterance = voice * 4 + silence * 12
        tail = b'\x02\x00' * 7
        async def microphone(device):
            yield silence + utterance
            await wait_for_events('command.dispatch', 2)
            self.release_stop.clear()
            yield utterance + tail

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = StreamingConfig.load(self.service.config)
            config.recording.root_dir = str(root / 'sdk')
            sdk = StreamingCommand(config, asr_backend=ASR(), command_backend=Commands())
            sdk._zipformer_stop = SimpleNamespace(stream=Detector, model_id='test')
            real_session = sdk.session
            vad = SimpleNamespace(is_speech=lambda frame, rate: frame == voice)
            sdk.session = lambda: real_session(vad=vad)
            recorder = self.server.recorder = Recorder(None, root / 'dashboard')
            try:
                async with sdk:
                    with patch('streamingcommand.audio.microphone', microphone):
                        task = asyncio.create_task(self.service._listen(sdk))
                        try:
                            await asyncio.wait_for(wait_for_events('session.completed', 1), 3)
                            self.assertFalse(task.done())
                            self.assertFalse(recorder.status()['active'])
                        finally:
                            self.release_stop.set()
                            await asyncio.wait_for(task, 3)
            finally:
                recorder.close()
            self.assertFalse((root / 'dashboard').exists())
            session, = (root / 'sdk').glob('session-*')
            expected_pcm = silence + utterance * 2 + tail
            with wave.open(str(session / 'audio.wav'), 'rb') as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 16000))
                self.assertEqual(wav.readframes(wav.getnframes()), expected_pcm)
            manifest = json.loads((session / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['status'], 'completed')
            self.assertEqual(manifest['input_samples'], len(expected_pcm) // 2)
            rows = [json.loads(line) for line in (session / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
            application = [row['event'] for row in rows if row['origin'] == 'application']
            stops = {event['stop_path']: event['generation'] for event in application
                     if event['type'] == 'command.fast_stop'}
            dispatches = {event['stop_path']: event['generation'] for event in application
                          if event['type'] == 'command.dispatch' and event['task_id'] == 0 and event['result']['ok']}
            self.assertEqual(set(stops), {'audio', 'text', 'llm'})
            self.assertEqual(dispatches, stops)


class StopWords(unittest.TestCase):
    def test_english_word_boundary_and_cantonese(self):
        for text in ('stop', 'Stop.', 'please stop!', '停', '停止'):
            self.assertTrue(has_stop_word(text), text)
        for text in ('stopwatch', 'unstoppable', 'stopping', '', None):
            self.assertFalse(has_stop_word(text), text)


if __name__ == '__main__':
    unittest.main()
