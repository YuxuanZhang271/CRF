# CRF

CRF provides a browser dashboard for the UR5 arm, flexible endoscope, camera preview and perception, voice commands, and session recording.

[Run](#run) · [Recording](#recording) · [Tasks](#tasks) · [Architecture](src/README.md)

## Run

Run the launcher from the repository root in the active `crf` Conda environment. The default starts the full system: native Flex driver, UR5, flexible endoscope, camera, SCOPE vision, ASR+LLM, and dashboard. Full mode requires the configured x86 Flex driver (Debug by default) and a connected camera.

The default planned-feedback mode controls physical motors. Verify the devices and workspace before launching.

```powershell
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1
```

Optional switches disable components; they can be combined:

| Switch | Effect |
|---|---|
| `-NoFlexEndo` | Do not connect the UR5 or flexible-endoscope hardware, and do not start the native Flex driver. Camera preview remains available. |
| `-NoLLM` | Do not start ASR or the language model. |
| `-NoSCOPE` | Keep camera capture and preview, but disable computer-vision inference, stage recognition, and tracking. |

Per-PC settings are in `config/flex-endo.example.json` and `config/scrub-nurse.example.json`. Copy the full flex-endo example to the ignored `config/flex-endo.local.json` to customize that PC; the launcher and app read the same profile. The scrub-nurse file is a shared-settings template until its runtime is integrated.

The profile's `flex_driver.feedback` may be `Planned`, `Encoder`, or `Simulated`. `Planned` and `Encoder` control physical Flex hardware; `Simulated` simulates Flex only—the UR5 remains physical unless `-NoFlexEndo` is used.

Open the dashboard at [http://127.0.0.1:8080](http://127.0.0.1:8080). Use **INTERRUPT** to stop motion or a task; use **Ctrl+C** in the launcher terminal to end the session.

## Recording

Press **RECORD** or `Alt+R` to start or stop a session recording. Current recordings are local to the CRF application and include camera frames, system state, commands, detections, console messages, performance readings, and microphone audio. When ASR+LLM is enabled, voice recognition also maintains its separate archive under `logs/llm/archives/`.

Run the standalone, read-only viewer from the repository root in the active `crf` environment, without starting the robot app:

```powershell
python src/utilities/recording/server.py
```

Open [http://127.0.0.1:8081/viewer](http://127.0.0.1:8081/viewer). Cross-PC recording, timestamp alignment, and communication-latency recording are planned but not yet implemented; see the [communication protocol and integration plan](communication_protocol.md).

## Tasks

The Tasks card offers Tasks 1–15. **INTERRUPT** selects Task 0; **TRACKING** selects Task 16. Voice commands use the same tasks and device requirements.

| ID | Task | Description |
|---|---|---|
| 0 | Stop | Cancel the current task and stop motion. |
| 1–2 | Go forward / backward | Advance or retract the UR5 tip. |
| 3–4 | Zoom in / out | Set digital zoom to 2× or 1×. |
| 5–8 | Look up / down / left / right | Bend Flex first, with UR5 assistance at the Flex limit. |
| 9–10 | Rotate left / right | Roll the camera. |
| 11 | Bird-eye view | Move to a level view looking 30° downward. |
| 12 | Reset | Reset Flex zero; in RCM, restore tip tilt while preserving the pivot and insertion depth. |
| 13 | Clean lens | Run the lens-cleaning sequence. |
| 14–15 | Spray water / air | Run the selected pump for three seconds. |
| 16 | Tracking | Follow the selected category using Flex and UR5 assistance. Both dashboard and voice requests require SCOPE, active RCM, calibrated Flex and a fresh observation. |

Tracking checks the hardware and Freedrive state before changing the camera target. If preparation fails, the previous target is restored unless a newer camera selection has taken over. **INTERRUPT** cancels tracking even while waiting for a fresh observation.

With `-NoFlexEndo`, robot motion tasks are unavailable. With `-NoSCOPE`, camera preview remains available but tracking and visual recognition are disabled. Normal task operation still requires the relevant devices to be ready and calibrated.
