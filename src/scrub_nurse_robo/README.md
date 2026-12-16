# Scrub Nurse on Ubuntu

[ros2_ws/src](ros2_ws/src/) is the original ROS 2 snapshot at revision `326c2d7411f2f398a33a4fa9ab102518c72f3d3b`. [updates/src](updates/src/) contains the 191 added or changed package files from the CRF-scrub-nurse archive marked `99a4f1de25c9a24cb0d74fc0fd939989a382b761`, including the previously omitted detector Python modules and YAML. [prepare_workspace.py](prepare_workspace.py) combines them into a separate ignored `updated_ws` with the same source layout. Windows does not import the ROS packages. Keep site credentials, vendor binaries and checkpoints local.

**Review before hardware deployment.** The [updated STOP](ros2_ws/communication_protocol.md#stop) requests gripper release after standstill even without a recorded grasp. A held instrument may drop. This differs from the earlier hold requirement in [PLAN.md](../../PLAN.md). The original controller rejects STOP. A local acknowledgement cannot verify the remote result.

## Updated workspace

Use a complete checkout on Ubuntu. Put `hand_landmarker.task` and `yolo26-obbpose-cadaver.pt` in `models/scrub-nurse/` at the repository root. The update's RTMPose-M default additionally needs `rtmdet.onnx`, `rtmpose.onnx` there and [RTMPose dependencies](ros2_ws/requirements-rtmpose.txt). For the existing MediaPipe setup use `hand_backend:=mediapipe` as in the [launcher example](../../README.md#ubuntu-scrub-nurse). See [hand tracking](ros2_ws/HAND_TRACKING_USAGE.md) for device options.

From the repository root, prepare a new workspace before building. The helper copies the available hand checkpoints into the generated package. It refuses to overwrite an existing workspace. Preserve that directory separately before preparing another revision. Make persistent source changes in the update layer.

```bash
python3 src/scrub_nurse_robo/prepare_workspace.py
cd src/scrub_nurse_robo/updated_ws
export SN_WORKSPACE_DIR="$PWD"
source /opt/ros/humble/setup.bash
```

Use the [vision](ros2_ws/requirements-vision.txt) and [streaming](ros2_ws/requirements-streaming.txt) dependencies in the ROS environment. For the no-microphone build, keep the bundled UR packages together and include `wheeltec_mic_msg`. The bundled controllers include cancellation handling.

```bash
CMAKE_BUILD_PARALLEL_LEVEL=3 MAKEFLAGS=-j3 colcon build \
  --parallel-workers 3 --packages-ignore wheeltec_mic_aiui \
  --packages-select ur_dashboard_msgs ur_controllers ur_robot_driver \
  wheeltec_mic_msg sn_data sn_control_interfaces sn_description sn_endeffectors \
  sn_moveit sn_execution sn_hand_detect sn_detection sn_control sn_mqtt \
  arduino_ros2 sn_bringup --cmake-args -DBUILD_TESTING=OFF
source install/setup.bash
ros2 pkg prefix ur_controllers
ros2 launch sn_bringup full_system.launch.py start_mic:=false --show-args
```

Check that the prefix points inside `updated_ws/install`. Use the [updated gateway](updates/src/sn_mqtt/README.md) and controller together. The launch file starts a single observer when `start_stream:=true` (default in this checkout). Skip `install_streaming.py` for this workspace. The [pairing guide](../utilities/scrub_stream/README.md#pairing-and-discovery) covers discovery and static addresses.

## Original workspace only

The remainder describes the preserved deployment. Its controller lacks the new STOP and guarded delivery support. Use the legacy installer only with that launch file.

## Integrated streaming

After building the Ubuntu workspace, apply the [launch extension](ros2_ws/install_streaming.py) to the installed `sn_bringup` launch description. The existing full-system command then starts and stops the passive observer. See [deployment and pairing](../utilities/scrub_stream/README.md#ubuntu-deployment). This leaves the source snapshot intact.

## Build inside CRF without microphone hardware

Use a fresh Ubuntu ROS 2 Humble shell with the existing [vision dependencies](ros2_ws/requirements-vision.txt) and [streaming dependencies](../utilities/scrub_stream/README.md#ubuntu-deployment). Start at the CRF root. Keep `wheeltec_mic_msg` for the controller. Exclude the audio package from discovery because `sn_bringup` declares it even when the microphone is off.

Build the bundled UR packages together. The system Humble `ur_controllers` 2.15.0 can abort on activation with `can't compare times with different time sources` using this controller configuration. The workspace version includes the project's cancellation handling.

```bash
source /opt/ros/humble/setup.bash
cd src/scrub_nurse_robo/ros2_ws
CMAKE_BUILD_PARALLEL_LEVEL=3 MAKEFLAGS=-j3 colcon build \
  --parallel-workers 3 --packages-ignore wheeltec_mic_aiui \
  --packages-select ur_dashboard_msgs ur_controllers ur_robot_driver \
  wheeltec_mic_msg sn_data sn_control_interfaces sn_description sn_endeffectors \
  sn_moveit sn_execution sn_hand_detect sn_detection sn_control sn_mqtt \
  arduino_ros2 sn_bringup --cmake-args -DBUILD_TESTING=OFF
```

The default isolated install is required for this profile. Put `hand_landmarker.task` and `yolo26-obbpose-cadaver.pt` in `models/scrub-nurse/` at the CRF root. The source snapshot omits two directories named `models` in the customized Ultralytics package. For a clean install, pass the trusted matching vendor directory from the original deployment. It supplies Python code and YAML files. The installer copies the missing directories into the local installation and leaves the donor unchanged.

```bash
python3 install_streaming.py --crf-no-mic \
  --ultralytics-from "$HOME/sn_ws/src/sn_detection/ultralytics"
source install/setup.bash
ros2 pkg prefix ur_controllers
ros2 launch sn_bringup full_system.launch.py --show-args
```

Check that the prefix ends in `CRF/src/scrub_nurse_robo/ros2_ws/install/ur_controllers`. After an incremental rebuild, rerun `python3 install_streaming.py --crf-no-mic` if the installed files were replaced. This profile defaults `start_mic` to false, uses the installed detector executable and respects `SN_MODEL_PATH`. It does not start any nodes during installation.

For each new terminal, source the CRF install and export the [gateway credentials](../utilities/mqtt_broker/README.md#connection). The Windows listener address still needs to be passed as `mqtt_host`. The observer inherits that argument. A successful MQTT login does not verify robot feedback or Windows access to Ubuntu TCP 8765.

**The full launch can move real hardware even in test mode.** Resolve any driver calibration mismatch using the robot's [factory calibration](https://docs.ros.org/en/humble/p/ur_calibration/doc/index.html) and verify the deployed kinematics before operating the arm. This snapshot uses a custom robot description. Changing just the checksum does not update the geometry.
