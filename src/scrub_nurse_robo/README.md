# Scrub Nurse integration

The [ROS 2 workspace](ros2_ws/) runs on Ubuntu. See [hand tracking and model setup](ros2_ws/HAND_TRACKING_USAGE.md) and the [MQTT gateway guide](ros2_ws/src/sn_mqtt/README.md) for control and telemetry.

The [WebSocket observer and Windows receiver](../utilities/scrub_stream/README.md) provide live RGB, depth, robot, perception and system channels. The observer is part of the full system launch. The dashboard's Scrub Nurse preview is read-only. **RECORD** captures received data for replay in the Scrub-Nurse tab.

This workspace builds on the Ubuntu source snapshot at revision `326c2d7411f2f398a33a4fa9ab102518c72f3d3b`. Update the ROS 2 controller and gateway together. **Remote STOP requests gripper release after standstill, even without a previous grasp. A held instrument may drop.** See [Windows MQTT](../utilities/mqtt_broker/README.md) for pairing and acknowledgements.

Model weights and pairing secrets stay local. Git excludes generated caches, simulator state, vendor binaries and WheelTec files containing local application IDs. A Git checkout alone does not include every site-specific file in the supplied workspace.
