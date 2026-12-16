# Scrub Nurse live streams

MQTT carries [commands, queries, replies and heartbeats](../mqtt_broker/README.md). The integrated app separately opens five read-only WebSockets to one Ubuntu observer. Each connection retries independently. Missing images cannot block STOP. A simulated sample, a connected socket or an actuator report never completes a task.

## Start both systems

Streaming comes on with the normal integrated [Windows launcher](../../../README.md#run) and the Ubuntu `sn_bringup` launch after the deployment step below. Either machine can start first. Each launcher owns its stream processes and stops them on exit. Voice Only stays separate.

1. On Windows activate `crf` and use the usual PowerShell command `.\src\flex_endo_robo\flex_endo\Start-FlexControl.ps1`. The integrated dashboard starts the receiver in the backend.
2. On Ubuntu use the same `ros2 launch sn_bringup full_system.launch.py` command and MQTT arguments as before. For a broker on Windows, pass the Windows interface address as `mqtt_host` and its port as `mqtt_port`. The original ROS defaults point at localhost. Both normal commands can operate physical hardware.
3. Look for **5/5 streams** in the Scrub Nurse header. Select it for channel and sample details. A socket can be connected while its ROS producer has no data. The depth label distinguishes native from aligned depth. The preview maps 0–2 m to colour and leaves zero samples black.

The dashboard and live view show **Socket** beside **COMM**. Socket reports the five WebSocket channels from the Ubuntu observer. Hover over it for individual channel states and connection errors. **Partial 4/5** means four channels are connected. **Retrying** means all channels are down and the receiver is reconnecting. A connected channel can still be waiting for samples. COMM reports the MQTT gateway independently.

### Ubuntu deployment

Use the complete checkout on Ubuntu. The ROS Python environment needs `websockets>=15,<18`, Paho MQTT, OpenCV and the existing ROS dependencies listed below. Windows uses the dependencies in [pyproject.toml](../../../pyproject.toml). Use the [updated Ubuntu workspace](../../scrub_nurse_robo/README.md#updated-workspace) for the new gateway, controller and camera publishers. Its launch file starts one observer by default in this checkout. Set `start_stream:=false` to opt out. Skip the installer with this launch file.

Only for the original workspace, install the [launch extension](../../scrub_nurse_robo/ros2_ws/install_streaming.py) once after building or reinstalling `sn_bringup`.

```bash
cd src/scrub_nurse_robo/ros2_ws
python3 install_streaming.py
```

For a separate deployment of the original launch file, run the same installer from this checkout with `--workspace /path/to/ros2_ws`. It updates the installed launch file in a merged or isolated install, leaving the original ROS sources untouched. Keep this checkout in place. Re-run the installer if the checkout moves or a build replaces the installed file. Do not start a second observer. The launcher passes through the gateway's MQTT host, port, TLS settings, start flag and camera alignment. It never starts a simulator.

### Pairing and discovery

Automatic discovery uses the same broker as the command gateway. The Ubuntu observer binds the local IPv4 interface routed to that broker and announces its address every five seconds on `/device/scrub-nurse/v1/stream/endpoint`. The client checks the signature, configured stream port and time within 60 seconds. Keep both clocks set correctly. This endpoint event is non-retained. Images travel only over WebSockets. The updated gateway publishes separate state and perception telemetry on MQTT. Once connected, the streams can continue through a broker outage.

Both PCs need the same pairing key. They check `SN_STREAM_TOKEN`, then `config/scrub-nurse.stream.secret`, then derive a streaming key from the existing `SN_MQTT_PASSWORD` or `config/scrub-nurse.mqtt.secret`. Already paired MQTT accounts can use their existing credentials. For anonymous MQTT, provision the same dedicated private token in the ignored `config/scrub-nurse.stream.secret` file on both PCs once. Never put the token in a profile or command line. The updated MQTT ACL also permits gateway telemetry on the two documented topics.

Use a protected VPN or isolated LAN. Plain `ws://` has no encryption. Allow Ubuntu TCP 8765 only from the Windows host. Keep the dashboard and replay server on loopback. Recordings may contain sensitive camera images.

### Optional overrides

Both examples enable discovery. Integrated Windows defaults to `mqtt.manage_broker=true`. With `false` it can discover streams from an existing broker over MQTT 5 using optional `SN_MQTT_USERNAME` and `SN_MQTT_PASSWORD`. This mode cannot send remote tasks or STOP. Static streaming needs no listener. Voice Only still uses its own broker connection.
 Older local profiles inherit the example's streaming section. Override it in a complete `config/flex-endo.local.json` or `config/scrub-nurse.local.json` profile.

```json
"streaming": {
  "enabled": true,
  "host": "auto",
  "port": 8765
}
```

To opt out set `enabled` to false. For static pairing use the Ubuntu interface IP on both sides. This bypasses discovery and works when MQTT is disabled. For a local simulator set the Windows host to `127.0.0.1`.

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
| `/stream/perception` | `perception.hand` during delivery from `/delivery/state`, `/delivery/hand_pose` and visibility. `perception.grasp` from `/target_grasp_pose` without guessing a target name. Instrument lists and handoff flags need separate producers. |
| `/stream/system` | `camera.calibration` from colour CameraInfo, `camera.status` with pair rate, sync difference, encoding time and queue drops. Optional `system.performance` metrics. |
| `/stream/rgb` | Colour JPEG at quality 85. |
| `/stream/depth` | Original 16-bit depth samples compressed as PNG. |

The updated Arduino and detector nodes publish the gripper and instrument topics. The preserved controller does not expose every internal result as a ROS topic. The observer accepts these optional `std_msgs/String` JSON bodies when a deployment supplies them.

| ROS topic | Stream | Example body |
|---|---|---|
| `/gripper/state` | `robot.gripper` | `{"command":"GRASP","state":"ACTUATOR_ACK","positionM":null,"forceN":null}` |
| `/instrument/detections` | `perception.instrument` | `{"status":"OK","counts":{},"objects":[]}` |
| `/handoff/status` | `perception.handoff` | `{"inRegion":true,"tracking":true}` |
| `/perception/performance` | `system.performance` | `{"inferenceMs":12.4}` |

The dashboard's **BOXES** button toggles instrument outlines on the RGB preview. The `/instrument/detections` producer supplies `objects` with a `target`, `confidence` and four `obbPx` corners in RGB pixel coordinates. When a pair ID is present, the overlay requires a matching RGB pair. For unpaired observations it uses the latest available detections. Both the frame and detections must be less than 500 ms old. The overlay leaves depth and recordings unchanged.

## Wire format and recording

Text messages use the [Data examples](../../scrub_nurse_robo/ros2_ws/communication_protocol.md#arm-state) with a 64 KiB limit. The [validator](telemetry.py) checks the channel, schema, message UUID and increasing source sequence. The simulator marks `source.kind` as `simulator`. The effective display age uses the receiver's monotonic clock. Joint readings expire after 500 ms, hand readings after one second. Event-driven samples show their age. Reconnection clears that channel's cache. The publisher keeps the latest value per stream and skips superseded samples for slow clients.

A [binary message](wire.py) contains a four-byte big-endian header length, up to 4096 bytes of UTF-8 JSON and one image. The total limit is 12 MiB. The header includes the schema version, device, stream, camera ID, encoding, dimensions, sequence, source nanoseconds as a decimal string, pair ID, simulation flag and depth scale. Both frames of a pair share the colour source stamp as their pair ID. The publisher commits both encodings together and limits outstanding sends for slow subscribers. Preview prefers the newest matching camera, pair, alignment and simulation flags within 40 ms source skew. Without a pair it shows only one live channel. Stream details include received, skipped and rejected counts. Recordings keep the original accepted frames even when preview skips them.

RECORD saves accepted observations as `scrub_data` and `scrub_frame` in the normal segmented timeline. Frame metadata references bytes in each segment's `scrub.bin`. The recording queue counts overflow drops. The browser viewer's Scrub-Nurse tab uses the shared Windows receipt timeline, with source timestamps and pair IDs retained for analysis. It displays the most recent available frame per channel within one second of the cursor. No clock synchronization, guaranteed frame delivery or offline backfill is implied.
