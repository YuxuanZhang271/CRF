"""Persistent engines, single-owner streaming sessions and asynchronous events."""
import asyncio
from collections import deque
from contextlib import aclosing, suppress
import copy
import time
from pathlib import Path
from ._runtime.asr_profiles import COMPACT_LORA_PROFILE, ENGLISH_POSITION_PROFILE, GLOBAL_POSITION_PROFILE, WATER_COMMAND_PROFILE
from .config import ACOUSTIC_STOP_BACKENDS, CLARIFICATION_MODELS, StreamingConfig
from .recording import RecognitionArchive
from .workers.command_water import filter_transcript


class StreamingCommand:
    def __init__(self, config=None, *, config_path=None, asr_backend=None, command_backend=None):
        """Require a config object or JSON path and take ownership of any injected backends."""
        if config_path is not None:
            if config is not None:
                raise ValueError("Choose either config or config_path")
            config = Path(config_path)
        if config is None:
            raise ValueError("Recognition configuration is required. Pass config_path=... or an explicit StreamingConfig.")
        self.config = StreamingConfig.load(config) if isinstance(config, (str, Path)) else config
        self.asr = asr_backend
        self.commands = command_backend
        self._lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._session = None
        self._closed = False
        self._ready = False
        self._startup_seconds = self._resource_seconds = None
        self._zipformer_stop = None
        self._acoustic_stop_override = None
        self._archive = RecognitionArchive(self.config, "runtime")
        self._archive_status = "completed"

    @classmethod
    async def initialize(cls, config_path=None, *, config=None):
        """Start a recognizer with an explicit configuration and return the ready instance."""
        return await cls(config, config_path=config_path).start()

    async def start(self):
        """Resolve and start the owned backends once, unwinding both if initialization fails."""
        async with self._start_lock:
            if self._closed:
                raise RuntimeError("Runtime is closed; create a new instance")
            if self._ready:
                return self
            started = time.perf_counter()
            self._archive.start()
            self._archive.event({"type": "runtime.starting", "asr_profile": self.config.asr.profile,
                                 "command_model": self.config.command.model})
            try:
                if self.asr is None:
                    from .backends import build_backends
                    self.asr, self.commands = await build_backends(self.config)
                self._resource_seconds = time.perf_counter() - started
                if self.acoustic_stop_backend == "zipformer":
                    await self._load_zipformer_stop()
                async def start_backend(backend):
                    backend_started = time.perf_counter()
                    await backend.start()
                    backend.status["startup_seconds"] = time.perf_counter() - backend_started
                backends = [b for b in (self.asr, self.commands) if b is not None]
                if self.config.parallel_start:
                    from ._runtime.startup import start_together
                    await start_together(*(start_backend(b) for b in backends))
                else:
                    for backend in backends:
                        await start_backend(backend)
                self._startup_seconds = time.perf_counter() - started
                self._ready = True
                self._archive.event({"type": "runtime.ready", "status": self.info()})
            except BaseException as exc:
                self._archive_status = "interrupted" if isinstance(exc, asyncio.CancelledError) else "error"
                self._archive.exception("runtime.start", exc)
                await self._close()
                raise
        return self

    async def __aenter__(self):
        """Start the recognizer and return the ready instance for an async context."""
        return await self.start()

    async def __aexit__(self, exc_type, exc, traceback):
        """Close the recognizer when the caller leaves the async context."""
        if exc is not None:
            self._archive_status = "interrupted" if isinstance(exc, asyncio.CancelledError) else "error"
            self._archive.exception("runtime.context", exc)
        await self.close()

    async def close(self):
        """Wait for any in-progress startup before releasing the recognizer's resources."""
        async with self._start_lock:
            await self._close()

    async def _close(self):
        """Release the active session and both backends while the lifecycle lock is held."""
        if self._closed:
            return
        self._closed = True
        self._ready = False
        try:
            try:
                if self._session is not None:
                    await self._session.close()
            finally:
                self._zipformer_stop = None
                try:
                    if self.asr is not None:
                        await self.asr.close()
                finally:
                    if self.commands is not None:
                        await self.commands.close()
        except BaseException as exc:
            self._archive_status = "error"
            self._archive.exception("runtime.close", exc)
            raise
        finally:
            self._archive.event({"type": "runtime.closed", "status": self._archive_status})
            self._archive.close(self._archive_status)

    def info(self):
        """Return a detached snapshot of readiness and backend status without starting models."""
        return {"implementation": "streamingcommand", "ready": self._ready,
                "startup_seconds": self._startup_seconds, "resource_seconds": self._resource_seconds,
                "acoustic_stop_backend": self.acoustic_stop_backend,
                "acoustic_stop_model": self.acoustic_stop_model,
                "archive": self._archive.info(),
                "asr": copy.deepcopy(self.asr.status) if self.asr else None,
                "command": copy.deepcopy(self.commands.status) if self.commands else None}

    @property
    def acoustic_stop_backend(self):
        if self.commands is None or not self.config.command.enabled:
            return "off"
        return self._acoustic_stop_override or self.config.command.acoustic_stop_mode

    @property
    def acoustic_stop_model(self):
        if self.acoustic_stop_backend == "zipformer":
            return getattr(self._zipformer_stop, "model_id", None)
        return None

    async def _load_zipformer_stop(self):
        if self._zipformer_stop is None:
            from ._runtime.zipformer_stop import ZipformerStop
            self._zipformer_stop = await asyncio.to_thread(ZipformerStop, self.config)

    async def switch_acoustic_stop(self, backend):
        """Select the acoustic stop backend for subsequent sessions while idle."""
        if backend not in (*ACOUSTIC_STOP_BACKENDS, "off"):
            raise ValueError("Unknown acoustic stop backend")
        await self.start()
        with self._archive.operation("runtime.acoustic_stop", backend=backend) as result:
            async with self._start_lock:
                if self._closed:
                    raise RuntimeError("Runtime is closed; create a new instance")
                if self.commands is None or not self.config.command.enabled:
                    raise RuntimeError("Command parsing is disabled")
                if self._lock.locked():
                    raise RuntimeError("Close the active audio session before switching acoustic stop")
                async with self._lock:
                    if backend == "zipformer":
                        await self._load_zipformer_stop()
                    self._acoustic_stop_override = backend
                    result.update(backend=backend, model=self.acoustic_stop_model)
        return backend

    def session(self, *, candidates=None, history=None, vad=None, interval_ms=None,
                endpoint_ms=None, max_segment_ms=None, recognition_logic=None):
        """Create a PCM session whose optional timing and recognition settings override the recognizer
        defaults.
        """
        return CommandStream(self, candidates=candidates, history=history, vad=vad,
                             interval_ms=interval_ms, endpoint_ms=endpoint_ms,
                             max_segment_ms=max_segment_ms, recognition_logic=recognition_logic)

    async def switch_model(self, model):
        """Select a supported command model while idle and resolve its configured checkpoint before loading
        it.
        """
        await self.start()
        with self._archive.operation("runtime.switch_model", model=model) as record:
            if self.commands is None:
                raise RuntimeError("Command parsing is disabled")
            if self._lock.locked():
                raise RuntimeError("Close the active audio session before switching models")
            async with self._lock:
                if self.config.command.recognition_logic == "semantic-pair":
                    if model not in CLARIFICATION_MODELS:
                        raise ValueError("Semantic-pair recognition requires a clarification model")
                if model not in self.commands.specs:
                    raise ValueError(f"Command model is not configured: {model}")
                if model != self.commands.status["model_id"]:
                    from .resources import ModelStore
                    store = ModelStore.from_config(self.config)
                    checkpoint = await asyncio.to_thread(store.ensure, model)
                    self.commands.specs[model].update(
                        checkpoint=str(checkpoint), checkpoint_source=store.source(model))
                result = await self.commands.switch(model)
                record["result"] = result
                return result

    async def stream(self, source, *, candidates=None, history=None):
        """Consume PCM16 mono16k source and yield independent transcript/command events."""
        async with aclosing(self._stream(source, candidates, history, {"kind": "pcm_stream"})) as events:
            async for event in events:
                yield event

    async def _stream(self, source, candidates, history, source_info):
        """Drive the shared session and attach the input source to its archive."""
        session = self.session(candidates=candidates, history=history)
        session._source = source_info
        async with session, aclosing(session.stream(source)) as events:
            async for event in events:
                yield event

    async def listen(self, *, device=None, candidates=None, history=None):
        """Convert microphone input into PCM and yield transcript and command events."""
        from .audio import microphone
        source = {"kind": "microphone", "device": device}
        async with aclosing(self._stream(microphone(device), candidates, history, source)) as events:
            async for event in events:
                yield event

    async def transcribe_file(self, path, *, realtime=True, candidates=None, history=None):
        """Decode and resample a file to the streaming format, optionally feeding it in real time."""
        from .audio import audio_file
        source = {"kind": "file", "path": str(Path(path).expanduser().absolute()), "realtime": realtime}
        async with aclosing(self._stream(audio_file(path, realtime=realtime), candidates, history, source)) as events:
            async for event in events:
                yield event

    async def parse(self, text, *, candidates=None, history=None):
        """Parse one text turn outside an audio session, using the supplied candidates and history."""
        await self.start()
        pool = (candidates or self.commands.default_candidates) if self.commands is not None else candidates
        with self._archive.operation("text.parse", text=text, candidates=pool, history=history) as record:
            if self.commands is None:
                raise RuntimeError("Command parsing is disabled")
            if self._lock.locked():
                raise RuntimeError("A streaming session is active; use its feedback API")
            async with self._lock:
                result = await self.commands.parse(text, pool, history)
                record["result"] = result
                return result


class StreamingASR(StreamingCommand):
    """ASR-only convenience API, with the identical audio and lifecycle interfaces."""
    def __init__(self, config=None, **kwargs):
        """Use the same configuration interface as StreamingCommand with command inference disabled."""
        super().__init__(copy.deepcopy(config), **kwargs)
        self.config.command.enabled = False


class CommandStream:
    def __init__(self, owner, *, candidates=None, history=None, vad=None, interval_ms=None,
                 endpoint_ms=None, max_segment_ms=None, recognition_logic=None):
        """Validate one session's timing overrides and allocate its bounded output queue."""
        self.owner = owner
        self.candidates, self.history, self.vad = candidates, history, vad
        config = owner.config
        self.interval_ms = config.interval_ms if interval_ms is None else interval_ms
        self.endpoint_ms = config.endpoint_ms if endpoint_ms is None else endpoint_ms
        self.max_segment_ms = config.max_segment_ms if max_segment_ms is None else max_segment_ms
        self.recognition_logic = config.command.recognition_logic if recognition_logic is None else recognition_logic
        if (any(type(value) is not int for value in (self.interval_ms, self.endpoint_ms, self.max_segment_ms))
                or min(self.interval_ms, self.endpoint_ms) < 20
                or not self.interval_ms <= self.max_segment_ms <= config.max_pending_audio_ms):
            raise ValueError("Invalid streaming intervals or audio buffer capacity")
        self.queue = asyncio.Queue(maxsize=owner.config.event_queue_size)
        self._priority = deque()
        self._event_ready = asyncio.Event()
        self._delivered_history = {}
        self.audio = self.commands = None
        self._stop_detector = None
        self._started = self._closed = self._finished = False
        self._owns_lock = False
        self._consumer = False
        self._failure = None
        self._producer = None
        self._completed = False
        self._archive = RecognitionArchive(config, "session", runtime_id=owner._archive.id)
        self._source = {"kind": "pcm_session"}

    @property
    def archive(self):
        """Return the archive paths and current status once this session has started."""
        return self._archive.info()

    def record_application_event(self, event):
        """Archive an application decision without publishing it as an SDK event."""
        if self._started and not self._closed:
            self._archive.event(event, origin="application")

    async def __aenter__(self):
        """Start this audio session before accepting PCM from its caller."""
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        """Release this session's queues and ownership when leaving the async context."""
        if exc is not None and exc is not self._failure and not isinstance(exc, GeneratorExit):
            self._failure = exc
            self._archive.exception("session.context", exc)
        await self.close()

    async def start(self):
        """Claim the recognizer, select its endpoint and command policies, and emit the effective session
        settings.
        """
        if self._started:
            return
        await self.owner.start()
        if self.owner._lock.locked():
            raise RuntimeError("Only one active audio session is supported")
        await self.owner._lock.acquire()
        self._owns_lock = True
        self.owner._session = self
        self._archive.start()
        self.owner._archive.event({"type": "runtime.session_opened", "session_id": self._archive.id,
                                   "archive": self.archive})
        self._archive.event({"type": "session.opened", "source": self._source, "status": self.owner.info()})
        try:
            from ._runtime.streaming import StreamingSession
            from ._runtime.endpoint_commit_bounded import BoundedYueEndpointCommitSession
            from ._runtime.endpoint_mixed_pause import ClosedUtteranceEndpointSession, MixedLeadInEndpointSession
            from ._runtime.session_profiles import endpoint_policy
            from ._runtime.command_stream import CommandSession
            from ._runtime.semantic_pair import PairedCommandSession, validate_logic
            logic = validate_logic(self.recognition_logic if self.owner.commands is not None else "original", self.owner.commands)
            if self.owner.commands is not None:
                kind = PairedCommandSession if logic == "semantic-pair" else CommandSession
                self.commands = kind(self.owner.commands, self._emit, self.candidates or self.owner.commands.default_candidates, self.history)
                self._delivered_history = copy.deepcopy(self.commands.history)
            commit_policy = endpoint_policy(self.owner.asr, self.endpoint_ms)
            kind = BoundedYueEndpointCommitSession if commit_policy["continuation_enabled"] else StreamingSession
            if "mixed_pause_limit_ms" in commit_policy:
                kind = MixedLeadInEndpointSession
            if commit_policy.get("endpoint_closure_veto"):
                kind = ClosedUtteranceEndpointSession
            self.audio = kind(self.owner.asr, self._transcript, interval_ms=self.interval_ms,
                endpoint_ms=self.endpoint_ms, max_segment_ms=self.max_segment_ms, vad=self.vad)
            stop_backend = self.owner.acoustic_stop_backend
            if stop_backend == "zipformer":
                self._stop_detector = self.owner._zipformer_stop.stream()
            elif stop_backend == "template":
                from ._runtime.acoustic_stop import AcousticStop
                self._stop_detector = AcousticStop(self.owner.config.command.acoustic_stop_templates)
            if self._stop_detector is not None:
                self.audio.observe_frame = self._detect_stop
            await self.audio.start()
            self._started = True
            await self._emit({"type": "session.started", "sample_rate": 16000, "implementation": "streamingcommand",
                              "interval_ms": self.interval_ms, "endpoint_ms": self.endpoint_ms,
                              "max_segment_ms": self.max_segment_ms, "endpoint_commit": commit_policy,
                              "recognition_logic": logic, "archive": self.archive,
                              "acoustic_stop": stop_backend != "off",
                              "acoustic_stop_backend": stop_backend})
            self._archive.event({"type": "session.settings",
                                 "candidates": self.commands.candidates if self.commands else self.candidates,
                                 "history": self.commands.history if self.commands else self.history})
        except BaseException as exc:
            self._failure = exc
            self._archive.exception("session.start", exc)
            await self.close()
            raise

    async def _emit(self, event):
        """Queue an event with backpressure while the audio session is still open."""
        if not self._closed:
            self._archive.event(event, origin="emitted")
            await self._enqueue(event)

    async def _enqueue(self, event):
        """Wake the event reader after adding an item to the normal queue."""
        await self.queue.put(event)
        self._event_ready.set()

    def _detect_stop(self, frame, end_sample):
        match = self._stop_detector.step(frame)
        if match is None:
            return False
        if len(self._priority) >= self.queue.maxsize:
            raise BufferError("Event consumer cannot keep up with acoustic stop intents")
        segment = self.audio._next_id - 1
        end_ms = end_sample / 16
        stop_backend = self.owner.acoustic_stop_backend
        if stop_backend == "zipformer":
            text = match["label"]
            timing = {"audio_end_ms": end_ms}
            diagnostics = match
        else:
            template, distance, frame_count = match
            text = template.split(" ")[0]
            timing = {"audio_start_ms": end_ms - 20 * frame_count, "audio_end_ms": end_ms}
            diagnostics = {"template": template, "distance": distance}
        history = copy.deepcopy(self._delivered_history)
        self.audio.interrupted_through = segment
        self.commands.interrupt(segment, history)
        event = {
            "type": "command.final", "source": "acoustic_stop", "priority": "immediate",
            "segment_id": segment, "interrupted_through_segment_id": segment,
            "revision": 0, "is_final": True, "command": "Y", "status": "EXECUTE",
            "execute": True, "resolved": True, "slots": {"I": "stop", "T": "none", "P": "none"},
            "text": text, "backbone_calls": 0, "scores": {}, **timing,
            "acoustic_stop_backend": stop_backend, "acoustic_match": diagnostics,
            "history": history, "history_after": copy.deepcopy(history),
            "candidate_version": self.commands.candidate_version,
        }
        self._archive.event(event, origin="emitted")
        self._priority.append(event)
        self._event_ready.set()
        return True

    async def _transcript(self, event):
        """Publish an ASR update and pass eligible transcript events to the command scheduler."""
        if self.owner.asr.status.get('asr_profile') in (WATER_COMMAND_PROFILE, ENGLISH_POSITION_PROFILE,
                                                       GLOBAL_POSITION_PROFILE, COMPACT_LORA_PROFILE):
            event = filter_transcript(event)
        await self._emit(event)
        if self.commands and event.get("type") in {"transcript.partial", "transcript.final"}:
            self.commands.submit(event)

    async def feed(self, pcm):
        """Accept whole PCM16 samples or raise when queued audio or events exceed their limits."""
        try:
            if not self._started or self._closed or self._finished:
                raise RuntimeError("Audio session is not accepting input")
            if not isinstance(pcm, bytes) or len(pcm) % 2:
                raise ValueError("Expected little-endian PCM16 mono16k bytes")
            if len(pcm) > self.owner.config.max_pending_audio_ms * 32:
                raise BufferError("Audio packet exceeds the configured buffer capacity")
            # Backpressure is explicit. Audio is never silently dropped.
            pending = sum(len(job.pcm) for job in self.audio._finals)
            if self.audio._outgoing.qsize() > self.owner.config.event_queue_size:
                raise BufferError("Event consumer cannot keep up; stop or consume events faster")
            if pending + len(pcm) > self.owner.config.max_pending_audio_ms * 32:
                raise BufferError("ASR cannot keep up with incoming audio; stop or pace the source")
            self._archive.audio_packet(pcm)
            await self.audio.feed(pcm)
        except BaseException as exc:
            self._archive.exception("audio.feed", exc)
            raise

    async def feedback(self, text, clarification_id):
        """Send a text answer to the current clarification without running ASR."""
        with self._archive.operation("feedback", text=text, clarification_id=clarification_id):
            if self.commands is None:
                raise RuntimeError("Command parsing is disabled")
            await self.commands.feedback(text, clarification_id)

    async def clear_memory(self):
        """Clear pending clarification state through the command scheduler when command parsing is enabled.
        """
        with self._archive.operation("memory.clear"):
            if self.commands is None:
                raise RuntimeError("Command parsing is disabled")
            await self.commands.clear_memory()

    def configure_candidates(self, candidates):
        """Replace the current candidate pool and return its new revision."""
        with self._archive.operation("candidates.configure", candidates=candidates) as record:
            if self.commands is None:
                raise RuntimeError("Command parsing is disabled")
            result = self.commands.configure(candidates)
            record["result"] = result
            return result

    async def finish(self):
        """Drain final ASR and command results before enqueueing completion and end-of-stream."""
        if self._finished:
            return
        self._finished = True
        with self._archive.operation("session.finish"):
            try:
                await self.audio.finish()
                if self.commands:
                    await self.commands.finish()
                self._archive.flush_audio()
                await self._emit({"type": "session.completed"})
                await self._enqueue(None)
                self._completed = True
            except BaseException as exc:
                self._failure = exc
                raise

    async def fail(self, exc):
        """Store an input failure so the event consumer receives it after queued events."""
        self._failure = exc
        self._archive.exception("session.input", exc)
        await self._enqueue(None)

    async def stream(self, source):
        """Feed PCM and yield events while the caller owns the open session."""
        if not self._started or self._closed or self._finished or self._producer is not None:
            raise RuntimeError("An idle, open audio session is required")

        async def receive():
            try:
                async for pcm in source:
                    await self.feed(pcm)
                await self.finish()
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                await self.fail(exc)
            finally:
                if hasattr(source, "aclose"):
                    await source.aclose()

        receiver = self._producer = asyncio.create_task(receive())
        try:
            async with aclosing(self.events()) as events:
                async for event in events:
                    yield event
        finally:
            receiver.cancel()
            with suppress(asyncio.CancelledError):
                await receiver

    async def events(self):
        """Yield queued events to one consumer and surface any source failure at end-of-stream."""
        if self._consumer:
            raise RuntimeError("Only one event consumer is supported")
        self._consumer = True
        try:
            while not self._closed:
                if self._priority:
                    yield self._priority.popleft()
                    continue
                if self.queue.empty():
                    self._event_ready.clear()
                    await self._event_ready.wait()
                    continue
                event = self.queue.get_nowait()
                if event is None:
                    if self._failure:
                        raise self._failure
                    return
                if event["type"].startswith("command.") and "segment_id" in event:
                    if self.commands and event["segment_id"] <= self.commands.interrupted_through:
                        self._archive.event({"type": "event.discarded", "reason": "acoustic_stop",
                                             "event_type": event["type"], "segment_id": event["segment_id"],
                                             "revision": event.get("revision")})
                        continue
                    if event["type"] in {"command.final", "command.feedback"}:
                        self._delivered_history = copy.deepcopy(event["history_after"])
                yield event
        finally:
            self._consumer = False

    async def close(self):
        """Cancel the input producer, unblock publishers, and release only this session's recognizer claim.
        """
        if self._closed:
            return
        self._closed = True
        try:
            if self._producer is not None and self._producer is not asyncio.current_task():
                self._producer.cancel()
                with suppress(asyncio.CancelledError):
                    await self._producer
        except BaseException as exc:
            self._failure = exc
            self._archive.exception("session.producer_close", exc)
            raise
        finally:
            await self._release()

    async def _release(self):
        """Finalize the archive and release the active-session lock even after cancellation."""
        # Draining the queue releases publishers when the consumer stops early.
        unread = self.queue.qsize() + len(self._priority)
        while not self.queue.empty():
            self.queue.get_nowait()
        self._priority.clear()
        self._event_ready.set()
        try:
            try:
                if self.audio:
                    await self.audio.close()
            finally:
                if self.commands:
                    await self.commands.close()
        except BaseException as exc:
            self._failure = exc
            self._archive.exception("session.close", exc)
            raise
        finally:
            if self._failure is not None and not isinstance(self._failure, asyncio.CancelledError):
                status = "error"
            else:
                status = "completed" if self._completed and self._failure is None else "interrupted"
            self._archive.event({"type": "session.closed", "status": status, "unread_queue_items": unread})
            self._archive.close(status)
            self._stop_detector = None
            if self._owns_lock:
                self.owner._archive.event({"type": "runtime.session_closed", "session_id": self._archive.id,
                                           "status": status, "archive": self.archive})
                self._owns_lock = False
                self.owner._session = None
                self.owner._lock.release()
