# Source architecture

This directory contains CRF’s application code. The supported full-system entry point is the PowerShell launcher at `flex_endo_robo/flex_endo/Start-FlexControl.ps1`; it starts the native Flex driver and then runs `app.py`. `app.py` is the composition root and is not the documented standalone launcher.

## Runtime flow

```text
Start-FlexControl.ps1
  ├─ reads config/flex-endo.local.json or its example profile
  ├─ with -VoiceOnly, runs voice_only.py and returns (external broker, no camera or local robots)
  ├─ starts the native Flex driver when FlexEndo hardware is enabled
  └─ starts app.py
       ├─ starts the local Mosquitto broker and Scrub Nurse client
       ├─ creates the UR5 relay and Flex controller
       ├─ starts camera capture and optional SCOPE inference
       ├─ starts optional ASR+LLM
       ├─ coordinates dashboard and voice tasks
       └─ records the local session
```

`-NoFlexEndo`, `-NoLLM`, and `-NoSCOPE` are one-way launch overrides: they disable components even when the profile enables them. `-NoSCOPE` retains camera preview while skipping detector and stage workers. The profile loader validates settings before the launcher starts hardware.

[Voice Only](llm/README.md#voice-only) uses its own MQTT coordinator, shared speech processing and recorder. It requires LLM enabled. Both modes accept spoken Scrub Nurse requests when LISTEN is on.

## Packages

| Folder | Responsibility | Guide |
|---|---|---|
| `flex_endo_robo/` | UR5 kinematics/RTDE, Flex control, native driver | [Flex-Endo robot](flex_endo_robo/README.md) |
| `llm/` | Local speech recognition, Stop detection, task mapping, ASR/LLM integration | [Voice service](llm/README.md) |
| `scope/` | Camera capture, YOLO detection, segmentation, stage recognition | [SCOPE vision](scope/README.md) |
| `scrub_nurse_robo/` | Original ROS 2 snapshot and separate Ubuntu update layer | [Scrub Nurse](scrub_nurse_robo/README.md) |
| `utilities/` | Shared runtime, [Windows MQTT](utilities/mqtt_broker/README.md), recording, model preparation and dashboard assets | [Utilities](utilities/README.md) |

`app.py` connects these packages through the shared task coordinator. Hardware control and safety checks remain in the robot packages; UI handlers do not execute robot work independently.

## Task entry and shutdown

The dashboard and voice service use one task coordinator. It checks tracking prerequisites before changing the camera category, waits for an observation outside the control lock and verifies the revision again before activation. The task executor manages progress. The robot control node owns RCM reset geometry, constrained servo steps and model motion.

On Ctrl+C or a server failure, the coordinator blocks new work and cancels the executor. The control node and relay stay available for the stop acknowledgement. An in-flight stop retains ownership of its confirmation. The node stops before the speech thread is joined. Dashboard session shutdown keeps its separate PolyScope Stop confirmation.

## Configuration and cross-PC work

Per-PC JSON profiles live in the repository-level `config/` directory. `utilities/config.py` loads and validates the flex-endo profile; `utilities/constants.py` contains shared identifiers and invariant choices. Copy an example to a matching `*.local.json` for machine-specific edits; those files are ignored by Git.

The dashboard receives MQTT heartbeats and task responses alongside independent [WebSocket telemetry and RGB-D](utilities/scrub_stream/README.md). The integrated WebUI and speech service route remote Reset, Grab and Give through the same coordinator and MQTT worker. Task 0 also queues a priority stop request when the broker is connected, even without a fresh heartbeat. The original controller rejects it. The updated controller requests gripper release after standstill. Local confirmation is independent of the remote result. Recordings include received streams on the Windows timeline.
