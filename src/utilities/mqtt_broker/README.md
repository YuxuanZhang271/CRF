# Windows MQTT integration

The [PowerShell launcher](../../../README.md#run) starts [app.py](../../app.py). The backend owns a [Mosquitto child process](broker.py) and a [Paho MQTT 5 client](client.py). [session.py](session.py) tracks the Scrub Nurse gateway, command results and live latency. The [original Ubuntu sources](../../scrub_nurse_robo/README.md) are separate.

## Connection

Use the complete `config/flex-endo.local.json` profile on Windows or the [example](../../../config/flex-endo.example.json). Set `mqtt.broker_host` to a specific address of this PC and `mqtt.broker_port` to its listener port. The broker checks the port before binding and never takes over an existing process. A startup failure is shown in COMM and leaves local controls available.

Windows needs `paho-mqtt>=2.1,<3` and Mosquitto. The broker searches PATH, the ignored `.runtime/` directory with the distribution's DLLs and notices, then Program Files. The ignored `.state/` directory holds the lock, generated settings and password hashes.

Use a trusted isolated LAN or protected VPN. The listener uses TCP without TLS. The controller gets a per-session password. The [ACL](acl.conf) lets the gateway read commands and queries and publish responses, heartbeats and telemetry. Only loopback permits an anonymous gateway by default.

The gateway can publish to `/device/scrub-nurse/v1/telemetry/state` and `/device/scrub-nurse/v1/telemetry/perception`. Only the controller has read access to those topics. The Windows dashboard currently subscribes to heartbeats and responses. See the [Ubuntu protocol](../../scrub_nurse_robo/ros2_ws/communication_protocol.md) for payloads and the [standalone console](../../scrub_nurse_robo/ros2_ws/mqtt_broker/README.md) for independent testing. The standalone broker uses a separate anonymous configuration. Keep the Windows ACL and credentials for the managed broker.

The original gateway accepts `mqtt_host` and `mqtt_port` ROS parameters. Its LAN credentials are `SN_MQTT_USERNAME=scrub-nurse` and `SN_MQTT_PASSWORD`. Match the password to the Windows environment variable or the value of the locally generated `config/scrub-nurse.mqtt.secret`. Keep credentials private. The supplied gateway does not read the Windows JSON profiles or pairing file.

## Tasks and feedback

A successful subscription and a fresh gateway heartbeat unlock remote controls. Heartbeats arrive every 30 seconds by default and expire after three intervals. They provide no arm readiness or standstill feedback. Only the WebUI requests remote Reset, Grab and Give. Give issues a separate delivery after the selected tool's matching successful actuator acknowledgement. A disconnect or timeout suppresses the follow-up. Recovery queries the original request without repeating motion.

The dashboard shows MQTT latency from command publication to first acceptance, rejection or protocol error for Reset, Grab and Give. Samples expire after 60 seconds. MQTT status stays outside recording and replay.

## Stop

Task 0 from INTERRUPT, keyboard or an accepted voice Stop cancels unsent work and requests both stops. Dashboard session STOP also requests remote stopping before local shutdown. The coordinator retains the local hardware acknowledgement path. MQTT sends a priority `Command` on `/device/scrub-nurse/v1/command` with `{"action":"stop","target":null}`, QoS 1, no retain, a five-second TTL and an independent request ID and sequence number. Offline requests are never replayed.

**The original Scrub Nurse controller does not implement STOP.** The gateway can reject it with `BUSY` while another command is in flight. The controller can return `UNSUPPORTED_ACTION`. The dashboard keeps this result separate from the original action and local acknowledgement. Only a matching STOP response with `SUCCEEDED` and `OK` acknowledges the request. A timeout, disconnect, broker PUBACK or local Stop cannot confirm remote standstill.

See the [protocol examples](../../../PLAN.md#44-报文示例) and [hardware-free tests](../../../tests/test_scrub_nurse.py).
