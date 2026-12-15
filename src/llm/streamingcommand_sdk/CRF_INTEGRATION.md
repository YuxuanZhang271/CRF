# CRF integration

This directory vendors StreamingCommand `0.2.0` from commit `e489de6`
with the `20261213-streamingcommand` release settings.
[UPSTREAM_PROVENANCE.json](UPSTREAM_PROVENANCE.json) records the SHA-256 of each
supplied upstream file before CRF patches. The older
[source provenance](src/streamingcommand/assets/SOURCE_PROVENANCE.json) is retained
as historical attribution, not as hashes of the current patched runtime.

## Retained CRF extensions

- `parallel_start` and per-model `num_workers` (1–32, default four) control startup.
  Concurrent startup is cancelled and joined before owned workers are closed.
  Model integrity verification uses bounded I/O concurrency.
- UTF-8 JSON pipes and worker environments support Chinese text on Windows with
  a legacy system code page. Worker errors retain their type, traceback, input,
  and log path.
- Model loading counts are applied inside owned worker processes using the
  existing Transformers compatibility boundary. Startup timings remain available
  through `info()` for the dashboard.
- Explicit project cache paths also apply to optional Hugging Face workers.
  The local preset uses relative project snapshot paths.
- `session.started` includes the archive paths. The CRF settings enable SDK WAV
  and event storage by default. RECORD separately governs synchronized dashboard
  recordings.

CRF passes the same microphone input to its recorder and to the SDK session's
`stream()` method. In dual mode the stream consumes timestamped
primary frames and a separate input task sends reference frames through
`feed_reference()`. Both are resampled to 16 kHz and framed at 20 ms. The session stays open until outstanding dispatch jobs settle,
so the SDK event archive retains CRF decisions and acknowledgements even when
dashboard recording is off.

## Stop dispatch

The SDK emits direct acoustic Stop as a priority `command.final` with
`source=acoustic_stop` and an interrupted segment cutoff. CRF also independently
matches recognized Stop text and accepts resolved LLM Stop. All three paths
request Task 0 through CRF's shared task coordinator. The adapter invalidates
older pending dispatches, suppresses late text/LLM commands through the cutoff,
and preserves acknowledgement of an already accepted Stop. Recognition remains
active with LISTEN off, while every spoken Stop trigger requires LISTEN on.

The host records `command.stop_detected` before deciding whether each distinct
Stop may trigger a task. A per-stream `stop_id` follows the detection through
acceptance or suppression and the task dispatch outcome. It is independent of
the ASR segment ID, so early or repeated acoustic detections have separate UI
rows and acknowledgements. The host snapshot's `last_trigger` retains the path
and task of the most recent successful voice request.

The integrated dashboard retains CRF's task and detector candidate vocabulary.
The separate [Voice Only adapter](../voice_mqtt.py) maps `grab` to grasp and
`give` to grasp of the named tool followed by delivery after a matching confirmation. It tracks MQTT Stop separately from ordinary requests.
Cross-segment command continuation requires matching LISTEN generations and
task revisions for both segments. A microphone switch invalidates pending work
and opens a new session after outstanding dispatches settle.

Run the hardware-free host regressions with the `crf` environment:

```powershell
python -m unittest discover -s tests -p 'test_voice*.py' -v
python -m unittest discover -s tests -p test_portable_setup.py -v
node --test tests/test_llm.js
```

## Vendor layout

Documentation lives in `docs/`, and runnable samples and their configuration live
in `examples/`. Upstream `doc/API.md` moved to `docs/API.md`; the scripts and
configuration from upstream `example/` moved to `examples/`.
`examples/live_recognize.py` is the microphone sample; the redundant upstream
`examples/microphone.py` was removed. The unused `warmup.wav` and historical
`cantonese.wav` samples are omitted; file recognition takes a caller-supplied WAV.
The upstream provenance manifests retain their original paths and hashes.

The obsolete V17 host configuration and its step 1392 cached checkpoint are no
longer retained. The SDK model manifest and compatibility profiles remain intact.
