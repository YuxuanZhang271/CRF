# CRF

CRF provides a browser dashboard for the UR5 arm, flexible endoscope, camera preview and perception, voice commands, and session recording.

[Run](#run) · [Recording](#recording) · [Voice commands](TASKS.md) · [Architecture](src/README.md)

## Run

Run the launcher from the repository root in the active `crf` Conda environment. The default starts the full system: native Flex driver, UR5, flexible endoscope, camera, SCOPE vision, ASR+LLM, and dashboard. Full mode requires the configured x86 Flex driver (Debug by default) and a connected camera.

The default planned-feedback mode controls physical motors. Verify the devices and workspace before launching.

```powershell
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1
```

Optional switches disable components; they can be combined:

| Switch | Effect |
|---|---|
| `-NoFlexEndo` | Do not connect the UR5 or flexible-endoscope hardware, and do not start the native Flex driver. Camera preview remains available. Remote Scrub Nurse controls are independent. |
| `-NoLLM` | Do not start ASR or the language model. |
| `-NoSCOPE` | Keep camera capture and preview, but disable computer-vision inference, stage recognition, and tracking. |

Per-PC settings are in `config/flex-endo.example.json` and `config/scrub-nurse.example.json`. Copy the full flex-endo example to the ignored `config/flex-endo.local.json` to customize that PC; the launcher and app read the same profile. By default the dashboard starts the local MQTT broker and discovers [Scrub Nurse streams](src/utilities/scrub_stream/README.md). See [Windows MQTT](src/utilities/mqtt_broker/README.md) for pairing and [Scrub Nurse](src/scrub_nurse_robo/README.md) for the separate Ubuntu source tree.

The profile's `flex_driver.feedback` may be `Planned`, `Encoder`, or `Simulated`. `Planned` and `Encoder` control physical Flex hardware; `Simulated` simulates Flex only—the UR5 remains physical unless `-NoFlexEndo` is used.

Open the dashboard at [http://127.0.0.1:8080](http://127.0.0.1:8080). **INTERRUPT** stops FlexEndo and requests a Scrub Nurse stop when online. **Remote STOP opens the gripper after standstill. A held instrument may drop. Check the remote result separately.** Use **Ctrl+C** in the launcher terminal to end the local session.

## Recording

Press **RECORD** or `Alt+R` to start or stop a session recording. Current recordings are local to the CRF application and include camera frames, system state, commands, detections, console messages, performance readings, and microphone audio. During streaming, RECORD also saves received Scrub Nurse observations, RGB and lossless depth. When ASR+LLM is enabled, voice recognition also maintains its separate archive under `logs/llm/archives/`.

Run the standalone, read-only viewer from the repository root in the active `crf` environment, without starting the robot app:

```powershell
python src/utilities/recording/server.py
```

Open [http://127.0.0.1:8081/viewer](http://127.0.0.1:8081/viewer). Use the Scrub-Nurse tab to replay observations alongside the local session.
