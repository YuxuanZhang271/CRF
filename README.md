# CRF

CRF provides a browser dashboard for a UR5 arm, a flexible endoscope, camera perception, and voice commands.

[Setup](#setup) · [Configure](#configure) · [Run](#run) · [Operate](#operate) · [Keyboard shortcuts](#keyboard-shortcuts) · [Tasks](#tasks) · [Record and replay](#record-and-replay)

![CRF control dashboard](imgs/dark_webui.png)

## Setup

Use Windows and PowerShell for the full hardware setup with the native GTS Flex driver. Ubuntu supports camera-only, arm-only, and recording workflows; camera capture uses Video4Linux2 instead of DirectShow. Run the commands below from the repository root.

### 1. Create the environment

Use Conda on Windows x64 or Ubuntu x86_64. Conda supplies Python and the native PyKDL and PortAudio libraries; pip reads the direct Python dependencies from `pyproject.toml`.

```sh
git submodule update --init --checkout dependencies/kdl_parser
conda create -n crf -c conda-forge python=3.12 pip "python-orocos-kdl=1.5.*" "portaudio>=19,<20"
conda activate crf
```

Choose the PyTorch wheels for the destination device. For CPU:

```sh
python -m pip install "torch>=2.11,<2.12" "torchvision>=0.26,<0.27" "torchaudio>=2.11,<2.12" --index-url https://download.pytorch.org/whl/cpu
```

For an NVIDIA device compatible with CUDA 13.0, replace the index URL with `https://download.pytorch.org/whl/cu130`. Use a wheel index and compatible PyTorch versions appropriate to other devices. Existing environments with compatible PyTorch already installed can skip this step.

Install the local KDL parser, vendored voice SDK, and application dependencies together, using relative paths:

```sh
python -m pip install -e ./dependencies/kdl_parser -e "./src/llm/streamingcommand_sdk[speech,zipformer-stop]" -e .
```

Use the same pip command after editing `pyproject.toml`. Conda does not read `pyproject.toml` directly; pip installs its Python dependencies into the activated Conda environment. On Ubuntu, OpenCV may also require the system packages `libgl1` and `libglib2.0-0`.

Recreate the Python environment for each operating system; copy the complete `models/` directory to reuse checkpoints. Model cache paths in voice settings are relative to that settings file, and default assets, recordings, and logs are located from the checkout, so changing the drive letter or mount point requires no path edits. Relative command-line paths are resolved from the current directory; the examples assume the repository root.

### 2. Prepare models

If Gastro28 weights are already in `models/scope/`:

```powershell
python src/tools/prepare_models.py
```

To copy and verify the weights from the supplied handoff package, provide its `assets` directory:

```powershell
python src/tools/prepare_models.py --scope-source handoff/assets
```

Preparation checks the paired vision models and downloads the pinned voice models, including optional clarification speech models, into `models/`. Allow about 12 GB of storage. Run preparation before starting CRF. To prepare voice models only, use `--skip-scope`; to prepare or verify only vision models, use `--skip-llm`.

Full perception mode uses these files under `models/scope/`:

| Model | Required |
| --- | --- |
| `gastro28_yolo26m_seg.pt` | Yes |
| `YOLO26m_CausalMSTCN_fold0.pt` | Yes, unless using TeCNO instead |
| `YOLO26m_TeCNO_fold0.pt` | Optional alternative temporal model |

The segmentation and temporal models must be the supplied compatible pair. The bundled Test-mode detector is `models/scope/yolov8n.pt`. Missing Full-mode weights do not prevent camera preview; use Test mode instead.

### 3. Build the Flex driver

Physical and simulated Flex control both require the native driver. Install Visual Studio 2022 with **Desktop development with C++**, **MSVC v143**, and a Windows SDK. Open:

```text
src/flex_endo_robo/flex_endo/FlexEndoscopeDriver.sln
```

Build **Debug | x86**. The launcher expects `src/flex_endo_robo/flex_endo/build/Win32/Debug/FlexEndoscopeDriver.exe`. For a Release build, pass `-Configuration Release` when launching. Camera-only and arm-only modes do not need the Flex driver.

## Configure

### Launcher options

| Option | Default | Description |
| --- | --- | --- |
| `-RobotIp` | `192.168.1.10` | UR5 network address. |
| `-Feedback` | `Planned` | `Encoder`, `Planned`, or `Simulated`. |
| `-FlexOnly` | Off | Run Flex without connecting to the UR5. |
| `-Configuration` | `Debug` | Select the Debug or Release driver build. |
| `-Port` | `8080` | Dashboard port. |
| `-CameraRollOffsetDeg` | `0` | Camera roll correction, from −180° to 180°. |
| `-GasPort` | `COM4` | Gas-controller serial port. |
| `-WaterVelocity` | `30` | Water-pump velocity; nonzero, from −30 to 30. |

`Planned` controls physical motors using planned positions without encoder verification. `Encoder` uses encoder feedback. `Simulated` simulates Flex motion only; a full-system launch with this option still connects to the real UR5.

Example:

```powershell
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1 -RobotIp 192.168.1.10 -Feedback Encoder -Port 8081 -GasPort COM5
```

### Camera, perception, and voice options

`src/app.py` accepts `--robot-ip`, `--camera-index`, `--port-web`, `--model`, `--surgical-model`, and `--temporal-model`. It also accepts `--llm-config PATH` and `--microphone NAME`. Use `--temporal-model models/scope/YOLO26m_TeCNO_fold0.pt` to select the optional TeCNO model. Custom Test-mode models must support the dashboard's Test categories. For example:

```powershell
python src/app.py --camera-only --camera-index 1 --port-web 8081
```

Test mode is the default and uses the bundled detector for person, bottle, cup, banana, and chair. Choose **Test mode** in the dashboard to switch between Test and Full perception. Full mode enables Gastro28 surgical detection and stage recognition; use the paired files listed in [Setup](#2-prepare-models). The **FLOW** control changes how displayed detections are visually refined; it does not change the selected target categories.

Voice settings are in `src/llm/settings.json`. The default microphone is the server PC's system microphone; use `--microphone` to select another device. See [voice setup](src/llm/README.md) for model preparation and voice options.

## Run

Activate `crf` before each session. Stop the current session before starting another.

### Full system

Connect the UR5, GTS controller, and camera:

```powershell
conda activate crf
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1 -RobotIp 192.168.1.10 -Feedback Encoder
```

Open the dashboard at [http://127.0.0.1:8080](http://127.0.0.1:8080). The launcher starts the Flex driver, UR5 connection, camera, and dashboard.

### Flex only

```powershell
.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1 -FlexOnly -Feedback Simulated
```

This omits the UR5 and simulates Flex motion. The camera is still a real device, and the native driver is still required.

### Camera only

```powershell
python src/app.py --camera-only
```

This runs camera preview, perception, recording, and digital zoom without connecting to either robot. The speech service also starts.

### Arm only

```powershell
python src/app.py --arm-only
```

This connects to the UR5 but uses modeled Flex rather than the Flex driver. Camera preview still requires a camera.

### Stop

Use **INTERRUPT** or press `I` to stop motion or a task while keeping the dashboard open. Press `Ctrl+C` in the launcher terminal to end the session.

## Operate

1. Check the dashboard device status and console; wait for required devices to become ready.
2. Set motion limits and speeds, then click **APPLY**. Calibrate Flex to establish its zero position.
3. Choose **Linear** for arm translation or **RCM** for motion around a captured remote center. Select RCM before coordinated look tasks, tracking, or an RCM tip reset.
4. Hold a dashboard direction button or motion key to jog; release it to stop. Select a task for continuous movement or a procedure.
5. Use **INTERRUPT** whenever you need to stop a task. If TASK shows Error, check the console and interrupt before retrying.

### Freedrive and special movements

With devices stationary, controls released, and Task 0 selected, click **FREEDRIVE** to guide the UR5 by hand. Click again to hold the current pose, or use INTERRUPT. You can also hold `Alt+Shift+F`; releasing any of those keys requests exit. Check the tool payload and center of gravity on the pendant before Freedrive. Losing dashboard focus or its heartbeat ends Freedrive.

**BIRD-EYE** moves to a level view looking 30° down. **PULL OUT** requires two presses: prepare the zero pose, check scope straightness and the withdrawal path, then confirm within 30 seconds. Active RCM and ready devices are required.

### Tracking and stage recognition

Select a detection category, calibrate Flex, and enable UR5 RCM before starting **TRACKING** or pressing `Alt+T`. The button indicates tracking, waiting for a target, or motion limits. Press TRACKING again or use INTERRUPT to stop. Use INTERRUPT before changing perception mode during tracking, then select a new target.

The stage card is active in Full mode and inactive in Test mode. Collapse or expand it from its heading; recognition continues while the card is collapsed.

### Live view and performance

Click **Open live view ↗** to show the camera and stage card in a separate tab. This view follows perception mode and zoom but does not send robot commands. The **Performance** card displays server CPU, RAM, and GPU readings; it is independent of recording.

### Voice commands

Press **LISTEN** or `Alt+L` to enable voice task triggering, then try “move forward,” “look left,” “zoom in,” or “track the bottle.” Recognition remains active when LISTEN is off, but commands do not trigger tasks. With LISTEN on, three independent paths can request Task 0: direct audio detection of “stop” or “停,” Stop detected in the recognized text, and a resolved Stop from the command model. The first accepted Stop invalidates older pending voice commands. The LLM panel labels each Stop detection **Audio**, **Text**, or **LLM** and shows whether Task 0 was requested, accepted, or suppressed, with the reason. **Last voice trigger** identifies the recognition path and task of the most recent successful voice request. Turning LISTEN off does not stop a task that is already running; use INTERRUPT.

## Keyboard shortcuts

Hold motion, zoom, and Freedrive keys. Other shortcuts activate once per press.

| Action | Keys |
| --- | --- |
| UR5 up / down / left / right | `↑` / `↓` / `←` / `→` |
| UR5 forward / backward | `]` / `[` |
| Flex look up / down / left / right | `W` / `S` / `A` / `D` |
| Flex roll clockwise / counterclockwise | `R` / `F` |
| BIRD-EYE | `Alt+B` |
| PULL OUT | `Alt+P` |
| INTERRUPT | `I` |
| Toggle TRACKING | `Alt+T` |
| Toggle RECORD | `Alt+R` |
| Toggle Linear / RCM | `Alt+M` |
| Hold FREEDRIVE | `Alt+Shift+F` |
| Zoom in / out | `=` / `-` |
| Toggle LISTEN | `Alt+L` |

Shortcuts work while the dashboard has focus. Editing a form suspends them. Leaving the page or switching applications releases held motion, zoom, and Freedrive.

## Tasks

The Tasks card offers Tasks 1–15. INTERRUPT selects Task 0; TRACKING selects Task 16. Voice commands use the same tasks and device requirements.

| ID | Task | Description |
| --- | --- | --- |
| 0 | Stop | Cancel the current task and stop motion. |
| 1–2 | Go forward / backward | Advance or retract the UR5 tip. |
| 3–4 | Zoom in / out | Set digital zoom to 2× or 1×. |
| 5–8 | Look up / down / left / right | Bend Flex first, with UR5 assistance at the Flex limit. |
| 9–10 | Rotate left / right | Roll the camera. |
| 11 | Bird-eye view | Move to a level view looking 30° downward. |
| 12 | Reset | Reset Flex zero; in RCM, restore tip tilt while preserving the pivot and insertion depth. |
| 13 | Clean lens | Run the lens-cleaning sequence. |
| 14–15 | Spray water / air | Run the selected pump for three seconds. |
| 16 | Tracking | Follow the selected category using Flex and UR5 assistance. |

Tasks lock manual robot controls. Continuous tasks stay selected until stopped, replaced, or failed. Completed one-shot tasks return to Stop. Flex-only mode cannot run Tasks 1, 2, 11, or 16. Tracking requires calibrated Flex, active RCM when the UR5 is connected, and fresh camera observations. Pump tasks require the Flex driver and ready outputs.

## Record and replay

Press **RECORD** or `Alt+R` to start or stop recording. Sessions are saved under `recordings/` in five-minute segments. The recording includes camera images, system state, commands, detections, console messages, performance readings, and microphone audio. Audio is recorded even while LISTEN is off; RECORD controls storage independently of voice triggering.

Voice recognition also saves its own microphone audio, recognition events, and voice task outcomes in `logs/llm/archives/session-<ID>/`, even while RECORD is off. The voice settings control this separate archive. See [voice recording settings](src/llm/README.md#voice-archives).

Open the in-dashboard viewer at [http://127.0.0.1:8080/viewer](http://127.0.0.1:8080/viewer). To view recordings without starting the robot app:

```powershell
conda activate crf
python src/recording/server.py
# Optionally select one session:
python src/recording/server.py recordings/SESSION_ID --port 8081
```

Open [http://127.0.0.1:8081/viewer](http://127.0.0.1:8081/viewer). For desktop playback or plot export:

```powershell
python src/recording/viewer.py recordings/SESSION_ID
python src/recording/viewer.py recordings/SESSION_ID --output activity.png
python src/recording/viewer.py recordings/SESSION_ID --summary
```

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Driver executable missing | Build the selected Debug/Release x86 configuration. |
| Launcher asks for the environment | Run `conda activate crf` in the same terminal. |
| Driver already running | Stop the previous control session before relaunching. |
| Camera unavailable | Check the camera connection and index; try camera-only mode. |
| Voice models unavailable | Run `python src/tools/prepare_models.py --skip-scope`. |
| Full mode unavailable | Check the paired Gastro28 files in `models/scope/`; use Test mode for camera preview. |
| Task refused or controls locked | Check device readiness, calibration, RCM requirements, Freedrive state, and the console; then interrupt before retrying. |
