"""Public SDK regression checks with injected models and deterministic audio."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / 'src/llm/streamingcommand_sdk'
sys.path.insert(0, str(SDK / 'src'))

from streamingcommand import StreamingCommand
from streamingcommand.config import ASRConfig, CommandConfig, RecordingConfig, StreamingConfig
from streamingcommand._runtime.asr_backend import FakeASR
from streamingcommand._runtime.command_stream import CommandSession


CANDIDATES = {'I': ['stop', 'zoom in'], 'T': ['none'], 'P': ['none']}


class Commands:
    def __init__(self):
        self.status = {'model_id': 'clarification-calibrated', 'max_history_depth': 1}
        self.default_candidates = CANDIDATES
        self.closed = False

    async def start(self):
        pass

    async def close(self):
        self.closed = True

    async def parse(self, text, candidates, history):
        return {'resolved': True, 'execute': True, 'status': 'EXECUTE',
                'slots': {'I': 'stop', 'T': 'none', 'P': 'none'}}


class VoiceSDK(unittest.IsolatedAsyncioTestCase):
    async def test_acoustic_priority_and_complete_event_audio_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            config = StreamingConfig(asr=ASRConfig(backend='fake'),
                command=CommandConfig(model='clarification-calibrated', acoustic_stop_backend='zipformer'),
                recording=RecordingConfig(events=True, enabled=True, root_dir=directory))
            sdk = StreamingCommand(config, asr_backend=FakeASR(), command_backend=Commands())
            # Exercise the real session's PCM observer and priority queue without loading a model.
            class Detector:
                def step(self, frame):
                    return {'label': '停', 'model': 'test', 'score': 1.0}
            sdk._zipformer_stop = SimpleNamespace(stream=Detector, model_id='test')
            async with sdk:
                async with sdk.session(vad=SimpleNamespace(is_speech=lambda *args: False)) as session:
                    pcm = bytes(640) + b'\x01\x00' * 7
                    await session.feed(pcm)
                    events = session.events()
                    stop = await asyncio.wait_for(anext(events), 2)
                    self.assertEqual(stop['source'], 'acoustic_stop')
                    self.assertEqual(stop['priority'], 'immediate')
                    self.assertEqual(stop['segment_id'], -1)
                    self.assertEqual(stop['slots']['I'], 'stop')
                    await asyncio.wait_for(session.finish(), 2)
                    remaining = [event async for event in events]
                    self.assertTrue(any(e['type'] == 'session.started' and e['archive'] for e in remaining))
                    archive = session.archive
                self.assertEqual(session.archive['status'], 'completed')
                with wave.open(archive['audio'], 'rb') as wav:
                    self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 16000))
                    self.assertEqual(wav.readframes(wav.getnframes()), pcm)
                rows = [json.loads(line) for line in Path(archive['events']).read_text(encoding='utf-8').splitlines()]
                self.assertTrue(any(r['event'].get('source') == 'acoustic_stop' for r in rows))
                self.assertEqual(json.loads(Path(archive['manifest']).read_text(encoding='utf-8'))['status'], 'completed')
            self.assertTrue(sdk.commands.closed)

    async def test_interrupt_discards_inflight_parse_and_preserves_prior_history(self):
        backend = Commands()
        started, release = asyncio.Event(), asyncio.Event()
        async def parse(text, candidates, history):
            started.set()
            await release.wait()
            return {'resolved': True, 'slots': {'I': 'zoom in', 'T': 'none', 'P': 'none'}}
        backend.parse = parse
        emitted = []
        async def emit(event):
            emitted.append(event)
        session = CommandSession(backend, emit, CANDIDATES)
        try:
            session.submit({'type': 'transcript.final', 'segment_id': 0, 'revision': 0, 'text': 'zoom in'})
            await asyncio.wait_for(started.wait(), 1)
            history = {'H1': 'zoom in / none / none'}
            session.interrupt(0, history)
            release.set()
            await session.finish()
            self.assertEqual(emitted, [])
            self.assertEqual(session.history, history)
            session._update_history({'resolved': True, 'slots': {'I': 'stop', 'T': 'none', 'P': 'none'}})
            self.assertEqual(session.history, history)
        finally:
            release.set()
            await session.close()

    async def test_parallel_start_failure_joins_sibling_and_closes_both(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()
        asr, commands = FakeASR(), Commands()
        async def start_asr():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        async def fail():
            await entered.wait()
            raise RuntimeError('load failed')
        asr.start, commands.start = start_asr, fail
        config = StreamingConfig(asr=ASRConfig(backend='fake'),
            command=CommandConfig(model='clarification-calibrated', acoustic_stop=False),
            parallel_start=True, recording=RecordingConfig(events=False))
        sdk = StreamingCommand(config, asr_backend=asr, command_backend=commands)
        with self.assertRaisesRegex(RuntimeError, 'load failed'):
            await sdk.start()
        self.assertTrue(cancelled.is_set())
        self.assertTrue(commands.closed)
        self.assertFalse(asr.status['ready'])


class WorkerProtocol(unittest.TestCase):
    def test_command_worker_overrides_legacy_windows_pipe_encoding(self):
        result = subprocess.run([sys.executable, '-u', str(SDK / 'src/streamingcommand/_runtime/command_worker.py')],
            input=json.dumps({'op': '停'}, ensure_ascii=False) + '\n', encoding='utf-8',
            env={**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252'},
            capture_output=True, timeout=15, check=True)
        response = json.loads(result.stdout)
        self.assertFalse(response['ok'])
        self.assertEqual(response['error'], 'Load the command model first')
        self.assertIn('traceback', response)

        echo = subprocess.run([sys.executable, '-c',
            'import sys; from streamingcommand._runtime.protocol import configure_protocol_stdio; '
            'configure_protocol_stdio(); print(sys.stdin.read())'],
            input='停', encoding='utf-8', capture_output=True, timeout=15, check=True,
            env={**os.environ, 'PYTHONUTF8': '0', 'PYTHONIOENCODING': 'cp1252',
                 'PYTHONPATH': str(SDK / 'src')})
        self.assertEqual(echo.stdout.strip(), '停')


if __name__ == '__main__':
    unittest.main()
