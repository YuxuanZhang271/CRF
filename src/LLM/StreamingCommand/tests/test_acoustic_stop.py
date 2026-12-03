import asyncio
from contextlib import aclosing
from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pytest

from streamingcommand import RecordingConfig, StreamingCommand, StreamingConfig
from streamingcommand._runtime.acoustic_stop import AcousticStop
from streamingcommand._runtime.asr_backend import FakeASR
from streamingcommand._runtime import zipformer_stop


def transcript(segment, text):
    return {"type": "transcript.final", "segment_id": segment, "revision": 1, "text": text}


class QuietVAD:
    def is_speech(self, frame, rate):
        return False


class Parser:
    status = {"ready": True, "max_history_depth": 1}
    default_candidates = {"I": ["bend", "stop"], "T": ["none"], "P": ["left", "right", "none"]}

    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def start(self):
        pass

    async def close(self):
        pass

    async def parse(self, text, candidates, history):
        self.calls.append((text, dict(history)))
        if text == "in flight":
            self.entered.set()
            await self.release.wait()
        slots = {"I": "stop" if text == "stop" else "bend", "T": "none", "P": "right"}
        return {"command": "Y", "resolved": True, "execute": True, "slots": slots}


@pytest.fixture
def acoustic_templates(tmp_path):
    """Create four short templates for the acoustic stop session tests."""
    path = tmp_path / "templates.npz"
    np.savez(path, spectra=np.zeros((4, 4, 8), dtype=np.float32),
             envelopes=np.zeros((4, 4), dtype=np.float32), lengths=np.full(4, 4),
             limits=np.ones(4, dtype=np.float32))
    return str(path)


@pytest.mark.parametrize("backend", ("template", "zipformer"))
async def test_acoustic_stop_preempts_output_and_discards_inflight_and_queued_turns(
        monkeypatch, backend, tmp_path, acoustic_templates):
    # Inject a single match into the real PCM frame callback; no model needs to finish first.
    monkeypatch.setattr(AcousticStop, "step", lambda self, frame: ("停", .6, 1))
    class ZipformerFixture:
        def __init__(self, config):
            pass

        def stream(self):
            return self

        def step(self, frame):
            return {"label": "停", "score": .98, "threshold": .95}

    monkeypatch.setattr(zipformer_stop, "ZipformerStop", ZipformerFixture)
    config = StreamingConfig(recording=RecordingConfig(root_dir=tmp_path))
    config.command = replace(config.command, acoustic_stop_backend=backend, acoustic_stop_templates=acoustic_templates)
    parser = Parser()
    original = {"H1": "I=bend;T=none;P=left"}
    async with StreamingCommand(config, asr_backend=FakeASR(), command_backend=parser) as sdk:
        async with sdk.session(vad=QuietVAD(), history=original) as session:
            reader = session.events()
            started = await anext(reader)
            assert started["acoustic_stop"] and started["acoustic_stop_backend"] == backend
            assert started["acoustic_stop_inhibited"] is session.acoustic_stop_inhibited is False
            session.commands.submit(transcript(0, "completed but still in output queue"))
            await asyncio.wait_for(session.commands.finish(), 1)
            assert session.commands.history != original

            session.commands.submit(transcript(1, "in flight"))
            await asyncio.wait_for(parser.entered.wait(), 1)
            session.commands.submit(transcript(2, "queued"))
            session.audio._next_id = 3
            await session.feed(bytes(640))
            stop = await asyncio.wait_for(anext(reader), 1)
            assert stop["type"] == "command.final" and stop["slots"]["I"] == "stop"
            assert stop["source"] == "acoustic_stop" and stop["execute"]
            assert stop["acoustic_stop_backend"] == backend
            assert ("audio_start_ms" in stop) == (backend == "template")
            assert stop["interrupted_through_segment_id"] == 2
            assert stop["history_after"] == original

            session.commands.submit(transcript(2, "late ASR final"))
            session.commands.submit(transcript(3, "stop"))
            parser.release.set()
            spoken_stop = await asyncio.wait_for(anext(reader), 1)
            assert spoken_stop["segment_id"] == 3 and spoken_stop["history_after"] == original
            session.commands.submit(transcript(4, "new bend"))
            new_command = await asyncio.wait_for(anext(reader), 1)
            assert new_command["segment_id"] == 4
            assert new_command["history"] == original
            assert new_command["history_after"]["H1"] == "I=bend;T=none;P=right"
            assert [text for text, _ in parser.calls] == [
                "completed but still in output queue", "in flight", "stop", "new bend"]
            await reader.aclose()
    events = [json.loads(line)["event"] for line in Path(session.archive["events"]).read_text(encoding="utf-8").splitlines()]
    assert [e for e in events if e.get("source") == "acoustic_stop"] == [stop]
    assert any(e["type"] == "event.discarded" and e["reason"] == "acoustic_stop" and e["segment_id"] == 0
               for e in events)


async def test_external_inhibition_keeps_acoustic_context_and_rearms_next_packet(monkeypatch):
    class Detector:
        def __init__(self, config):
            self.seen = 0
            self.active = False

        def stream(self):
            return self

        def reset_decision(self):
            self.active = False

        def step(self, frame):
            self.seen += 1
            first, self.active = not self.active, True
            if first:
                return {"label": "停", "score": .98, "threshold": .95}

    monkeypatch.setattr(zipformer_stop, "ZipformerStop", Detector)
    config = StreamingConfig()
    config.command = replace(config.command, acoustic_stop_backend="zipformer")
    parser = Parser()
    async with StreamingCommand(config, asr_backend=FakeASR(), command_backend=parser) as sdk:
        async with sdk.session(vad=QuietVAD()) as session, aclosing(session.events()) as reader:
            assert (await anext(reader))["acoustic_stop_inhibited"] is False
            session.commands.submit(transcript(0, "in flight"))
            try:
                await asyncio.wait_for(parser.entered.wait(), 1)
                session.audio._next_id = 1
                session.set_acoustic_stop_inhibited(True)
                await session.feed(bytes(1280))
                assert sdk._zipformer_stop.seen == 2
                assert session.audio.interrupted_through < 0 and not session._priority
                session.set_acoustic_stop_inhibited(False)
                await session.feed(bytes(640))
                stop = await asyncio.wait_for(anext(reader), 1)
                assert stop["source"] == "acoustic_stop" and stop["audio_end_ms"] == 60
                assert stop["interrupted_through_segment_id"] == 0
                assert sdk._zipformer_stop.seen == 3
            finally:
                parser.release.set()


def test_independent_stop_decision_cooldown_never_delays_the_first_edge():
    decision = zipformer_stop.StopDecision((.7, .6), independent=True, cooldown_ms=400)
    assert decision.step((.81, .01), 300) == 0
    assert decision.step((.01, .01), 460) is None
    assert decision.step((.81, .85), 620) == 1
    assert decision.step((.81, .85), 780) is None
    assert decision.step((.01, .01), 940) is None
    assert decision.step((.81, .01), 1100) == 0


@pytest.mark.parametrize("mode", ("raw", "cmvn", "agc", "slow-agc"))
def test_frontend_replay_uses_every_live_packet_with_the_same_clock(mode):
    import numpy as np
    from streamingcommand._runtime.stop_frontend import StopFrontend, feature_blocks

    raw = np.random.default_rng(21).integers(-600, 600, 320 * 47, dtype=np.int16).astype("<i2").tobytes()
    stream = StopFrontend(mode)
    at = []
    for offset in range(0, len(raw), 640):
        block = stream.step(raw[offset:offset + 640])
        if block is not None:
            at.append((offset // 32 + 20, block))
    assert [ms for ms, _ in at] == [300, 460, 620, 780, 940]
    for (ms, expected), (replay_ms, actual) in zip(at, feature_blocks(raw, mode), strict=True):
        assert ms == replay_ms
        np.testing.assert_array_equal(expected, actual)
    if mode == "raw":
        reference = StopFrontend().bank
        reference.accept_waveform(16000, (np.frombuffer(raw, "<i2").astype(np.float32) / 32768).tolist())
        for i, (_, actual) in enumerate(at):
            features = np.stack([reference.get_frame(j) for j in range(i * 16, i * 16 + 29)])[None]
            np.testing.assert_array_equal(actual, features)


@pytest.mark.parametrize("mode", ("cmvn", "agc", "slow-agc"))
def test_normalization_preserves_silence_and_prefix_when_future_audio_changes(mode):
    import numpy as np
    from streamingcommand._runtime.stop_frontend import feature_blocks

    silence = bytes(640 * 40)
    near = np.tile(np.array([15000, -15000], dtype="<i2"), 320 * 20).tobytes()
    quiet = np.tile(np.array([30, -30], dtype="<i2"), 320 * 20).tobytes()
    expected = list(feature_blocks(silence, "raw"))
    loud_future = dict(feature_blocks(silence + near, mode))
    quiet_future = dict(feature_blocks(silence + quiet, mode))
    for at, baseline in expected:
        np.testing.assert_array_equal(loud_future[at], quiet_future[at])
        np.testing.assert_array_equal(loud_future[at], baseline)


def test_slow_agc_holds_gain_through_near_speech_closure_and_boosts_sustained_weak_speech():
    import numpy as np
    from streamingcommand._runtime.stop_frontend import _SlowAGC

    sine = np.sin(np.arange(320, dtype=np.float32) * (2 * np.pi / 40))
    close, closure = .15 * sine, .004 * sine
    normalizer = _SlowAGC()
    for packet in [close] * 12 + [closure] * 5 + [close] * 10:
        np.testing.assert_array_equal(normalizer(packet), packet)
    distant = _SlowAGC()
    weak = .014 * sine
    gains = []
    for _ in range(70):
        distant(weak)
        gains.append(distant.gain)
    assert gains[0] == 1 and gains[-1] > 2.8
    assert max(np.diff(gains)) < .1
    assert np.max(np.abs(distant(.65 * sine))) <= .981


@pytest.mark.parametrize("enabled", (True, False))
async def test_zipformer_loads_once_and_resets_stream_per_audio_session(monkeypatch, enabled):
    calls = []

    class ZipformerFixture:
        def __init__(self, config):
            calls.append("load")

        def stream(self):
            calls.append("stream")
            return object()

    monkeypatch.setattr(zipformer_stop, "ZipformerStop", ZipformerFixture)
    config = StreamingConfig()
    config.command = replace(config.command, acoustic_stop=enabled, acoustic_stop_backend="zipformer")
    async with StreamingCommand(config, asr_backend=FakeASR(), command_backend=Parser()) as sdk:
        for _ in range(2):
            async with sdk.session(vad=QuietVAD()) as session:
                event = await anext(session.events())
                assert event["acoustic_stop_backend"] == ("zipformer" if enabled else "off")
    assert calls == (["load", "stream", "stream"] if enabled else [])


async def test_switch_acoustic_stop_preserves_mode_on_load_failure_and_reuses_model(monkeypatch, acoustic_templates):
    calls = []

    class ZipformerFixture:
        def __init__(self, config):
            calls.append("load")
            if len(calls) == 1:
                raise RuntimeError("detector load failed")

        def stream(self):
            return object()

    monkeypatch.setattr(zipformer_stop, "ZipformerStop", ZipformerFixture)
    config = StreamingConfig()
    config.command = replace(config.command, acoustic_stop_templates=acoustic_templates)
    async with StreamingCommand(config, asr_backend=FakeASR(), command_backend=Parser()) as sdk:
        with pytest.raises(RuntimeError, match="detector load failed"):
            await sdk.switch_acoustic_stop("zipformer")
        assert sdk.acoustic_stop_backend == "template"
        async with sdk.session(vad=QuietVAD()):
            with pytest.raises(RuntimeError, match="active audio session"):
                await sdk.switch_acoustic_stop("off")
        for backend in ("zipformer", "off", "template", "zipformer"):
            assert await sdk.switch_acoustic_stop(backend) == backend
            async with sdk.session(vad=QuietVAD()) as session:
                async with aclosing(session.events()) as reader:
                    assert (await anext(reader))["acoustic_stop_backend"] == backend
        assert sdk.info()["acoustic_stop_backend"] == "zipformer"
        assert sdk.config.command.acoustic_stop_mode == "template"
    assert calls == ["load", "load"]


async def test_close_unblocks_command_publication_with_one_output_slot():
    config = StreamingConfig(event_queue_size=1)
    config.command = replace(config.command, acoustic_stop=False)
    parser = Parser()
    async with StreamingCommand(config, asr_backend=FakeASR(), command_backend=parser) as sdk:
        session = sdk.session(vad=QuietVAD())
        await session.start()  # session.started occupies the only slot.
        session.commands.submit(transcript(0, "queued for delivery"))
        await asyncio.sleep(0)
        assert parser.calls
        await asyncio.wait_for(session.close(), 1)
