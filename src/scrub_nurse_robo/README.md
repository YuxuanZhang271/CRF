# Scrub Nurse source snapshot

[ros2_ws/src](ros2_ws/src/) contains the original Ubuntu ROS 2 package sources from the supplied workspace at revision `326c2d7411f2f398a33a4fa9ab102518c72f3d3b`. The source copy is preserved as supplied. The upstream [gateway guide](ros2_ws/src/sn_mqtt/README.md) describes that independent system.

The Windows app does not import, install, build or test this tree. Its [MQTT broker and client](../utilities/mqtt_broker/README.md) live under utilities. The Windows [protocol and task plan](../../PLAN.md#4-webui-任务与-mqtt-v1) defines the local integration, including the STOP request unsupported by the original controller.

Git excludes generated caches, simulator state, vendor binaries and WheelTec files containing local application IDs. A Git checkout alone does not include every site-specific file in the supplied workspace.

## Integrated streaming

After building the Ubuntu workspace, apply the [launch extension](ros2_ws/install_streaming.py) to the installed `sn_bringup` launch description. The existing full-system command then starts and stops the passive observer. See [deployment and pairing](../utilities/scrub_stream/README.md#ubuntu-deployment). This leaves the source snapshot intact.
