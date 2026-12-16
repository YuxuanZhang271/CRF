# CRF

CRF provides a browser dashboard for the UR5 arm, flexible endoscope, camera preview and perception, voice commands, and session recording.

[Run](#run) · [Recording](#recording) · [Voice commands](TASKS.md) · [Architecture](src/README.md)

## Run

### Windows

Run the launcher from the repository root in the active `crf` Conda environment. The default starts the full system: native Flex driver, UR5, flexible endoscope, camera, SCOPE vision, ASR+LLM, and dashboard. Full mode requires the configured x86 Flex driver (Debug by default) and a connected camera.

The default planned-feedback mode controls physical motors. Verify the devices and workspace before launching.

```powershell
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1
```

Use the first three switches in any combination or select the dedicated voice launcher mode.

| Switch | Effect |
|---|---|
| `-NoFlexEndo` | Do not connect the UR5 or flexible-endoscope hardware, and do not start the native Flex driver. Camera preview remains available. Remote Scrub Nurse controls are independent. |
| `-NoLLM` | Do not start ASR or the language model. |
| `-NoSCOPE` | Keep camera capture and preview, but disable computer-vision inference, stage recognition, and tracking. |
| `-VoiceOnly` | Run speech, recording and Scrub Nurse MQTT without the local robots, camera or managed broker. Requires LLM enabled and conflicts with `-NoLLM`. |

Per-PC settings are in `config/flex-endo.example.json` and `config/scrub-nurse.example.json`. Copy the full flex-endo example to the ignored `config/flex-endo.local.json` to customize that PC; the launcher and app read the same profile. The integrated dashboard starts the local MQTT broker and automatically discovers [Scrub Nurse streams](src/utilities/scrub_stream/README.md#start-both-systems). After the [one-time Ubuntu setup](src/utilities/scrub_stream/README.md#ubuntu-deployment), the ROS launch command starts the observer. See [Windows MQTT](src/utilities/mqtt_broker/README.md) for pairing and [Scrub Nurse](src/scrub_nurse_robo/README.md) for the separate Ubuntu source tree.

The profile's `flex_driver.feedback` may be `Planned`, `Encoder`, or `Simulated`. `Planned` and `Encoder` control physical Flex hardware; `Simulated` simulates Flex only—the UR5 remains physical unless `-NoFlexEndo` is used.

Open the dashboard at [http://127.0.0.1:8080](http://127.0.0.1:8080). **INTERRUPT** (or the dashboard’s only shortcut, `I`) stops FlexEndo and requests a Scrub Nurse stop when online. **Updated STOP opens the gripper after standstill. A held instrument may drop. The original controller rejects STOP. Verify the remote result separately.** Use **Ctrl+C** in the launcher terminal to end the local session.

For [Voice Only](src/llm/README.md#voice-only), use a separate [broker](src/utilities/mqtt_broker/standalone/README.md) matching the profile. LISTEN starts off. Turning it on allows real remote commands. **INTERRUPT** or `I` requests remote Stop even with LISTEN off. Check the remote result separately. Turning LISTEN off or closing Voice Only does not send Stop.

```powershell
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1 -VoiceOnly
```

### Ubuntu (Scrub-Nurse)

Use the [updated workspace](src/scrub_nurse_robo/README.md#updated-workspace) after deployment review. This example selects MediaPipe. Test mode can move the arm.

```bash
cd ~/CRF/src/scrub_nurse_robo/updated_ws

source /opt/ros/humble/setup.bash
source install/setup.bash

export SN_WORKSPACE_DIR="$PWD"
export SN_MODEL_PATH="$HOME/CRF/models/scrub-nurse/yolo26-obbpose-cadaver.pt"
export SN_MQTT_USERNAME=scrub-nurse
export SN_MQTT_PASSWORD="$(cat ~/CRF/config/scrub-nurse.mqtt.secret)"

ros2 launch sn_bringup full_system.launch.py \
    robot_ip:=169.254.81.250 mqtt_host:=192.168.31.59 mqtt_port:=1883 \
    start_mic:=false hand_backend:=mediapipe operation_mode:=test
```

## Recording

Press **RECORD** to start a session and **STOP REC** to save it. Integrated recordings include local camera frames, system state, commands and results, detections, console messages, performance readings, and microphone audio. The managed broker adds Scrub Nurse MQTT requests, replies, heartbeats, timing, and available telemetry. [WebSocket streams](src/utilities/scrub_stream/README.md) add observations, RGB, and lossless depth independently. Check [manifest.json](src/utilities/README.md#recording-and-replay) in the saved session for stream counts, gaps, and recorder drops.

Voice Only saves microphone audio and speech/MQTT events. When ASR+LLM is enabled, voice recognition also maintains its separate archive under `logs/llm/archives/`.

Run the standalone, read-only viewer from the repository root in the active `crf` environment, without starting the robot app:

```powershell
python src/utilities/recording/server.py
```

Open [http://127.0.0.1:8081/viewer](http://127.0.0.1:8081/viewer), select a session below the camera views and press **Load**. Flex-Endo, Scrub Nurse RGB and depth share the playback timeline. Use **Statistics** for the session overview and stream totals, **Console** for speech, tasks, logs and performance, and **Motion** for both arms and Flex bend and roll.
