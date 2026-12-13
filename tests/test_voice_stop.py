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
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'src/llm/streamingcommand_sdk/src')]

from llm.fast_stop import has_stop_word
from llm.service import LLMService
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

    async def test_audio_stop_without_transcript(self):
        stops = await self.run_events([command(segment=-1, source='acoustic_stop',
                                              audio_end_ms=160, interrupted_through_segment_id=-1)])
        self.assertEqual(self.accepted, [0])
        self.assertEqual([s['stop_path'] for s in stops], ['audio'])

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
