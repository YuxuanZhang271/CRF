# Windows MQTT integration

In integrated mode the [PowerShell launcher](../../../README.md#run) starts [app.py](../../app.py). By default the backend owns a [Mosquitto child process](broker.py) and a [Paho MQTT 5 client](client.py). [session.py](session.py) tracks the Scrub Nurse gateway, command results and live latency. The [original Ubuntu sources](../../scrub_nurse_robo/README.md) are separate.

[Voice Only](../../llm/README.md#voice-only) uses a separate [standalone broker and console](standalone/README.md) with the `voice-host` heartbeat. Its separate MQTT event recording is scoped to that mode. The following setup describes the integrated dashboard.

## Connection

Use the complete `config/flex-endo.local.json` profile on Windows or the [example](../../../config/flex-endo.example.json). Set `mqtt.broker_host` to a specific address of this PC and `mqtt.broker_port` to its listener port. The broker checks the port before binding and never takes over an existing process. A startup failure is shown in COMM and leaves local controls available.

Windows needs `paho-mqtt>=2.1,<3` and Mosquitto. The broker searches PATH, the ignored `.runtime/` directory with the distribution's DLLs and notices, then Program Files. The ignored `.state/` directory holds the lock, generated settings and password hashes.

Use a trusted isolated LAN or protected VPN. The listener uses TCP without TLS. The controller gets a per-session password. The [ACL](acl.conf) restricts the gateway to command and query reads plus response, heartbeat, telemetry and signed endpoint announcement writes. The example profile sets `mqtt.allow_anonymous` to `false`. Older profiles without this field allow anonymous access only on loopback when no gateway password is set.

For a gateway without credentials on an isolated test LAN, set `mqtt.allow_anonymous` to `true` in `config/flex-endo.local.json` and restart the integrated app. Leave both MQTT credential variables unset on the anonymous gateway. Anyone who can reach this listener can read commands and queries and send heartbeats, telemetry and task responses. Anonymous clients cannot publish commands or queries. Both named accounts remain available on the LAN. Set the flag back to `false` and restart to require credentials. This flag has no effect on the separate Voice Only broker.

The gateway accepts `mqtt_host` and `mqtt_port` ROS parameters. Its LAN credentials are `SN_MQTT_USERNAME=scrub-nurse` and `SN_MQTT_PASSWORD`. Match the password to the Windows environment variable or the value of the locally generated `config/scrub-nurse.mqtt.secret`. Keep credentials private. The supplied gateway does not read the Windows JSON profiles or pairing file.

## Tasks and feedback

A successful subscription and a fresh gateway heartbeat unlock remote controls. Heartbeats arrive every 30 seconds by default and expire after three intervals. They provide no arm readiness or standstill feedback. Integrated voice and WebUI requests for remote Reset, Grab and Give share the same reservation, queue and connection.

**Give (18)** works with or without a prior **Grab (17)**. The dashboard, integrated speech and standalone consoles send `grasp` with `params.reuseHeld=true` for Give. The controller checks its own record, skips the grab for the same instrument, grabs if empty and rejects a different instrument. A prior dashboard result alone cannot authorize delivery.

Only a matching `SUCCEEDED / OK` response with `ACTUATOR_ACK`, `TOOL_CONFIRMED` or explicitly requested `HELD_RECORD` permits a separate delivery. Delivery uses `target=null` and `params.expectedTarget` with the original instrument. Grab alone always requests a fresh grasp and never triggers delivery. Older controllers may reject these parameters. A disconnect or timeout suppresses the follow-up. Recovery queries the original request without repeating motion.

The dashboard shows MQTT latency from command publication to first acceptance, rejection or protocol error for Reset, Grab and Give. Samples expire after 60 seconds. COMM shows the broker subscription separately from gateway heartbeat age. Task duration runs from reservation through the final reply, including both steps of Give. Seq gaps counts skipped event numbers within matched task responses across the session. Recording includes task and STOP snapshots. The live latency chart stays outside replay.

## Live telemetry

[WebSocket streams](../scrub_stream/README.md) carry continuous observations and RGB-D media. The brokers allow signed stream discovery events on `/device/scrub-nurse/v1/stream/endpoint`. The updated gateway may publish `telemetry/state` and `telemetry/perception` under the same v1 prefix. The managed broker grants telemetry writes to the gateway and reads to the controller. Dashboard observations still come from WebSockets. With `mqtt.manage_broker=false`, the integrated app uses a read-only endpoint listener for automatic discovery. It cannot send remote tasks or STOP in that mode. Voice Only remains independent. Control and feedback connections can go offline independently. The integrated recorder saves received stream samples and paired camera metadata.

## Stop

Task 0 from INTERRUPT, keyboard or an accepted voice Stop cancels unsent work and requests both stops. Dashboard session STOP also requests remote stopping before local shutdown. The coordinator retains the local hardware acknowledgement path. MQTT sends a priority `Command` on `/device/scrub-nurse/v1/command` with `{"action":"stop","target":null}`, QoS 1, no retain, a five-second TTL and an independent request ID and sequence number. Offline requests are never replayed.

**The updated controller requests gripper release after standstill. A held instrument may drop.** See the [deployment notes](../../scrub_nurse_robo/README.md). The original Scrub Nurse controller does not implement STOP. The original gateway can reject it with `BUSY` while another command is in flight. The controller can return `UNSUPPORTED_ACTION`. The dashboard keeps this result separate from the original action and local acknowledgement. The [v1 protocol](../../scrub_nurse_robo/ros2_ws/communication_protocol.md) requires a matching request ID, sequence number, increasing event sequence and a `stop` response with `SUCCEEDED`, `OK`, `stopped: true`, `motion_state: STOPPED`, `gripperReleased: true`, `releaseAck: RELEASE_DONE` and a positive integer `releaseStampNs`. A broker subscription suffices to request Stop even without a recent heartbeat. The initial deadline is four seconds. A matching `RUNNING / RELEASING` starts a 12-second release deadline. At timeout, the client reports an unknown outcome and queries the original Stop every five seconds while connected. Rejection, disconnect, a local acknowledgement or cancellation of the previous task cannot unlock ordinary remote commands. A new Stop supersedes the previous Stop with a fresh ID.

After a gateway process restart, the [updated gateway](../../scrub_nurse_robo/updates/src/sn_mqtt/README.md) answers queries for an unfinished Stop with `UNKNOWN / STOP_SESSION_ENDED`. A matching reply ends polling and releases only that Stop's hold. The outcome remains unconfirmed. Verify the arm and gripper before commanding motion. A heartbeat or MQTT reconnect alone cannot release the hold.

See the [protocol examples](../../../PLAN.md#44-报文示例) and [hardware-free tests](../../../tests/test_scrub_nurse.py).
