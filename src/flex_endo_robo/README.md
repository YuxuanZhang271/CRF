# Flex-Endo robot control

This package connects the UR5 arm and flexible-endoscope mechanism to the CRF application.

## Components

- `control_node.py` coordinates manual motion, jog leases, task execution, and cached robot state.
- `kinematics.py` provides URDF-based forward/inverse kinematics and RCM validation.
- `ur5_rtde_server.py` owns the UR5 RTDE connection and the local relay used by the app.
- `flex_endo/` contains the Flex client/control layer and the native `FlexEndoscopeDriver`.
- `flex_endo/Start-FlexControl.ps1` is the supported full-system launcher; it loads the shared flex-endo profile before starting hardware.

See the [source architecture guide](../README.md) and the root [Run instructions](../../README.md#run).

## KDL startup check

The launcher checks KDL imports before starting the native driver when FlexEndo is enabled. The relay still validates the URDF chains and six-joint order before connecting to the robot. Tip-speed limiting requires this check.

An editable install can keep the previous checkout path after the project moves. With PyKDL installed in `crf`, install the pinned local parser from the repository root as a regular package.

```powershell
conda activate crf
python -m pip install --no-index --no-deps --no-build-isolation --force-reinstall ./dependencies/kdl_parser
python -m unittest discover -s tests -p test_kinematics_compat.py
```

## Hardware and settings

The default profile is `config/flex-endo.example.json`; create `config/flex-endo.local.json` for PC-specific settings. The profile controls the robot address, relay port, URDF/RCM geometry, Flex driver build and feedback mode, gas COM port, water velocity, and camera calibration.

The launcher defaults to Debug | x86 and Planned feedback. Planned feedback controls physical motors. `-NoFlexEndo` skips both the UR5 connection and the Flex driver; it is not an arm-only or Flex-only mode.

Build the native driver from `FlexEndoscopeDriver.sln` with MSVC v143. The selected profile’s build setting determines the expected executable under `flex_endo/build/Win32/<Configuration>/`.

Motion/task state transitions must continue through the shared task coordinator. Preserve stop acknowledgements, leases, calibration/capability checks, RCM validity, and control locks when changing this package.
