# Voice commands

CRF recognizes speech in the background after the app starts. **LISTEN** enables voice commands to trigger tasks; it does not start or stop recognition. LISTEN starts off. Turning it off does not stop a task that is already running—use **INTERRUPT** or `I`.

See the [source architecture guide](../README.md) for how the voice service fits into the app.

With LISTEN on, three independent paths request Task 0:

1. **Audio:** the CPU Zipformer detector recognizes “stop” or “停” directly from microphone audio, without waiting for ASR or the LLM.
2. **Text:** streaming ASR text containing the standalone English word “stop” or the Cantonese character “停” triggers Stop without waiting for the LLM.
3. **LLM:** a resolved, executable Stop from the command model triggers Stop even when the text detector did not match.

Every accepted Stop invalidates older pending voice commands. In the integrated dashboard the shared coordinator confirms local stopping and independently requests a [Scrub Nurse stop](../utilities/mqtt_broker/README.md#stop) when online. The voice acknowledgement covers FlexEndo only. Check the remote result separately. The original controller rejects STOP. Updated STOP requests gripper release after standstill and can drop a held tool. Text and LLM observations from the same stopped utterance are suppressed. Each distinct acoustic detection can request Stop, including before the first transcript. All three paths require LISTEN to be on; text and LLM results also require that their utterance began in the current LISTEN generation.

The LLM panel gives each Stop detection its own **Audio**, **Text**, or **LLM** row, including when no transcript exists. A detection is separate from task triggering: the row shows a Task 0 request and its acknowledgement, or the reason it did not trigger (for example, LISTEN is off or another path already handled the utterance). Distinct audio detections retain separate outcomes even if they share an ASR segment. **Last voice trigger** shows the recognition path and task of the most recent successful voice request; later suppressed detections do not replace it.

## Prepare voice models

From the repository root, activate the `crf` Conda environment. Python dependencies are declared in the root `pyproject.toml` and the vendored SDK's own `pyproject.toml`:

```powershell
conda activate crf
python src/utilities/tools/prepare_models.py --skip-scope
```

This downloads the configured ASR, language, VAD, and command models, plus optional clarification-speech models, into `models/llm/`. The default release uses V25 compact LoRA ASR, the scrub-nurse ASR output adapter, the V6.2.1 step 1631 command model, and the CPU `endoscope-320r` Zipformer Stop detector. Allow about 12 GB for the complete model setup. Prepare models before starting the app; model downloads are not needed during normal operation.

To carry prepared models to another computer, copy the complete project together with `models/`, including the full `models/llm/hub/` directory structure. The cache path is relative to `settings.json`, so changing the project location or drive letter does not require a cache-path change. Keep model files on that drive rather than links to another computer's user cache. Downloaded models are ignored by Git and must be copied separately from a fresh checkout. Install the Python environment on the destination computer before running CRF.

To check the voice environment without downloading models:

```powershell
$env:PYTHONPATH = "$PWD\src\llm\streamingcommand_sdk\src"
python -m streamingcommand.cli --config src/llm/settings.json doctor
```

## Configure

The default settings are in `src/llm/settings.json`. The `asr.device` and `command.device` settings default to `auto`. If loading both models at once uses too much memory, set `parallel_start` to `false` and restart the app. You can lower `asr.num_workers` and `command.num_workers` if model loading strains the computer; both default to four.

The default candidates include both robots and the Test/Full detector targets. Command CUDA graphs remain disabled by default.

## Integrated voice control

With LISTEN on, speech can request real Scrub Nurse actions even with `-NoFlexEndo`. The integrated app uses its existing dashboard coordinator and MQTT connection. No separate Voice Only process is needed.

| Say | Destination | Request |
| --- | --- | --- |
| Reset or Reset endoscope | FlexEndo | Local reset, runtime ID 12 |
| Reset scrub nurse | Scrub Nurse | Remote Index 1 |
| Grab forceps | Scrub Nurse | Index 17, grasp the named tool |
| Give me forceps | Scrub Nurse | Index 18, reuse the same tool if held or grab it if empty, then deliver after matching confirmation |

Use a supported tool name from the list below. The remote gateway must be online and idle when the utterance starts. The coordinator checks LISTEN, local and remote task revisions, Freedrive and pending stops before reserving the task. A queued voice request is shown in the voice panel. Check the Scrub Nurse panel for the gateway result. A rejected remote reset never falls back to a local reset.

## Voice Only

Use the [standalone broker](../utilities/mqtt_broker/standalone/README.md) on a trusted network and launch from the repository root.

```powershell
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1 -VoiceOnly
```

This mode skips the local robot, camera and managed broker. It requires ASR+LLM. **INTERRUPT** or `I` requests remote Stop independently of LISTEN. A successful publication does not confirm standstill. The session recorder saves audio and speech/MQTT events.

`-VoiceOnly` runs a dedicated WebUI with the shared speech service and audio recorder. It recognizes both sets of intents and dispatches only the remote tasks below. All three Stop paths invalidate pending speech and request a remote Stop when connected. The ROS controller in this checkout lacks Stop support. Verify the deployed gateway and controller before use. LISTEN gates outgoing actions, while recognition and local audio archiving continue.

| Task ID | Resolved slots | MQTT action | Target |
| --- | --- | --- | --- |
| 0 | stop | stop | null |
| 1 | reset + scrub nurse | move_to_startup_pose | null |
| 17 | grab + supported tool | grasp | Tool ID |
| 18 | give + supported tool | grasp, then deliver | Tool ID for grasp, null for delivery |

Voice Only includes the task index in `data.taskId`. “Grab forceps” only requests a grasp. “Give me forceps” starts with the same grasp. Only a matching, successful response with the requested tool and `ACTUATOR_ACK` or `TOOL_CONFIRMED` permits delivery under a new request ID. A Stop, timeout, loss of connection or unknown outcome cancels the follow-up, including after a late grasp response.

Grab and Give both require one of surgical clip, curved grasper, forceps, gauze, laparoscopic scissors, mayo scissors, needle holder and straight grasper. Commands with no target or ordinary scissors stay local.

`voice_mqtt.py` uses the [deployed gateway protocol](../scrub_nurse_robo/ros2_ws/communication_protocol.md) and the broker address in the flex-endo profile. Start the broker separately. The existing broker ACL uses `voice-host` for heartbeats. The client publishes commands and queries under `/device/scrub-nurse/v1/` and subscribes to responses and heartbeats. Connected indicates a broker subscription only. The client discards ordinary commands until it receives a scrub-nurse heartbeat and again after 90 seconds without one. Commands carry a five-second TTL. A valid Stop takes priority on a compatible gateway even if it arrives late.

Stop bypasses heartbeat and task holds. Each new Stop gets its own UUID. The latest Stop and the original task are queried independently. After four seconds without confirmation (12 seconds after a matching RUNNING / RELEASING), the client marks Stop unconfirmed and continues querying. Within a gateway process, ordinary motion stays blocked until the latest Stop reports SUCCEEDED / OK with [standstill and gripper release evidence](../utilities/mqtt_broker/README.md#stop). After a gateway restart, a matching UNKNOWN / STOP_SESSION_ENDED reply ends the old Stop hold without confirming motion or release. Canceling the original task or manually clearing its hold cannot acknowledge Stop.

For ordinary actions the client queries the original request ID without resending the action. It stops polling after 15 seconds without an initial response, after 60 seconds without new progress following ACCEPTED or RUNNING, or on NOT_FOUND or UNKNOWN. An unknown outcome blocks ordinary actions. A matching late terminal response clears the hold. Otherwise, turn LISTEN off, check at the remote controller that the robot is idle with no action queued, then choose **Confirm remote idle**. This clears only the local hold.

## Microphones

The LLM panel lists input devices on the PC running CRF. Choose **Single mic** or **Dual mic**, select **Primary** and, in dual mode, a distinct **Reference** input. Use **Apply** while idle. Use two physical microphones even if Windows lists the same device under several audio APIs. Switching starts a fresh recognition archive and clears unfinished speech. Models stay loaded and LISTEN keeps its setting. Panel selections last until the app restarts.

To persist the startup selection, edit the voice section of the complete `config/flex-endo.local.json` profile. Set `microphone` and `reference_microphone` to unambiguous PortAudio input names and `dual_mic` to `true`. A null primary uses the system default. Single mode is the default for older profiles. A missing or unavailable reference falls back to primary-only input. The panel displays the fallback. Reapply after reconnecting an unplugged device.

The panel warns after three seconds of digital silence on the primary input. Check the transmitter, receiver and mute settings. The warning clears when the signal returns and does not affect LISTEN or Stop processing.

Place the primary near the speaker and the reference where it picks up room noise. The SDK compares both signals to gate speech and acoustic Stop detections. It does not subtract a waveform. Only the primary is transcribed and saved in the SDK and dashboard audio recordings. A silent reference can recover automatically. Verify detection with representative background noise before relying on a new microphone arrangement.

## Voice archives

CRF saves voice archives by default whenever the microphone recognition service runs, including while **RECORD** or **LISTEN** is off. Each `logs/llm/archives/session-<ID>/` directory contains `audio.wav` (the complete 16 kHz mono input), `events.jsonl`, and `manifest.json`. The LLM panel shows the session path when recognition starts. The event file includes SDK recognition events and CRF application events, including the Stop path, task dispatch results, and suppressed commands.

Set `recording.enabled` to `false` in the selected voice settings and restart CRF to disable the independent WAV. `recording.events` controls the event file. Dashboard **RECORD** controls the separate synchronized camera, state, and audio recording under `recordings/`.

ASR+LLM runs locally on the flex-endo PC. Its settings file and microphone defaults come from `config/flex-endo.local.json` (or the example profile); an unset microphone uses the system default. The standard launcher starts the service by default; pass `-NoLLM` to disable it. `-NoFlexEndo` leaves camera and voice available without connecting the UR5 or Flex hardware. Remote Scrub Nurse controls remain independent. `-NoSCOPE` disables vision inference but keeps camera preview and voice operation.

## Troubleshooting

- If models are missing, run `python src/utilities/tools/prepare_models.py --skip-scope` again, then restart CRF.
- If the microphone is unavailable or the transcript is empty, check the selected input device and the operating system's microphone permission.
- If a voice command is rejected, read the transcript and task result in the LLM panel. Check device readiness and the requirements for that task.
- Integrated voice commands use the same task and target requirements as the dashboard. Tracking a surgical category requires Full perception mode; tracking a Test-mode object requires Test mode.

## Source layout

`service.py` integrates the vendored SDK with CRF; `mapping.py` and `fast_stop.py` handle task vocabulary and transcript Stop matching. `microphones.py` supplies the paired input. `settings.json` selects the current voice models. Downloaded checkpoints live under `models/llm/`, outside the source tree.

The vendored SDK keeps its [API and integration documentation](streamingcommand_sdk/docs/API.md) in `streamingcommand_sdk/docs/` and runnable samples in `streamingcommand_sdk/examples/`. See [CRF integration](streamingcommand_sdk/CRF_INTEGRATION.md) for local extensions and upstream provenance.
