# Scrub Nurse source snapshot

[ros2_ws/src](ros2_ws/src/) contains the original Ubuntu ROS 2 package sources from the supplied workspace at revision `326c2d7411f2f398a33a4fa9ab102518c72f3d3b`. The source copy is preserved as supplied. The upstream [gateway guide](ros2_ws/src/sn_mqtt/README.md) describes that independent system.

The Windows app does not import, install, build or test this tree. Its [MQTT broker and client](../utilities/mqtt_broker/README.md) live under utilities. The Windows [protocol and task plan](../../PLAN.md#4-webui-任务与-mqtt-v1) defines the local integration, including the STOP request unsupported by the original controller.

Git excludes generated caches, simulator state, vendor binaries and WheelTec files containing local application IDs. A Git checkout alone does not include every site-specific file in the supplied workspace.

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
