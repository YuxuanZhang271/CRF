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

The app records its local runtime timeline in segmented JSONL files, with camera/audio data stored in sidecar files. `runtime/status.py` owns collection and writing; `recording/viewer.py` and `recording/server.py` inspect recordings without opening robot hardware.

From the repository root in the active `crf` environment:

```powershell
python src/utilities/recording/server.py
```

Producers use `runtime/events.py` to deliver events to the recorder. A failed delivery is reported to diagnostics at most once per event type every five seconds. Those reports bypass the recording log handler. The affected event may be missing from replay. Explicit recording start and stop requests still return their own errors.

The browser viewer listens at `http://127.0.0.1:8081/viewer`. The [recording plan](../../PLAN.md#33-集中录制回放与时延) covers a single session on `flex-endo` with local and incoming `scrub-nurse` data.

## Model preparation

`tools/prepare_models.py` stages SCOPE checkpoints and downloads configured voice models. Model settings and machine-specific paths come from the project profiles and `src/llm/settings.json`; downloaded assets remain outside Git.
