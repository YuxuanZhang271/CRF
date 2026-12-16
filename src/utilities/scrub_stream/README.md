# Scrub Nurse live streams

The Ubuntu [ROS 2 gateway](../../scrub_nurse_robo/ros2_ws/src/sn_mqtt/README.md) keeps its existing MQTT commands, replies, heartbeats and telemetry. The Windows dashboard opens five read-only WebSockets to one Ubuntu observer. The managed MQTT client handles signed endpoint announcements alongside task replies and heartbeats. Stream data never triggers commands. Connection and feedback indicators do not acknowledge tasks or stops.

## Deployment

1. Use this branch on both PCs. The Windows [launcher](../../../README.md#run) starts the receiver. Install the new Python dependencies in the Windows `crf` environment with `python -m pip install "websockets>=15,<18" "paho-mqtt>=2.1,<3" "Pillow>=10,<14"`.
2. On Ubuntu use the normal Humble workspace and the same Python environment as ROS. From the repository root, update an existing build with the following commands. This example assumes the driver and workspace dependencies have already been built. Rebuild the controller and gateway together when updating from an older branch. Skip the WheelTec package only for a deployment without the microphone.

```bash
cd src/scrub_nurse_robo/ros2_ws
source /opt/ros/humble/setup.bash
source install/setup.bash
export SN_WORKSPACE_DIR="$PWD"
python3 -m pip install --user -r requirements-streaming.txt
colcon build --packages-select sn_control_interfaces sn_detection sn_hand_detect sn_control sn_mqtt arduino_ros2 sn_execution sn_bringup \
  --packages-ignore wheeltec_mic_aiui --cmake-args -DBUILD_TESTING=OFF
source install/setup.bash
ros2 launch sn_bringup full_system.launch.py start_mic:=false --show-args
```

3. Configure pairing below. The last command lists arguments without starting drivers. For an actual deployment use the normal `full_system.launch.py` command with the broker address, port, operation mode and hardware options for the site. Both production launchers can operate physical hardware. Keep `SN_WORKSPACE_DIR` set to this workspace in the launch terminal.
4. The [launch file](../../scrub_nurse_robo/ros2_ws/src/sn_bringup/bringup/full_system.launch.py) includes the observer directly. Do not run an additional installer or observer. The default is `start_stream:=true` in a full checkout. Set `start_stream:=false` to omit it. It inherits the alignment, MQTT connection, TLS and discovery settings from the launch arguments.
5. Check **Scrub Nurse** on the dashboard for **5/5 streams** and open **Stream details** for channel errors and timestamps. A socket can be connected while its ROS producer has no data. The depth preview maps 0–2 m to colour and leaves zero samples black.

## Pairing and discovery

Copy complete example profiles to the ignored `config/flex-endo.local.json` on Windows and `config/scrub-nurse.local.json` on Ubuntu. Older profiles inherit the example streaming section. Both sides default to the following settings.

```json
"streaming": {
  "enabled": true,
  "host": "auto",
  "port": 8765
}
```

Both PCs need the same private key for LAN connections. Use the same value in `SN_STREAM_TOKEN` or the ignored `config/scrub-nurse.stream.secret` file on both machines. In their absence the apps derive a key from `SN_MQTT_PASSWORD` or `config/scrub-nurse.mqtt.secret`. Use a dedicated stream key if the two MQTT accounts have different passwords. Keep secrets out of profiles, command lines and Git.

- **Static address** — Set `streaming.host` to the Ubuntu LAN IP on both PCs. This bypasses MQTT discovery, including when `start_mqtt:=false`. Set `streaming.enabled` to false to disable streaming on either PC.
- **Existing broker** — With `host` set to `auto`, set Windows `mqtt.broker_host` and `mqtt.broker_port` to the same broker as Ubuntu's `mqtt_host` and `mqtt_port`. Set `mqtt.manage_broker` to false for read-only discovery. Windows remote task and STOP commands are unavailable in this mode. The listener uses plain MQTT 5 with optional `SN_MQTT_USERNAME` and `SN_MQTT_PASSWORD`. Use static streaming if the discovery broker requires TLS on Windows. Allow the observer to publish and the receiver to read `/device/scrub-nurse/v1/stream/endpoint`. The bundled [standalone ACL](../../scrub_nurse_robo/ros2_ws/mqtt_broker/acl.conf) includes this topic. Reload the ACL after updating.
- **Windows broker (default)** — For automatic discovery without an existing broker, install Mosquitto on Windows, set `mqtt.manage_broker` to true and use the Windows LAN address for the broker on both PCs. The dashboard starts one authenticated LAN broker for control and discovery and stops it on exit. It leaves an occupied port alone. Set the same `SN_MQTT_PASSWORD` on both PCs and `SN_MQTT_USERNAME=scrub-nurse` on Ubuntu. Without a preset password the first managed launch creates `config/scrub-nurse.mqtt.secret` on Windows. Supply its value securely to the Ubuntu gateway via the environment. Static or disabled streaming leaves the managed control broker running.

The observer binds the IPv4 interface routed to the broker and announces the endpoint every five seconds. The receiver checks the signature, port and timestamp within 60 seconds. Keep clocks synchronized. The announcement is non-retained. Images travel only on WebSockets. Existing connections can continue during an MQTT outage.

Use a protected VPN or isolated LAN. Plain `ws://` has no encryption. Restrict Ubuntu TCP 8765 to the Windows host. Keep dashboard and replay HTTP servers on loopback. Recordings may contain sensitive images.

## Hardware-free check

From the repository root in the Windows `crf` environment, run the loopback publisher in its own terminal.

```powershell
python -m src.utilities.scrub_stream.simulator --port 8765
```

Use the explicit loopback IP for a dashboard preview. The simulator only supplies observations. It does not simulate MQTT acknowledgement or disable real controls. The dashboard still needs its local camera. For an isolated test with no dashboard, camera, broker or ROS environment, use the following command.

```powershell
python -m unittest discover -s tests -p test_scrub_stream.py
```

## Ubuntu observer

The [observer](ros_observer.py) uses the already provisioned ROS 2 environment with `rclpy`, `sensor_msgs`, `std_msgs`, `geometry_msgs`, `control_msgs`, `tf2_ros`, `message_filters`, `cv_bridge`, OpenCV and websockets 15–17. For standalone diagnostics only, the observer can run from the repository root using the Ubuntu profile’s MQTT settings.

```bash
PYTHONPATH="$PWD/src:$PYTHONPATH" python3 -m utilities.scrub_stream.ros_observer
```

It subscribes to existing ROS topics without importing the preserved ROS source tree, launching drivers or issuing commands. The default camera is `camera1`. Use the ROS parameter `camera_id` or ROS remapping for a different topic layout. The default native depth topic is `/camera/camera1/depth/image_rect_raw`. Native RGB and depth dimensions can differ. With `align_depth:=true`, the observer uses `aligned_depth_to_color/image_raw` and checks for matching dimensions. Pairing allows a 40 ms source timestamp difference. A single pending pair can be replaced while encoding. Check actual topics, frames, depth units and timing on the deployed host.

| Connection | Messages and sources |
|---|---|
| `/stream/robot` | `robot.state` at up to 50 Hz from `/joint_states`, controller reference and world-to-TCP TF. `robot.status` reports speed scaling. `robot.gripper` needs an actuator source. |
| `/stream/perception` | `perception.hand` during delivery from `/delivery/state`, `/delivery/hand_pose` and visibility. `perception.grasp` from `/target_grasp_pose` without guessing a target name. Instrument lists come from /instrument/detections. Handoff flags need a separate producer. |
| `/stream/system` | `camera.calibration` from colour CameraInfo, `camera.status` with pair rate, sync difference, encoding time and queue drops. Optional `system.performance` metrics. |
| `/stream/rgb` | Colour JPEG at quality 85. |
| `/stream/depth` | Original 16-bit depth samples compressed as PNG. |

The gripper and instrument nodes publish JSON in `std_msgs/String`. The other two topics are optional.

| ROS topic | Stream | Example body |
|---|---|---|
| `/gripper/state` | `robot.gripper` | `{"command":"GRASP","state":"ACTUATOR_ACK","positionM":null,"forceN":null}` |
| `/instrument/detections` | `perception.instrument` | `{"status":"OK","counts":{},"objects":[]}` |
| `/handoff/status` | `perception.handoff` | `{"inRegion":true,"tracking":true}` |
| `/perception/performance` | `system.performance` | `{"inferenceMs":12.4}` |

## Wire format and recording

Text messages use the [Data examples](../../scrub_nurse_robo/ros2_ws/communication_protocol.md#arm-state) with a 64 KiB limit. The [validator](telemetry.py) checks the channel, schema, message UUID and increasing source sequence. The simulator marks `source.kind` as `simulator`. The effective display age uses the receiver's monotonic clock. Joint readings expire after 500 ms, hand readings after one second. Event-driven samples show their age. Reconnection clears that channel's cache. The publisher keeps the latest value per stream and skips superseded samples for slow clients.

A [binary message](wire.py) contains a four-byte big-endian header length, up to 4096 bytes of UTF-8 JSON and one image. The total limit is 12 MiB. The header includes the schema version, device, stream, camera ID, encoding, dimensions, sequence, source nanoseconds as a decimal string, pair ID, simulation flag and depth scale. Both frames of a pair share the colour source stamp as their pair ID.

RECORD saves accepted observations as `scrub_data` and `scrub_frame` in the normal segmented timeline. Frame metadata references bytes in each segment's `scrub.bin`. The recording queue counts overflow drops. The browser viewer's Scrub-Nurse tab uses the shared Windows receipt timeline, with source timestamps and pair IDs retained for analysis. It displays the most recent available frame per channel within one second of the cursor. No clock synchronization, guaranteed frame delivery or offline backfill is implied.
