# Shared utilities

Utilities used across robot, voice, and perception packages live here. Import them through the `utilities` package; keep device-specific behavior in its owning package.

| Folder | Contents |
|---|---|
| [mqtt_broker/](mqtt_broker/README.md) | Windows Mosquitto lifecycle, ACL, gateway heartbeat, task requests and independent STOP status |
| [scrub_stream/](scrub_stream/README.md) | WebSocket observations, simulator, ROS 2 observer and RGB-D recording |
| `runtime/` | Task coordinator, status snapshots, recording writer, diagnostics, and performance monitor |
| `recording/` | Read-only recording index, desktop viewer, and browser replay server |
| `tools/` | Model and asset preparation |
| `ui/` | Static dashboard, live-view, and recording-viewer assets |
| `config.py`, `constants.py` | Validated device-profile loading and shared invariant identifiers |

## Recording and replay

The app records local and incoming data on one Windows timeline. [The writer](runtime/status.py) saves segmented `events.jsonl` files alongside camera, RGB-D and audio files. The [viewer](recording/viewer.py) and [server](recording/server.py) read existing sessions, including schema 3, without opening robot hardware.

Schema 4 retains the existing event and media layout. In integrated mode, the following data is available for analysis directly in the recording.

| Event | What is recorded |
|---|---|
| `session_start`, `state` | Local snapshots, remote task and Stop status, MQTT and socket connections, errors, frame metadata and freshness. The initial snapshot includes cached observations such as calibration. These can predate RECORD. |
| `command`, `command_result` | Dashboard requests and HTTP results linked by ID, including Scrub Nurse task requests and speech controls. |
| `mqtt` | Control packet direction, topic, envelope, request IDs, queries, heartbeats and replies. Link changes, discovery, publish results, PUBACK and first-reply latency have separate event markers. A received packet may be unrelated or ignored. PUBACK only describes broker delivery. Check the independent task and Stop states for application outcomes. |
| `mqtt_data` | A [recording-only subscriber](recording/mqtt.py) connects to the managed broker during RECORD for `telemetry/state` and `telemetry/perception`. It saves validated arm, gripper, instrument and hand packets independently of WebSockets. External discovery-only mode and Voice Only do not start this subscriber. |
| `scrub_data`, `scrub_frame` | Accepted WebSocket packets and frame metadata with offsets into `scrub.bin`. See [wire format](scrub_stream/README.md#wire-format-and-recording). |
| `scrub_connect`, `scrub_disconnect`, `scrub_retry`, `transport_gap`, `transport_rejected` | Per-channel connection history, observed sequence gaps and rejected sample metadata. |

Use `elapsed_s` for playback. Incoming samples include Windows `received_monotonic_s` alongside the original source stamps. MQTT and WebSocket sequence numbers are independent. The clocks on the two computers can differ. Recordings contain data received while connected, with no backfill for subscription startup, outages or unpublished ROS data. Discovery signatures and authorization headers are excluded. Treat recordings as sensitive because they can include audio, images, transcripts and diagnostic text.

After successful close, `manifest.json` lists event counts, first and last sample times per transport and stream, observed missing sequences, rejected samples and local queue drops. A missing manifest can indicate a live, interrupted or older session. The timeline remains readable without it.

From the repository root in the active `crf` environment:

```powershell
python src/utilities/recording/server.py
```

Producers use `runtime/events.py` to deliver events to the recorder. A failed delivery is reported to diagnostics at most once per event type every five seconds. Those reports bypass the recording log handler. The affected event may be missing from replay. Explicit recording start and stop requests still return their own errors.

The browser viewer listens at `http://127.0.0.1:8081/viewer`. To restrict it to a single session, pass that session directory as the first argument to `server.py`.

The three camera views share one playback cursor. Each view shows its own recorded time. RGB and depth can arrive independently. A missing frame or a remote frame older than one second leaves a placeholder.

**Statistics** groups the session overview, robot snapshots and stream totals. Gaps count missing source sequences. Drops come from the local recording queue and show a dash when per-stream counts are unavailable. **Console** includes LLM activity, tasks, logs and recorded performance. The MQTT plot uses first-reply events from the preceding 60 seconds.

**Motion** shows Flex-Endo joint angles, Flex bend and roll, and Scrub Nurse joint angles in degrees. Scrub Nurse uses the recorded WebSocket arm stream when available, otherwise MQTT. Older sessions can use sampled feedback. Missing and stale readings leave gaps in the traces.

## Model preparation

`tools/prepare_models.py` stages SCOPE checkpoints and downloads configured voice models. Model settings and machine-specific paths come from the project profiles and `src/llm/settings.json`; downloaded assets remain outside Git.
