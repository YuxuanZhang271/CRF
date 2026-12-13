# Scrub-nurse MQTT 网关

网关接收外部语音模型控制程序发送的 MQTT JSON。报文格式见[通信协议](../../communication_protocol.md)。机械臂的回原位、指定工具抓取和视觉递送由本机控制节点执行。默认连接 `127.0.0.1:1883` 上的 MQTT 5.0 Broker，可在启动时指定共用 Broker 的地址。

## 构建与启动

ROS 2 Humble 的运行依赖包含 `python3-paho-mqtt`。更新消息接口后，从已安装依赖的工作区重新构建。

```bash
source /opt/ros/humble/setup.bash
source install/setup.bash
colcon build --packages-select sn_control_interfaces sn_detection sn_control sn_mqtt sn_bringup
source install/setup.bash
ros2 launch sn_bringup full_system.launch.py mqtt_host:=127.0.0.1 mqtt_port:=1883
```

`operation_mode` 在启动时选择。默认 `release` 要求本机有持械记录才能受理 MQTT 递送。传入 `operation_mode:=test` 可测试没有持械记录的递送，到位停稳后保持夹爪原状，返回 `SUCCEEDED` 和 `result.outcome=ARRIVED_NO_RELEASE`。

项目自带的 Broker 允许免账号连接。连接需要账号的其他 Broker 时，可通过 `SN_MQTT_USERNAME` 和 `SN_MQTT_PASSWORD` 提供凭据。旧版 Broker 可使用 `mqtt_version:=3.1.1`。Broker 启用 TLS 时传入 `mqtt_tls:=true` 和相应端口，自签发 CA 可用 `mqtt_ca_file` 指定。只运行网关时，入口为 `ros2 run sn_mqtt mqtt_bridge`，Broker 参数通过 `--ros-args -p` 传入。

## 双向 Topic

| 方向 | Topic | 类型 |
|---|---|---|
| 上位机 → 本机 | `/device/scrub-nurse/v1/command` | `Command` |
| 上位机 → 本机 | `/device/scrub-nurse/v1/query` | `Query` |
| 本机 → 上位机 | `/device/scrub-nurse/v1/response` | `Response`、`Error` |
| 本机 → Broker | `/device/scrub-nurse/v1/heartbeat` | `Heartbeat` |

上位机先以 QoS 1 订阅回包，再发布 QoS 1 命令。发送时生成新的 UUID 和当前 Unix 毫秒时间戳。重发使用完整原报文，查询使用原 `requestId` 和新时间戳。网关把任务和最新回包保存在 `~/.ros/sn_mqtt/scrub-nurse.sqlite3`，重连后可通过查询获取状态。

MQTT 网关连接或重连后立即发送一个 QoS 0 心跳，随后每 30 秒发送一次。心跳反映网关在线状态。

控制节点确认接手任务后回 `ACCEPTED`，实际流程结束后回终态。当前夹爪接口提供执行器回执，抓取回包使用 `ACTUATOR_ACK`。持械递送按本机释放配置返回 `RELEASED` 或 `ARRIVED_HOLDING`。
