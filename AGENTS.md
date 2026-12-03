# Repository guidance

## Start here

- Read [README.md](README.md) for the system, setup, launch modes, operation, shortcuts, and tasks.
- For voice work, also read [src/llm/README.md](src/llm/README.md) and the relevant vendored SDK documentation.
- Use the source-of-truth table and validation guidance below for code and testing details.
- Keep README focused on helping users configure, run, and operate CRF. Put implementation rationale in this file or relevant code documentation.
- The shortcut and task references are consolidated into README. Update its corresponding sections when behavior changes.

## Environment and entry points

- Environment: Conda environment `crf` supplies Python, PyKDL, and PortAudio. The root `pyproject.toml` lists direct Python dependencies installed with pip alongside the local KDL parser and vendored voice SDK; see README for relative-path installation commands and CPU/CUDA wheel selection.
- Full hardware deployment: Windows, PowerShell, UR5 RTDE, native GTS Flex driver, and DirectShow camera. Ubuntu supports camera-only, arm-only, and recording workflows with Video4Linux2 capture; the native Flex driver and global keyboard hook remain Windows-only.
- Main launcher: `src/flex_endo_robo/flex_endo/Start-FlexControl.ps1`. App entry: `src/app.py`.
- Driver solution: `src/flex_endo_robo/flex_endo/FlexEndoscopeDriver.sln`; build Debug or Release **x86** with MSVC v143. Executable output: `build/Win32/<Configuration>/FlexEndoscopeDriver.exe` relative to the solution directory.
- `Planned` feedback controls physical motors. `Simulated` simulates only Flex; combine it with `-FlexOnly` to omit the UR5 connection. Camera preview still requires a camera.
- `--camera-only` connects to neither robot device. It still starts the speech service. Speech models are downloaded ahead of time and loaded from cache.
- `src/recording/server.py` and `src/recording/viewer.py` inspect saved sessions without opening hardware connections.

## Sources of truth

| Area | Files to inspect |
| --- | --- |
| Launch arguments and defaults | `Start-FlexControl.ps1`, `src/app.py` |
| Manual and RCM motion | `src/flex_endo_robo/control_node.py`, `kinematics.py` in the same directory |
| Flex capabilities and protocol | `src/flex_endo_robo/flex_endo/flex_control.py`, `flex_ipc.py`, native driver headers/source |
| Task IDs, entry, stopping, completion | `src/runtime/tasks.py` |
| Shortcuts and focus/release handling | `src/ui/keyboard.js`, `src/runtime/keyboard_listener.py`, `src/ui/dashboard.js` |
| Detector categories and camera revisions | `src/scope/yolo.py`, `src/scope/camera.py` |
| Model checkpoints and preparation | `src/tools/prepare_models.py`, `src/llm/settings.json`, `src/scope/catalog.py`, `src/scope/yolo.py` |
| Voice dispatch, gating, Stop | `src/llm/service.py`, `mapping.py`, `fast_stop.py` in the same directory |
| Recording format and replay | `src/runtime/status.py`, `src/recording/viewer.py`, `src/recording/server.py`, `src/ui/recording.*` |
| Diagnostics | `src/runtime/diagnostics.py` |

## Working conventions

- Preserve unrelated working-tree edits. Scope changes to the user's request.
- Use hardware-free validation for routine code work. Launchers and motion endpoints can operate real devices; use them only within the user's requested hardware workflow.
- Preserve stop acknowledgements, input lease expiry, calibration/capability checks, RCM validity, and locks during task/Freedrive transitions.
- Route accepted voice and dashboard tasks through the shared task coordinator. Keep task IDs synchronized with README and voice mappings.
- LISTEN gates task triggering, not recognition. Disabling LISTEN leaves active tasks running; fast spoken Stop also requires LISTEN to be on.
- Voice Stop has three independent paths: CPU acoustic detection, streaming transcript matching, and resolved LLM Stop. All pass through the shared coordinator and invalidate pending voice dispatch generations. Acoustic Stop may precede ASR segment creation; honor its interrupted segment cutoff and the current LISTEN gate. Text/LLM results remain bound to their utterance's LISTEN generation. Once accepted, a Stop must finish its acknowledgement even if LISTEN is subsequently disabled.
- Preserve CB3 Freedrive's `teachMode()` / `endTeachMode()` compatibility calls unless the supported controller requirements change.
- The pinned KDL parser uses the legacy `Joint.None` enum. `kinematics.py` adapts its non-moving joint converter for modern PyKDL's `Joint.Fixed`; retain the six-joint order and tip-speed validation when changing this compatibility boundary.
- Treat `src/llm/streamingcommand_sdk/` as vendored source; retain licenses, notices, and provenance. `dependencies/kdl_parser` is the only declared submodule; preserve the recorded commit unless an update is requested.
- Keep generated build files, caches, downloaded models, recordings, and logs out of Git. Retain the bundled YOLO weights, GTS SDK binaries, and SDK model manifest/configuration.
- Keep local and downloaded checkpoints under `models/scope/` or `models/llm/`; the bundled Test-mode detector at `models/scope/yolov8n.pt` is the tracked exception.
- Put reusable project facts here or in relevant code documentation, not transient progress reports or machine-specific session notes.

## Validation

- Run relevant Python tests using the activated `crf` Conda environment and relevant dashboard tests with Node.
- Changes to motion, stop behavior, voice dispatch, or recording need the corresponding hardware-free regression checks. Native driver changes also need appropriate x86 build/native checks when the toolchain is available.
- For documentation-only changes, check local links/anchors, executable paths, supported flags/defaults, task IDs, and shortcut mappings. Do not start hardware to validate prose.
- Use `git diff --ignore-submodules=all --check` for whitespace checks. Report any checks that could not run and their concrete cause.
