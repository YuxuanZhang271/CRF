import asyncio
from contextlib import aclosing
from hashlib import sha256
import json
from pathlib import Path
import wave

import pytest

from streamingcommand import ASRConfig, CommandConfig, RecordingConfig, StreamingCommand, StreamingConfig
from streamingcommand._runtime.asr_backend import FakeASR
from streamingcommand.recording import export_segments


class SpeechFrames:
    def is_speech(self, frame, rate):
        """Treat a nonzero test frame as speech."""
        return frame[:2] != bytes(2)


class Parser:
    default_candidates = {"I": ["bend"], "T": ["none"], "P": ["none", "left"]}
    status = {"ready": True, "max_history_depth": 1}

    async def start(self):
        """Provide the backend startup hook."""

    async def close(self):
        """Provide the backend shutdown hook."""

    async def parse(self, text, candidates, history):
        """Return a predictable command and raw result for the archive assertions."""
        return {"command": "Y", "resolved": True, "slots": {"I": "bend", "T": "none", "P": "left"},
                "raw_output": "C=Y;I=bend;T=none;P=left"}


def records(path):
    """Load JSONL rows in the order they were recorded."""
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def runtime_at(tmp_path, recording, *, with_commands=True):
    """Inject test backends while exercising the public SDK lifecycle."""
    config = StreamingConfig(asr=ASRConfig(backend="fake"), command=CommandConfig(enabled=False),
                             logs_dir=str(tmp_path), recording=recording, endpoint_ms=120)
    return StreamingCommand(config, asr_backend=FakeASR(), command_backend=Parser() if with_commands else None)


def test_recording_config_anchors_relative_paths_and_keeps_wav_opt_in(tmp_path):
    """Match the previous package's explicit audio opt-in for JSON users."""
    path = tmp_path / "settings.json"
    path.write_text('{"recording":{"enabled":true,"root_dir":"debug"}}', encoding="utf-8")
    config = StreamingConfig.load(path)
    assert config.recording == RecordingConfig(enabled=True, events=True, root_dir=str(tmp_path / "debug"))
    assert StreamingConfig().recording == RecordingConfig(enabled=False, events=True)
    path.write_text('{"recording":{"enabled":"false"}}', encoding="utf-8")
    with pytest.raises(ValueError, match="booleans"):
        StreamingConfig.load(path)


@pytest.mark.asyncio
async def test_session_archive_keeps_one_copy_of_events_and_all_input_pcm(tmp_path):
    """Compare returned events and exact mono PCM with the completed archive."""
    first = b"\x01\x01" * 16000
    second = bytes(16026)
    async with runtime_at(tmp_path, RecordingConfig(enabled=True)) as runtime:
        assert (await runtime.parse("bend left"))["resolved"]
        runtime_archive = runtime.info()["archive"]
        async with runtime.session(vad=SpeechFrames()) as session:
            archive = session.archive
            assert archive["runtime_id"] == runtime_archive["id"]
            with pytest.raises(RuntimeError, match="session is active"):
                await runtime.parse("stop")
            with pytest.raises(ValueError, match="PCM16"):
                await session.feed(b"x")
            session.configure_candidates(Parser.default_candidates)
            await session.clear_memory()
            await session.feed(first)
            await session.feed(second)
            await session.finish()
            assert session.archive["segments"] is None
            with wave.open(archive["audio"], "rb") as wav:
                assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
                assert wav.readframes(wav.getnframes()) == first + second
            published = [event async for event in session.events()]
    session_records = records(archive["events"])
    assert [row["sequence"] for row in session_records] == list(range(len(session_records)))
    assert [row["event"] for row in session_records if row["origin"] == "emitted"] == published
    assert {"transcript.final", "metrics", "command.final", "session.completed"} <= {e["type"] for e in published}
    inputs = [row["event"] for row in session_records if row["origin"] == "input"]
    packets = [value for value in inputs if value["type"] == "audio.received"]
    assert [p["byte_offset"] for p in packets] == [0, len(first)]
    assert [p["audio_bytes"] for p in packets] == [len(first), len(second)]
    assert {"candidates.configure.requested", "memory.clear.requested"} <= {e["type"] for e in inputs}
    assert any(r["event"]["type"] == "audio.feed.failed" for r in session_records)
    manifest = json.loads(Path(archive["manifest"]).read_text())
    assert manifest["complete"] and manifest["packet_count"] == 2
    assert manifest["input_audio_bytes"] == len(first + second)
    index = Path(session.archive["segments"])
    segment, = records(index)
    assert manifest["segments"] == str(index)
    assert session_records[segment["transcript_sequence"]]["event"]["type"] == "transcript.final"
    input_event = session_records[segment["asr_input_sequence"]]["event"]
    assert input_event["type"] == "asr.input" and segment["asr_input_sequence"] < segment["transcript_sequence"]
    with wave.open(str(index.parent / segment["audio"]), "rb") as clip:
        pcm = clip.readframes(clip.getnframes())
        assert pcm == (first + second)[segment["start_sample"] * 2 : segment["end_sample"] * 2]
        assert input_event["pcm_sha256"] == sha256(pcm).hexdigest()
    runtime_events = [row["event"] for row in records(runtime_archive["events"])]
    assert any(event["type"] == "text.parse.failed" for event in runtime_events)
    assert any(event["type"] == "text.parse.completed" and event["result"]["resolved"] for event in runtime_events)
    assert runtime_events[-1]["type"] == "runtime.closed"


def test_segment_export_uses_assembled_boundaries_and_preserves_unfinished_audio(tmp_path):
    """Keep each actual input for a merged final and retain the interrupted tail."""
    pcm = bytes(range(256)) * 13
    audio = tmp_path / "audio.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    events_path = tmp_path / "events.jsonl"
    events = [
        {"type": "speech.stopped", "segment_id": 0, "audio_start_ms": 20, "audio_end_ms": 40},
        {"type": "asr.input", "segment_id": 0, "start_sample": 320, "end_sample": 640,
         "pcm_sha256": sha256(pcm[640:1280]).hexdigest()},
        {"type": "speech.stopped", "segment_id": 1, "audio_start_ms": 60, "audio_end_ms": 80},
        {"type": "asr.input", "segment_id": 1, "start_sample": 960, "end_sample": 1280,
         "pcm_sha256": sha256(pcm[1920:2560]).hexdigest()},
        {"type": "transcript.final", "segment_id": 1, "audio_start_ms": 20, "audio_end_ms": 80,
         "endpoint_components": [{"segment_id": 0}, {"segment_id": 1}]},
        {"type": "speech.started", "segment_id": 2, "audio_start_ms": 90, "audio_end_ms": 100},
    ]
    events_path.write_text("".join(json.dumps({"sequence": n, "event": e}) + "\n"
                                   for n, e in enumerate(events)), encoding="utf-8")
    index = export_segments(audio, events_path, tmp_path / "segments")
    first, last, tail = records(index)
    assert (first["start_sample"], first["end_sample"], first["result_segment_id"]) == (320, 640, 1)
    assert (last["start_sample"], last["end_sample"], last["result_segment_id"]) == (960, 1280, 1)
    assert first["transcript_sequence"] == last["transcript_sequence"] == 4
    assert (tail["segment_id"], tail["status"], tail["transcript_sequence"]) == (2, "unfinalized", None)
    result = json.loads((index.parent / first["results"]).read_text(encoding="utf-8"))
    assert [row["event"] for row in result["events"]] == events[:5]
    with wave.open(str(index.parent / tail["audio"]), "rb") as clip:
        assert clip.readframes(clip.getnframes()) == pcm[2880:]


@pytest.mark.asyncio
async def test_default_events_survive_early_exit_and_source_failure(tmp_path):
    """Preserve interrupted and failed streams with a usable status and no default WAV."""
    async def source():
        """Yield forever until the SDK closes the producer."""
        while True:
            yield bytes(640)
            await asyncio.sleep(0.02)

    async def broken():
        """Provide input before failing to simulate a disconnected source."""
        yield bytes(640)
        raise ValueError("source disconnected")

    async with runtime_at(tmp_path, RecordingConfig(), with_commands=False) as runtime:
        async with aclosing(runtime.stream(source())) as events:
            assert (await anext(events))["type"] == "session.started"
        assert not runtime._lock.locked()
        with pytest.raises(ValueError, match="source disconnected"):
            _ = [event async for event in runtime.stream(broken())]
    manifests = [json.loads(p.read_text()) for p in (tmp_path / "recordings").glob("session-*/manifest.json")]
    assert {value["status"] for value in manifests} == {"interrupted", "error"}
    assert all(not value["complete"] and value["audio"] is None for value in manifests)
    failed = next(value for value in manifests if value["status"] == "error")
    assert any(row["event"].get("message") == "source disconnected" for row in records(failed["events"]))
    assert not list(tmp_path.rglob("*.wav"))


@pytest.mark.asyncio
async def test_clarification_events_keep_the_input_and_answer(tmp_path):
    """Keep a clarification and its text answer even without an event consumer."""
    class ClarificationParser(Parser):
        async def parse(self, text, candidates, history):
            """Return a turn that requires a follow-up answer."""
            return {"command": "Y", "resolved": False, "slots": {"I": "bend", "T": "none", "P": None},
                    "clarification_id": "ask-1", "feedback_allowed": True, "question": "Which direction?"}

        async def feedback(self, session_id, reply, clarification_id):
            """Resolve the pending turn after a direction is supplied."""
            return await super().parse(reply, self.default_candidates, {})

    runtime = runtime_at(tmp_path, RecordingConfig())
    runtime.commands = ClarificationParser()
    async with runtime, runtime.session() as session:
        await session._transcript({"type": "transcript.final", "text": "bend", "segment_id": 0, "revision": 1})
        await session.feedback("left", "ask-1")
        await session.finish()
    events = [row["event"] for row in records(session.archive["events"])]
    assert next(e for e in events if e["type"] == "command.final")["question"] == "Which direction?"
    assert next(e for e in events if e["type"] == "feedback.requested")["text"] == "left"
    answer = next(e for e in events if e["type"] == "command.feedback")
    assert answer["answered_clarification_id"] == "ask-1" and answer["slots"]["P"] == "left"


@pytest.mark.asyncio
async def test_archiving_can_be_disabled_and_io_failure_preserves_recognition(tmp_path, caplog):
    """Keep normal recognition and cleanup when logging is disabled or unavailable."""
    blocked = tmp_path / "file"
    blocked.write_text("occupied")
    for settings in (RecordingConfig(events=False), RecordingConfig(enabled=True, root_dir=blocked)):
        async with runtime_at(tmp_path, settings, with_commands=False) as runtime:
            async with runtime.session() as session:
                await session.finish()
                assert [e["type"] async for e in session.events()] == ["session.started", "session.completed"]
                if settings.events:
                    assert session.archive["status"] == "error" and session.archive["error"]
                else:
                    assert session.archive is None
    assert "Recognition archive failed" in caplog.text
    assert not (tmp_path / "recordings").exists()
