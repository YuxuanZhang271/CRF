# 双机械臂 MQTT Broker

Broker 用 Python 3 启动 Mosquitto，支持 MQTT 5.0 和 3.1.1。外部语音模型和两台机械臂连接同一个地址，JSON 沿用[通信协议](../communication_protocol.md)。

## 单独启动

同机联调默认监听 `127.0.0.1:1883`，按 Ctrl+C 停止。

Windows 下，在 CRF 仓库根目录打开 PowerShell。首次使用时，安装 [Mosquitto](https://mosquitto.org/download/) 到默认目录或将 `mosquitto.exe` 和配套 DLL 放在 `broker.py` 旁的 `.runtime\` 目录。脚本也会在 PATH 中查找 Mosquitto。若 Windows 服务已占用 1883 端口，启动脚本时可加 `--port 1884`。

```powershell
conda activate crf
python -m pip install "paho-mqtt>=2.1,<3"  # 首次使用时安装
python .\src\scrub_nurse_robo\ros2_ws\mqtt_broker\broker.py
```

以下示例在 Ubuntu 的 `ros2_ws` 目录下运行。

```bash
python3 mqtt_broker/broker.py
```

三端分布在不同主机时，将下面的示例 IP 换成三端都能访问的 Broker 主机内网或 VPN 地址。

```bash
python3 mqtt_broker/broker.py --bind 192.168.1.20 --port 1883
```

免账号模式下，能连到 Broker 端口的客户端均可收发协议报文。

脚本使用 Paho MQTT 和 Mosquitto，后者可来自系统或目录内的 `.runtime/`。在其他 Ubuntu 主机上可用 `sudo apt install mosquitto python3-paho-mqtt` 安装依赖。

## 三端连接

三端填写同一 Broker 的地址和端口，认证方式选匿名，用户名和密码留空。各端使用各自的客户端 ID，也可由客户端自动生成。

| 客户端 | 按协议发布 | 按协议订阅 |
|---|---|---|
| 外部语音模型 | 两台臂的 `command`、`query` | 两台臂的 `response` |
| scrub-nurse | 本机的 `response`、`telemetry/state` 和 `telemetry/perception` | 本机的 `command`、`query` |
| 机械臂 2 | 本机的 `response` | 本机的 `command`、`query` |

Topic 形如 `/device/{Device}/v1/command`。指令、查询和回包使用 QoS 1，发布时设 `retain=false`。外部语音模型按回包里的 `Device` 和 `requestId` 匹配任务。

三端各自向 `/device/{Device}/v1/heartbeat` 发布心跳，格式见[三端心跳](../communication_protocol.md#三端心跳)。`scrub-nurse` 的 MQTT 网关自动发送，外部语音模型和机械臂 2 在各自的 MQTT 客户端接入。Broker 在后台判定在线状态，并在终端记录状态变化。

如果 Broker 监听 `127.0.0.1`，在另一个终端启动本机 ROS 2 网关。

```bash
source install/setup.bash
ros2 launch sn_bringup full_system.launch.py mqtt_host:=127.0.0.1 mqtt_port:=1883
```

如果之前的网关终端加载过账号文件，先执行 `unset SN_MQTT_USERNAME SN_MQTT_PASSWORD`。Broker 监听内网 IP 时，将 `mqtt_host` 换成该 IP。需要 TLS 时可给启动脚本传入 `--tls-cert` 和 `--tls-key`，两台臂和语音模型按相同的 TLS 端口连接。

## Broker 控制台

此入口使用完整 CRF 仓库中的[共享控制台后端](../../../utilities/mqtt_broker/standalone/console.py)，默认端口为 8080。保留当前目录的 `.state` 和网页资源。此入口仅通过 MQTT 接收遥测，不启动 WebSocket 接收器。

两个独立控制台共用同一个 MQTT 客户端实现。每次重连均建立新客户端，不重发旧的抓取、递送或 STOP。断线会取消未发出的自动递送。STOP 发出后 4 秒未确认，或收到 `RUNNING / RELEASING` 后 12 秒未确认，控制台会显示待核实，并每 5 秒用原 `requestId` 和 `sequenceId` 发一次 `Query`。重连并完成订阅后立即查询。只有最新 STOP 的匹配回包同时确认停稳和松爪，才解除该控制台的动作锁。此状态只在当前进程内保存。关闭网页或重启控制台不能证明机器人已停稳。

两个控制台都订阅 `/device/scrub-nurse/v1/telemetry/state` 和 `/device/scrub-nurse/v1/telemetry/perception`。最新上报区标注数据来源。关节历史每秒最多保留一条，实时状态仍随每个有效样本更新。心跳、夹爪遥测和 MQTT 发送确认均不能代替 STOP 回包。Broker 启动时根据同目录的 `acl.conf` 更新运行目录中的 ACL。

启动本机 Broker 后，在另一个终端运行控制台，并在本机浏览器打开 `http://127.0.0.1:8080/`。控制台启动时读取 Broker 生成的 `.state/mosquitto.conf`，自动使用其中的 MQTT 监听地址和端口。没有配置文件时默认连接 `127.0.0.1:1883`。

```bash
python3 mqtt_broker/console.py
```

连接其他 Broker 时使用 `--mqtt-host` 和 `--mqtt-port`。本机 Broker 自定义了运行目录时，两边传入相同的 `--state-dir`。网页端口可用 `--http-port` 修改。TLS 连接使用 `--mqtt-tls`，自签发 CA 可通过 `--ca-file` 指定。

页面顶部显示三端在线状态和最近心跳时间。Broker 状态数据中断时显示「状态未知」。通信记录保留最近 300 条报文，可筛选「心跳」并查看原始 JSON。手动下发使用与外部语音模型相同的协议，每次生成新的 `requestId`，并根据机械臂的回包更新状态。

「仅递送」直接递送当前持械。「递送＋器械」先向控制节点核对持械。同一器械跳过抓取，空手时先抓取，持有其他器械时拒绝。递送前再核对目标，详见[组合任务报文](../communication_protocol.md#give)。使用新版控制台时需同步更新 `sn_mqtt` 和 `sn_control`。

独立 STOP 按钮始终指向机械臂 1。**停稳后会在当前位置松开夹爪，器械可能掉落。** 停稳和松爪均确认后才返回成功，夹爪区显示 `RELEASE / ACTUATOR_ACK`。断线、等待回包或「待核实」都不能说明操作已完成。

完整实时流见[通信协议](../communication_protocol.md)。运行中的旧 Broker 需在维护窗口更新 ACL。
