# Repository guidance

## Start here

- Read [README.md](README.md) for the supported launcher and recording. See [TASKS.md](TASKS.md) for the HYBRID voice command list.
- Read [src/README.md](src/README.md) for source architecture and the component guides.
- For voice work, also read [src/llm/README.md](src/llm/README.md) and the relevant vendored SDK documentation.
- Use the source-of-truth table and validation guidance below for code and testing details.
- Keep README focused on the supported launcher and recording. Put implementation rationale in this file or relevant code documentation.
- Keep the task table in TASKS.md. Document any differences between its Index and runtime IDs there. Do not reintroduce removed README sections unless requested.

## Environment and entry points

- Environment: Conda environment `crf` supplies Python, PyKDL, and PortAudio. The root `pyproject.toml` lists direct Python dependencies installed with pip alongside the local KDL parser and vendored voice SDK.
- Full hardware deployment: Windows, PowerShell, UR5 RTDE, native GTS Flex driver, and DirectShow camera. The supported user launcher is `src/flex_endo_robo/flex_endo/Start-FlexControl.ps1`; `src/app.py` is its internal web-app backend.
- Launcher switches: `-NoFlexEndo` disables UR5 and Flex hardware, `-NoLLM` skips ASR+LLM, and `-NoSCOPE` keeps camera preview but disables CV inference.
- Driver solution: `src/flex_endo_robo/flex_endo/FlexEndoscopeDriver.sln`; the default profile uses Debug **x86**, built with MSVC v143. The profile may select Release. Executable output: `build/Win32/<Configuration>/FlexEndoscopeDriver.exe` relative to the solution directory.
- The default launcher runs planned feedback on physical hardware. `-NoFlexEndo` skips both UR5 and Flex connections and does not start the native driver. Camera preview still requires a camera. Remote Scrub Nurse controls remain independent.
- With `-NoFlexEndo`, the app connects to neither robot device. Unless disabled with `-NoLLM`, the speech service still starts. Speech models are downloaded ahead of time and loaded from cache.
- `src/utilities/recording/server.py` and `src/utilities/recording/viewer.py` inspect saved sessions without opening hardware connections.

## Sources of truth

| Area | Files to inspect |
| --- | --- |
| Launch switches and device settings | `Start-FlexControl.ps1`, `src/utilities/config.py`, `src/utilities/constants.py`, `config/*.example.json`, `src/app.py` |
| Manual and RCM motion | `src/flex_endo_robo/control_node.py`, `kinematics.py` in the same directory |
| Flex capabilities and protocol | `src/flex_endo_robo/flex_endo/flex_control.py`, `flex_ipc.py`, native driver headers/source |
| Task IDs, entry, stopping, completion | `src/utilities/runtime/tasks.py` |
| Shortcuts and focus/release handling | `src/utilities/ui/keyboard.js`, `src/utilities/runtime/keyboard_listener.py`, `src/utilities/ui/dashboard.js` |
| Detector categories and camera revisions | `src/scope/yolo.py`, `src/scope/camera.py` |
| Camera capture and intrinsics | `src/scope/capture.py`, `src/scope/intrinsics.py`, `src/scope/calibrate/`, `src/scope/README.md` |
| Model checkpoints and preparation | `src/utilities/tools/prepare_models.py`, `src/llm/settings.json`, `src/scope/catalog.py`, `src/scope/yolo.py` |
| Voice dispatch, gating, Stop | `src/llm/service.py`, `mapping.py`, `fast_stop.py` in the same directory |
| Recording format and replay | `src/utilities/runtime/status.py`, `src/utilities/recording/viewer.py`, `src/utilities/recording/server.py`, `src/utilities/ui/recording.*` |
| MQTT broker, Dashboard tasks and ROS 2 gateway | [Windows MQTT](src/utilities/mqtt_broker/README.md), `src/utilities/mqtt_broker/client.py`, `session.py`, [remote sources](src/scrub_nurse_robo/README.md) |
| Diagnostics | `src/utilities/runtime/diagnostics.py` |

## Working conventions

- Preserve unrelated working-tree edits. Scope changes to the user's request.
- Use hardware-free validation for routine code work. Launchers and motion endpoints can operate real devices; use them only within the user's requested hardware workflow.
- Preserve stop acknowledgements, input lease expiry, calibration/capability checks, RCM validity, and locks during task/Freedrive transitions.
- Route accepted voice and dashboard tasks through the shared task coordinator. Keep runtime IDs synchronized with voice mappings and the runtime notes in TASKS.md.
- The Windows app manages Mosquitto. The WebUI and LISTEN-gated integrated speech share TaskCoordinator.select_scrub for remote tasks 1, 17 and 18. Only an explicit scrub nurse target selects remote Reset. Give requires a confirmed matching grasp before delivery. Do not treat gateway heartbeat as arm feedback or local Stop as remote acknowledgement. Task 0 queues an independent priority STOP request when online. The original gateway can return BUSY and the controller rejects unsupported actions. Test the Windows adapter with loopback and simulated peers. Preserve the original ROS 2 source copy without importing it, configuring its dependencies or running its tests. Full telemetry and centralized recording remain planned.
- Keep the PowerShell launcher as the documented entry point. Its public switches are `-NoFlexEndo`, `-NoLLM`, and `-NoSCOPE`; `src/app.py` remains an internal backend. `-NoSCOPE` must leave camera preview operational while avoiding detector and stage-inference workers; tracking must be rejected when SCOPE is disabled.
- `-NoLLM` must skip ASR+LLM startup and leave the dashboard's LISTEN control disabled without treating the intentionally disabled service as a runtime failure.
- Load editable device settings from complete JSON profiles in `config/`; prefer the matching `*.local.json` override when present and keep those local files gitignored. The PowerShell launcher and Python app must resolve the same profile. Keep `src/utilities/constants.py` for shared identifiers and invariant choices, not per-machine addresses or ports; preserve motion safety bounds in code.
- LISTEN gates task triggering, not recognition. Disabling LISTEN leaves active tasks running; fast spoken Stop also requires LISTEN to be on.
- Voice Stop has three independent paths: CPU acoustic detection, streaming transcript matching, and resolved LLM Stop. All pass through the shared coordinator and invalidate pending voice dispatch generations. Acoustic Stop may precede ASR segment creation; honor its interrupted segment cutoff and the current LISTEN gate. Text/LLM results remain bound to their utterance's LISTEN generation. Once accepted, a Stop must finish its acknowledgement even if LISTEN is subsequently disabled.
- Preserve CB3 Freedrive's `teachMode()` / `endTeachMode()` compatibility calls unless the supported controller requirements change.
- The pinned KDL parser uses the legacy `Joint.None` enum. `kinematics.py` adapts its non-moving joint converter for modern PyKDL's `Joint.Fixed`; retain the six-joint order and tip-speed validation when changing this compatibility boundary.
- Treat `src/llm/streamingcommand_sdk/` as vendored source; retain licenses, notices, and provenance. `dependencies/kdl_parser` is the only declared submodule; preserve the recorded commit unless an update is requested.
- Keep generated build files, caches, downloaded models, recordings, and logs out of Git. Retain the GTS SDK binaries and SDK model manifest/configuration.
- Keep local and downloaded checkpoints under `models/scope/` or `models/llm/`. Keep the Test-mode detector at `models/scope/yolov8n.pt` local and ignored.
- Put reusable project facts here or in relevant code documentation, not transient progress reports or machine-specific session notes.

## Validation

- Run relevant Python tests using the activated `crf` Conda environment and relevant dashboard tests with Node.
- Changes to motion, stop behavior, voice dispatch, or recording need the corresponding hardware-free regression checks. Native driver changes also need appropriate x86 build/native checks when the toolchain is available.
- For documentation-only changes, check local links/anchors, executable paths, supported flags/defaults, task IDs, and shortcut mappings. Do not start hardware to validate prose.
- Use `git diff --ignore-submodules=all --check` for whitespace checks. Report any checks that could not run and their concrete cause.
