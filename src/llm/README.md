# Voice interaction

The dashboard preloads the speech and command models in its background thread
when `Start-FlexControl.ps1` starts the app. Recognition then runs continuously
through the server computer's system microphone, with task triggering initially
disabled. **LISTEN** or **Alt+L** toggles task triggering only. Models, microphone,
recognition session, and command memory stay active until app shutdown. Turning
LISTEN off does not interrupt an already-running task; use **INTERRUPT** to stop it.

With LISTEN enabled, the standalone English word **stop** is detected directly
in streaming ASR partials and finals, case-insensitively. It triggers Task 0
without waiting for LLM parsing. Each utterance triggers once; a Stop invalidates
older in-flight commands so delayed results cannot restart motion. Words such as
`stopwatch` and `stopping` do not match. Reaction still depends on the ASR producing
the word and on hardware stop acknowledgements. Stop remains subject to LISTEN.

Transcription previews update in place. Command utterances are highlighted and
show I/T/P slots, clarification questions, and task acceptance or rejection.
The LLM and TASK chips in the bottom status bar show concise states. Detailed
messages, input representations, worker log paths, and tracebacks appear in the
LLM console and the main console. Server diagnostics also print in the launcher
terminal. Browser messages are forwarded to the terminal even when RECORD is off.
The LLM card grows vertically with the available space, like the main console.
The time beside LISTEN counts model loading seconds, then retains the total
duration once ASR and LLM are ready. It uses server startup timing, includes
resource verification/warmup, survives dashboard reloads and LISTEN toggles,
and reports a frozen elapsed time if loading fails or is cancelled. Each new
loading attempt resets the timer; speech/command errors after readiness do not.

Each app run creates `logs/crf_YYYYMMDD_HHMMSS_microseconds_PID.log`, using Hong Kong
start time. The UTF-8 file contains warnings, errors, tracebacks, and start/end
markers independently of RECORD. Python warnings and unhandled worker-thread
errors are captured as well. Informational messages stay in the terminal and UI.

A single command-parse error marks LLM status as Error and rejects that turn,
while keeping recognition and model workers active. A subsequent successful
command result clears the error. Fatal audio/model failures still stop the stream
and report their traceback.

The `llm-interaction` thread owns the recognizer's asyncio loop. StreamingCommand
owns its ASR and LLM worker processes. Recognized commands enter the same
`TaskCoordinator` as task buttons. Partials, unresolved results, duplicates,
expired trigger generations, and commands overtaken by a task change do not start
tasks. Speech begun while triggering was disabled is never executed on re-enable.

From the repository root, with `crf` activated:

```powershell
python -m pip install -r src/llm/requirements.txt
python src/tools/prepare_models.py --skip-scope
python src/llm/streamingcommand_sdk/example/recognize.py
python src/llm/streamingcommand_sdk/example/live_recognize.py
```

To inspect or download only the configured SDK resources without the optional
Kokoro files:

```powershell
python -m streamingcommand.cli --config src/llm/settings.json doctor
python -m streamingcommand.cli --config src/llm/settings.json download
```

The requirements pin the CUDA 13.0 PyTorch/TorchVision/TorchAudio 2.11 package
set and the installed speech stack. `environment.yaml` includes this file.
`settings.json` retains the archive's pinned model revisions, V17 Cantonese ASR,
clarification-hybrid command model, original recognition logic, and disabled
CUDA graphs. Its `cache_dir` places SDK downloads under `models/llm/`; the
preparation utility also caches the optional Kokoro clarification-speech weights
there. The model manifest describes approximately 11.5 GB of core voice-model
downloads, in addition to the optional speech synthesizer.
The SDK validates pinned model file sizes and SHA-256 hashes.

Test mode's person/bottle/cup/banana/chair target candidates and Full mode's
Gastro28 surgical names are included alongside the original candidates. Dispatch
resolves named targets against the active mode's category registry. Surgical
targets require Full mode; test objects require Test mode. `track` with target
`none` uses the category currently selected in the dashboard. A perception mode
change clears that selection and cancels pending preparation for an old camera
revision. Mode switching is blocked while Task 16 is active.

Voice tracking selects the requested category, confirms motion has stopped, then
waits up to two seconds for fresh inference for that exact camera revision before
activating Task 16. The wait releases the motion lock and is canceled by Stop,
INTERRUPT, LISTEN being disabled, or a changed category. A fresh frame with no
visible target starts the normal Waiting for target state. Camera failures and
timeouts report their cause without starting tracking.

App options: `--llm-config PATH` selects another SDK JSON configuration and
`--microphone NAME` selects an input device by name. LISTEN starts off.

The app's `settings.json` enables `parallel_start`. ASR and LLM start
concurrently in their existing isolated processes. The CPU language workers
also load alongside the ASR engine and each other. Resource verification uses
at most four concurrent file-checking threads, with all pinned sizes and SHA-256
hashes still checked on every startup. All model warmups finish before the
recognizer is ready. `asr.num_workers` and `command.num_workers` default to **4**
each (valid range 1–32) and control only Transformers weight-loading threads;
they do not create inference engines or accelerate the language helpers, verification, imports,
or warmup. More threads need not reduce startup time. Set `parallel_start` to
`false` for sequential startup if simultaneous loading uses too much memory.
Restart the app after changing settings. Startup seconds (total, resource
resolution/verification, and each backend), worker settings, and worker log
paths appear in model-ready diagnostics and recordings. Performance depends
on storage, CPU and available memory; no fixed speedup is assumed. Use the
hardware-free [loading benchmark](../../docs/DEVELOPMENT.md#voice-loading-benchmark)
to compare worker counts on your PC. The app and native ASR worker select this
checkout's vendored SDK, so a stale editable install pointing at another copy
cannot override it.

Transformers **5.23.0**, pinned by CRF, already loads asynchronously and uses an
internal `core_model_loading.GLOBAL_WORKERS` limit (normally four). The vendored
worker-local compatibility helper sets that limit before loading; the former
`HF_ENABLE_PARALLEL_LOADING` / `HF_PARALLEL_LOADING_WORKERS` variables do not
control this version. The helper warns if a future runtime removes this limit.
An explicit `HF_DEACTIVATE_ASYNC_LOAD` environment override still takes priority.

Recordings include `llm` events with the original SDK event type, segment and
revision, local receive timestamp, audio-stream origin, parsed slots, and task
dispatch results. RECORD also saves the microphone PCM passed to ASR as mono
16 kHz PCM16 WAV, including silence, independently of LISTEN. This is resampled
input, not the original device sampling format. Audio chunk indexes carry stream
IDs, source sample positions, sample counts and a monotonic stream origin shared
with speech events. The clock estimates the first PCM block's start from its
receive time minus duration; it is not a hardware ADC clock. Current voice state,
model identities/timings and the JSON settings are retained when recording starts
mid-stream. Camera/state storage remains JSONL/MJPEG, with additive schema v2
media references. See [recording coverage](../../docs/DEVELOPMENT.md#recording-and-diagnostics).

`streamingcommand_sdk/` is vendored from the supplied CRF-LLM archive. Its Apache
license, notices, model provenance, and documentation are retained. Downloaded
model weights stay in the ignored project-local `models/llm/` cache and are not
included in the repository.

The dashboard opens cached models offline. Run the download command before
starting the app; missing weights produce an actionable error. Downloads occur outside
the control session so a network outage cannot hold up robot-app shutdown.

Worker JSON pipes explicitly use UTF-8 and command requests use ASCII JSON
escapes. This avoids Windows GBK decoding corrupting Mandarin/Cantonese input
before it reaches the tokenizer, regardless of the launcher's Python UTF-8 mode.
