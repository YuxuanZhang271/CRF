"""Incremental recognition events and optional mono PCM recording."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time
from uuid import uuid4
import wave

from ._runtime.paths import LOGS


LOGGER = logging.getLogger(__name__)


def utc_now():
    """Return the UTC timestamp of an observed event."""
    return datetime.now(timezone.utc).isoformat()


class RecognitionArchive:
    def __init__(self, config, kind, *, runtime_id=None):
        """Reserve a unique identifier without opening files before recognition starts."""
        self.id = uuid4().hex
        root = config.recording.root_dir or (Path(config.logs_dir or LOGS) / "recordings")
        self.directory = Path(root).expanduser().absolute() / f"{kind}-{self.id}"
        self.events_enabled = config.recording.events
        self.audio_enabled = kind == "session" and config.recording.enabled
        self.enabled = self.events_enabled or self.audio_enabled
        self.kind, self.runtime_id = kind, runtime_id
        self.error = None
        self.status = "idle"
        self._events = self._pcm = self._wav = None
        self._started = self._ended = None
        self._opened = False
        self._sequence = self._packet_count = self._bytes = 0
        self._clock = self._last_flush = 0.0

    def info(self):
        """Report output paths and archive status without accessing the files."""
        if not self.enabled or self._started is None:
            return None
        return {
            "id": self.id, "kind": self.kind, "runtime_id": self.runtime_id,
            "status": self.status, "error": self.error, "directory": str(self.directory),
            "manifest": str(self.directory / "manifest.json"),
            "events": str(self.directory / "events.jsonl") if self.events_enabled else None,
            "audio": str(self.directory / "audio.wav") if self.audio_enabled else None,
        }

    def start(self):
        """Open the configured outputs and create a recoverable empty WAV header."""
        if not self.enabled or self._started is not None:
            return
        self._started = utc_now()
        self._clock = self._last_flush = time.monotonic()
        self.status = "recording"
        try:
            self.directory.mkdir(parents=True, exist_ok=False)
            self._opened = True
            if self.events_enabled:
                self._events = (self.directory / "events.jsonl").open("x", encoding="utf-8")
            if self.audio_enabled:
                self._pcm = (self.directory / "audio.wav").open("xb")
                self._wav = wave.open(self._pcm, "wb")
                self._wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                self.flush_audio()
            self._manifest()
        except Exception as exc:
            self._mark_error(exc)
            self.close("error")

    def _mark_error(self, exc):
        """Expose a local archive failure without interrupting recognition."""
        if self.error is None:
            self.error = str(exc) or type(exc).__name__
            self.status = "error"
            LOGGER.warning("Recognition archive failed at %s: %s", self.directory, self.error)

    def _manifest(self):
        """Publish the latest manifest atomically for readers inspecting a live session."""
        value = {**self.info(), "schema_version": 1, "started_utc": self._started,
                 "ended_utc": self._ended, "complete": self.status == "completed",
                 "event_count": self._sequence, "packet_count": self._packet_count,
                 "input_audio_bytes": self._bytes, "input_samples": self._bytes // 2}
        if self.kind == "session":
            value["audio_format"] = {"encoding": "pcm_s16le", "sample_rate": 16000,
                                     "channels": 1, "scope": "sdk_input"}
        temporary = self.directory / "manifest.json.tmp"
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.directory / "manifest.json")

    def event(self, event, *, origin="internal"):
        """Write one unmodified event payload with its observed order and timestamps."""
        if self._events is None or self.error is not None:
            return
        try:
            value = {"sequence": self._sequence, "utc": utc_now(),
                     "elapsed_ms": round((time.monotonic() - self._clock) * 1000, 3),
                     "origin": origin, "event": event}
            self._events.write(json.dumps(value, ensure_ascii=False, default=str) + "\n")
            self._events.flush()
            self._sequence += 1
        except Exception as exc:
            self._mark_error(exc)

    def exception(self, operation, exc):
        """Record an operation failure without altering how it is returned to the caller."""
        self.event({"type": f"{operation}.failed", "error_type": type(exc).__name__, "message": str(exc)})

    @contextmanager
    def operation(self, name, **request):
        """Record an input operation and its result, cancellation or exception."""
        self.event({"type": f"{name}.requested", **request}, origin="input")
        result = {}
        started = time.monotonic()
        try:
            yield result
        except BaseException as exc:
            self.exception(name, exc)
            raise
        else:
            self.event({"type": f"{name}.completed", "duration_ms": round((time.monotonic() - started) * 1000, 3),
                        **result})

    def audio_packet(self, pcm):
        """Index accepted PCM and append it in input order without retaining it in memory."""
        if not self._opened or self.error is not None or self._ended is not None:
            return
        self.event({"type": "audio.received", "packet_index": self._packet_count,
                    "byte_offset": self._bytes, "audio_bytes": len(pcm), "sample_count": len(pcm) // 2},
                   origin="input")
        self._packet_count += 1
        self._bytes += len(pcm)
        try:
            if self._wav is not None:
                self._wav.writeframesraw(pcm)
                if time.monotonic() - self._last_flush >= 1:
                    self.flush_audio()
                    self._manifest()
        except Exception as exc:
            self._mark_error(exc)

    def flush_audio(self):
        """Make the current WAV readable before the recording is finalized."""
        if self._wav is not None:
            try:
                self._wav.writeframes(b"")
                self._pcm.flush()
                self._last_flush = time.monotonic()
            except Exception as exc:
                self._mark_error(exc)

    def close(self, status):
        """Finalize open files and record whether recognition completed or was interrupted."""
        if self._started is None or self._ended is not None:
            return
        self._ended = utc_now()
        self.status = "error" if self.error else status
        for name in ("_wav", "_pcm", "_events"):
            file = getattr(self, name)
            if file is not None:
                try:
                    file.close()
                except Exception as exc:
                    self._mark_error(exc)
                finally:
                    setattr(self, name, None)
        if self._opened:
            try:
                self._manifest()
            except Exception as exc:
                self._mark_error(exc)
