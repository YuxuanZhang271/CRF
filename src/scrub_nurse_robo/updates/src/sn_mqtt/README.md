# Scrub-nurse MQTT 网关

网关接收外部语音模型控制程序发送的 MQTT JSON。报文格式见[通信协议](../../../ros2_ws/communication_protocol.md)。机械臂的回原位、指定工具抓取和视觉递送由本机控制节点执行。默认连接 `127.0.0.1:1883` 上的 MQTT 5.0 Broker，可在启动时指定共用 Broker 的地址。

## 构建与启动

先按[新版工作区说明](../../../README.md#updated-workspace)准备源码和模型。新版 STOP 确认停稳后会松爪，器械可能掉落。

ROS 2 Humble 的运行依赖包含 `python3-paho-mqtt`。更新消息接口后，从已安装依赖的工作区重新构建。

```bash
cd "$(git rev-parse --show-toplevel)/src/scrub_nurse_robo/updated_ws"
export SN_WORKSPACE_DIR="$PWD"
source /opt/ros/humble/setup.bash
source install/setup.bash
colcon build --packages-select sn_control_interfaces sn_detection sn_hand_detect sn_control sn_mqtt sn_bringup arduino_ros2 sn_execution
source install/setup.bash
ros2 launch sn_bringup full_system.launch.py start_mic:=false hand_backend:=mediapipe mqtt_host:=127.0.0.1 mqtt_port:=1883
```

`operation_mode` 在启动时选择。默认 `release` 要求本机有持械记录才能受理 MQTT 递送。传入 `operation_mode:=test` 可测试没有持械记录的递送，到位停稳后保持夹爪原状，返回 `SUCCEEDED` 和 `result.outcome=ARRIVED_NO_RELEASE`。

项目自带的 Broker 允许免账号连接。连接需要账号的其他 Broker 时，可通过 `SN_MQTT_USERNAME` 和 `SN_MQTT_PASSWORD` 提供凭据。旧版 Broker 可使用 `mqtt_version:=3.1.1`。Broker 启用 TLS 时传入 `mqtt_tls:=true` 和相应端口，自签发 CA 可用 `mqtt_ca_file` 指定。只运行网关时，入口为 `ros2 run sn_mqtt mqtt_bridge`，Broker 参数通过 `--ros-args -p` 传入。

网关通过独立的 MQTT 客户端发送四类实时数据。启动参数 `arm_state_hz:=50.0` 控制关节上报频率。使用项目 Broker 时需加载新版 ACL。[STOP](../../../ros2_ws/communication_protocol.md#stop) 在确认停稳后请求松爪，即使从未抓取也会执行。收到 `RELEASE_DONE` 后上报一次 `robot.gripper`，使用 STOP 的请求 ID。需同步更新 `sn_control` 和 `sn_mqtt`。

## 双向 Topic

| 方向 | Topic | 类型 |
|---|---|---|
| 上位机 → 本机 | `/device/scrub-nurse/v1/command` | `Command` |
| 上位机 → 本机 | `/device/scrub-nurse/v1/query` | `Query` |
| 本机 → 上位机 | `/device/scrub-nurse/v1/response` | `Response`、`Error` |
| 本机 → 上位机 | `/device/scrub-nurse/v1/telemetry/state` | `robot.state`、`robot.gripper` |
| 本机 → 上位机 | `/device/scrub-nurse/v1/telemetry/perception` | `perception.instrument`、`perception.hand` |
| 本机 → Broker | `/device/scrub-nurse/v1/heartbeat` | `Heartbeat` |

上位机先以 QoS 1 订阅回包，再发布 QoS 1 命令。发送时生成新的 UUID 和当前 Unix 毫秒时间戳。重发使用完整原报文，查询使用原 `requestId` 和新时间戳。网关把任务和最新回包保存在 `~/.ros/sn_mqtt/scrub-nurse.sqlite3`，重连后可通过查询获取状态。

MQTT 网关连接或重连后立即发送一个 QoS 0 心跳，随后每 30 秒发送一次。心跳反映网关在线状态。

STOP 只阻止当前网关进程中的新动作。MQTT 断线重连或单独重启 Windows 客户端时，网关仍会等待本次 STOP 确认。重启 `sn_mqtt` 网关进程后，旧的未确认 STOP 不再阻止新动作。查询或重复发送旧请求会得到 `UNKNOWN / STOP_SESSION_ENDED`，不会再次执行 STOP。无需删除 SQLite 文件。重启无法证明机械臂已停稳或夹爪已松开，恢复操作前请核实设备状态。

控制节点确认接手任务后回 `ACCEPTED`，实际流程结束后回终态。仅递送使用 `deliver` 和 `target=null`。持械递送按本机释放配置返回 `RELEASED` 或 `ARRIVED_HOLDING`。

[递送＋器械](../../../ros2_ws/communication_protocol.md#give) 在 `grasp` 中传 `params.reuseHeld=true`。控制节点已持同械时返回 `HELD_RECORD`，新抓取成功时返回 `ACTUATOR_ACK`。仅在成功且目标匹配时，用新请求发送 `deliver` 并传 `params.expectedTarget`。器械不符或记录丢失时停止衔接。普通抓取不传参数，继续保护已有持械。
