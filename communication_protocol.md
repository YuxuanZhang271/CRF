# MQTT 双设备通信报文 v1

本文规定 `scrub-nurse` 与 `flex-endo` 两个设备代理之间的 MQTT 报文，并记录双 PC 通信、录制和延迟测量的目标设计。

记录和代理拆分的目标设计见下文。当前 Scrub Nurse 的报文以[网关协议](src/scrub_nurse_robo/ros2_ws/communication_protocol.md)为准。

- 新版网关优先处理 [STOP](src/scrub_nurse_robo/ros2_ws/communication_protocol.md#stop)。**停稳后会松开夹爪，器械可能掉落。** Windows 须同时收到匹配的停稳和松爪回执才确认成功。原版控制器不支持 STOP。
- Give 的递送请求用 `params.expectedTarget` 复核器械。WebUI、集成语音和独立控制台的 Give 在第一步传 `params.reuseHeld=true`，已持有同一器械时跳过抓取。详见[组合任务](src/scrub_nurse_robo/ros2_ws/communication_protocol.md#give)。
- 新版网关可发布 `/device/scrub-nurse/v1/telemetry/state` 和 `/device/scrub-nurse/v1/telemetry/perception`。Windows 仪表盘通过[五路 WebSocket](src/utilities/scrub_stream/README.md)接收观察数据和 RGB-D 并在本机录制。心跳和遥测均不能代替任务回执。

通信基于 MQTT Broker 与 Topic 订阅，不是 DDS。当前联调默认 Broker：同一局域网 `Xiaomi_94007` 上的 **192.168.31.216:1883**；每台 PC 实际连接地址以对应 `config/<Device>.local.json` 中的 MQTT 设置为准。每个设备连接或重连后立即发布心跳，之后每 30 秒发布一次。可先用 MQTTX 可视化测试。

## 双 PC 集成与录制计划（目标设计，尚未实现）

### 设备身份与职责

- `scrub-nurse`：运行在 scrub-nurse PC 上的机械臂设备代理。
- `flex-endo`：运行在 flex-endo PC 上的设备代理，替代旧名称 `arm-02`。
- ASR+LLM（原 `voice-host`）作为 flex-endo PC 上的本地组件，不再作为独立 MQTT `Device`。flex-endo 代理应能报告语音组件的就绪、错误等健康状态；详细识别事件与音频保留在 flex-endo PC。
- MQTT 设备名与 Topic 中的设备名一致；ROS 2 名称空间使用下划线形式，例如 `flex_endo`。
- Broker、心跳周期及设备本地硬件设置由 `config/<Device>.example.json` 提供默认值；每台 PC 可复制为被 Git 忽略的 `config/<Device>.local.json` 并按本机修改。`config/scrub-nurse.example.json` 目前是通信/录制配置模板，机械臂驱动字段待其运行时集成时补充。

`arm-02` 更名为 `flex-endo` 会改变现有 Topic 与设备身份。迁移时以 `flex-endo` 为唯一正式名称；如需短暂兼容旧客户端，应制定明确的过渡期，避免两个名称同时派发同一动作。仅更名不改变现有命令报文结构；若新增字段破坏兼容性，再决定是否升级协议版本。

### 通信与数据边界

| 数据 | 网络通信 | 本地录制 |
|---|---|---|
| 指令、查询、受理回包、任务终态 | 通过本协议 MQTT Topic；用同一 `requestId` 关联 | 发送方和接收方都记录发送、接收及结果 |
| 心跳、连接和故障摘要 | 发布必要的设备在线与简要健康信息 | 两端都记录连接变化、超时和恢复 |
| 高频机器人状态、控制器反馈 | 默认不经 Broker 转发；若仪表盘需要实时摘要，再增加独立低频遥测 | 由对应设备 PC 在数据源附近记录，保留原始采样 |
| 图像、麦克风音频、感知结果、详细驱动日志 | 默认不跨 PC 传输 | 留在产生数据的 PC；会话结束后可按需归档/复制 |

建议每台 PC 独立运行自己的通信代理和录制入口，共用协议、消息校验及录制库；不要复制两份 MQTT 或 JSONL 实现。建议的入口名称为 `flex_endo_agent`、`scrub_nurse_agent`、`capture_flex_endo` 和 `capture_scrub_nurse`，具体模块位置在实现阶段确定。通用录制实现位于 `src/utilities/runtime/` 与 `src/utilities/recording/`，保留各设备自己的状态采集适配器。

### 双 PC 录制与时间对齐

- 两端各自保存权威的本地录制；使用共同的 `session_id`，并记录 `source`/设备名。
- 计划的归档布局：`recordings/<session_id>/<Device>/<segment>/events.jsonl`，相机和音频仍使用本地二进制旁路文件。当前 viewer 假定单一时间线，需要更新索引和回放，使其能合并两个设备的事件流。
- 沿用当前事件信封的时间、类型和数据字段；跨设备录制计划增加会话 ID、来源标识、来源序号、UTC 时间、单调时钟值及 `clock_id`。当前 recorder 的 `sequence` 是单个录制流的全局序号，不能作为跨设备序号。可在实现时将这次格式升级纳入 schema v4，并保持旧版录制可读。
- 两台 PC 需进行时钟同步。NTP 或 PTP 的选择应以实测误差是否满足回放需求为准。跨机事件记录**源端采集时间**和**本机接收时间**；不能只用 MQTT 到达时间替代源端时间。
- `session_id` 必须进入两端的录制元数据；它是否也加入线上报文，留待实现时根据会话启动与消息关联方式确定。

### 通信延迟记录

延迟作为本地录制事件记录，不塞入机器人动作结果字段。记录应包含设备/方向、Topic、QoS、`requestId`（适用时）、源端发送时间、本机接收时间，以及可用的单调时钟测量。至少区分：

1. QoS 1 的 MQTT 发布到 Broker PUBACK 时间；
2. 指令发布到 `ACCEPTED` 回包的时间；
3. 请求到匹配响应的往返时间；
4. 心跳到达间隔、丢失/超时与恢复；
5. `ACCEPTED` 到终态的任务执行时间——单独统计，不称为网络延迟。

单向传输时间只有在两台 PC 时钟同步且记录同步误差时才可估算。可在离线分析中报告延迟分布（例如 p50/p95/p99），避免把机器人执行时间、ASR/LLM 处理时间和 MQTT 网络时间混为一谈。

如需向另一端或仪表盘提供实时机器人状态，应另行定义低频遥测 Topic（建议形式：`/device/{Device}/v1/telemetry`）和负载；不要把连续状态快照伪装成任务 `Response`。Topic、负载、采样频率和 QoS 均须在实现前确认。

### 建议实施顺序

1. 确认设备名迁移、心跳/组件健康表示、会话 ID 和录制事件字段。
2. 建立共享协议、通信延迟和录制库；为每台 PC 提供独立入口。
3. 在两端本地录制并打通 MQTT 指令、响应、心跳和请求关联。
4. 更新 viewer 合并双端录制；以模拟 Broker/硬件无关数据验证时间对齐、断线恢复、重复消息、缺失数据与延迟统计。
5. 完成硬件和网络工作流验证后，再启用真实机器人联调。



## 字段说明

指令、查询和回包使用 `QoS=1`，心跳使用 `QoS=0` 和 `retain=false`。

| 字段 | 作用 |
|---|---|
| `Device` | 设备名。`scrub-nurse` 为 scrub-nurse PC 的设备代理，`flex-endo` 为 flex-endo PC 的设备代理。ASR+LLM 是 `flex-endo` 上的组件，不是独立设备。MQTT Topic 使用原值，ROS 2 名称空间用下划线拼写 |
| `type` | `Command` 下发指令，`Response` 回报任务状态，`Query` 请求重发已有任务的最新 `Response`，`Error` 回报协议或查询错误，`Heartbeat` 为心跳 |
| `timestamp` | 首次生成报文时的 Unix 毫秒 |
| `sequenceId` | 上位机按设备递增的日志序号，回包和查询沿用原指令值。心跳使用独立的 `uint32` 序号，进程重启时可归零 |
| `data.requestId` | 每条新指令的 UUID。同一设备上重发、查询和回包沿用原值，网关据此去重 |
| `data.ttlMs` | 指令和查询的有效期，单位毫秒。指令首次派发前校验 |
| `body.action` | 动作名。`move_to_startup_pose` 回原位，`grasp` 抓取，`deliver` 递送当前持械，`look_down` 朝下查看 |
| `body.target` | `grasp` 填工具标识，其余示例填 `null` |
| `body.params` | 可选的动作参数对象，省略时为 `{}`。查询的 `body` 填 `{}` |
| `body.eventSeq` | 任务状态序号，从 1 递增。上位机以较大的序号更新任务状态 |
| `body.state` | `ACCEPTED` 已受理，`RUNNING` 执行中，`SUCCEEDED` 完成，`REJECTED` 拒绝，`FAILED` 执行失败，`CANCELED` 已取消，`UNKNOWN` 待核实 |
| `body.code` / `body.message` | 机器可读状态码和说明。`OK` 表示当前阶段正常，`BUSY` 表示设备忙，`NOT_FOUND` 表示查询无记录 |
| `body.result` | 动作结果。姿态类回包的 `preset` 为预设名，抓取回包的 `target` 为工具标识。无结果时填 `{}` |
| `body.result.gripConfirmation` | `ACTUATOR_ACK` 为夹持执行器回执，`TOOL_CONFIRMED` 为本机已确认持械 |
| `body.result.outcome` | 递送结果。`RELEASED` 为到位并释放，`ARRIVED_HOLDING` 为到位并保持夹持，`ARRIVED_NO_RELEASE` 为测试递送到位并保持夹爪原状 |

抓取的 `target` 可填 `clip`（手术夹）、`curved_grasper`（弯抓钳）、`forceps`（镊子）、`gauze`（纱布）、`laparoscopic_scissors`（腹腔镜剪刀）、`mayo_scissors`（梅奥剪）、`needle_holder`（持针器）或 `straight_grasper`（直抓钳）。

## 双端心跳

每台 PC 上的设备代理通过自身 MQTT 客户端在连接或重连后立即发一个心跳，之后每 **30 秒**发送一次。每次填写当前 Unix 毫秒时间戳，`Device` 与 Topic 中的设备名一致，`data` 和 `body` 都填 `{}`。`flex-endo` 心跳表示设备代理在线，不单独证明 ASR/LLM 服务已就绪；语音组件健康状态按上文计划通过状态摘要报告。

Broker 按有效心跳的接收时间计时。首次收到前显示「等待心跳」，收到后显示「在线」，距最后一次有效心跳达到 **90 秒**时显示「离线」。再次收到有效心跳即恢复在线。

**scrub-nurse** `/device/scrub-nurse/v1/heartbeat`

```json
{
  "Device": "scrub-nurse",
  "type": "Heartbeat",
  "timestamp": 1796947200100,
  "sequenceId": 0,
  "data": {},
  "body": {}
}
```

**flex-endo** `/device/flex-endo/v1/heartbeat`

```json
{
  "Device": "flex-endo",
  "type": "Heartbeat",
  "timestamp": 1796947200200,
  "sequenceId": 0,
  "data": {},
  "body": {}
}
```

## 机械臂 1 · 回原位

**下发** `/device/scrub-nurse/v1/command`

```json
{
  "Device": "scrub-nurse",
  "type": "Command",
  "timestamp": 1796536800000,
  "sequenceId": 1,
  "data": {"requestId": "f49b63b3-fd49-4741-a4f5-89724e5256a7", "ttlMs": 5000},
  "body": {"action": "move_to_startup_pose", "target": null}
}
```

**受理回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536800040,
  "sequenceId": 1,
  "data": {"requestId": "f49b63b3-fd49-4741-a4f5-89724e5256a7"},
  "body": {
    "action": "move_to_startup_pose",
    "eventSeq": 1,
    "state": "ACCEPTED",
    "code": "OK",
    "message": "已受理回原位",
    "result": {}
  }
}
```

**终态回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536806210,
  "sequenceId": 1,
  "data": {"requestId": "f49b63b3-fd49-4741-a4f5-89724e5256a7"},
  "body": {
    "action": "move_to_startup_pose",
    "eventSeq": 2,
    "state": "SUCCEEDED",
    "code": "OK",
    "message": "已到达启动姿态",
    "result": {"preset": "startup_pose"}
  }
}
```

## 机械臂 1 · 抓取镊子

**下发** `/device/scrub-nurse/v1/command`

```json
{
  "Device": "scrub-nurse",
  "type": "Command",
  "timestamp": 1796536807000,
  "sequenceId": 2,
  "data": {"requestId": "db6b55b1-be5a-498f-bc63-84208d9250d8", "ttlMs": 5000},
  "body": {"action": "grasp", "target": "forceps"}
}
```

**受理回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536807040,
  "sequenceId": 2,
  "data": {"requestId": "db6b55b1-be5a-498f-bc63-84208d9250d8"},
  "body": {
    "action": "grasp",
    "eventSeq": 1,
    "state": "ACCEPTED",
    "code": "OK",
    "message": "已受理抓取镊子",
    "result": {}
  }
}
```

**终态回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536822030,
  "sequenceId": 2,
  "data": {"requestId": "db6b55b1-be5a-498f-bc63-84208d9250d8"},
  "body": {
    "action": "grasp",
    "eventSeq": 2,
    "state": "SUCCEEDED",
    "code": "OK",
    "message": "抓取流程完成，已确认持械",
    "result": {"target": "forceps", "gripConfirmation": "TOOL_CONFIRMED"}
  }
}
```

## 机械臂 1 · 递送

**下发** `/device/scrub-nurse/v1/command`

```json
{
  "Device": "scrub-nurse",
  "type": "Command",
  "timestamp": 1796536822400,
  "sequenceId": 3,
  "data": {"requestId": "c0f1b145-57d2-41b4-82d9-24cdea315a68", "ttlMs": 5000},
  "body": {"action": "deliver", "target": null}
}
```

**受理回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536822440,
  "sequenceId": 3,
  "data": {"requestId": "c0f1b145-57d2-41b4-82d9-24cdea315a68"},
  "body": {
    "action": "deliver",
    "eventSeq": 1,
    "state": "ACCEPTED",
    "code": "OK",
    "message": "已受理递送",
    "result": {}
  }
}
```

**终态回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536830320,
  "sequenceId": 3,
  "data": {"requestId": "c0f1b145-57d2-41b4-82d9-24cdea315a68"},
  "body": {
    "action": "deliver",
    "eventSeq": 2,
    "state": "SUCCEEDED",
    "code": "OK",
    "message": "递送到位，释放动作完成",
    "result": {"outcome": "RELEASED"}
  }
}
```

## Flex-Endo Example · Look Down

**下发** `/device/flex-endo/v1/command`

```json
{
  "Device": "flex-endo",
  "type": "Command",
  "timestamp": 1796536802000,
  "sequenceId": 1,
  "data": {"requestId": "1daafdca-ef3d-4d03-a73e-e586f3e3f2d5", "ttlMs": 5000},
  "body": {"action": "look_down", "target": null}
}
```

**受理回包** `/device/flex-endo/v1/response`

```json
{
  "Device": "flex-endo",
  "type": "Response",
  "timestamp": 1796536802040,
  "sequenceId": 1,
  "data": {"requestId": "1daafdca-ef3d-4d03-a73e-e586f3e3f2d5"},
  "body": {
    "action": "look_down",
    "eventSeq": 1,
    "state": "ACCEPTED",
    "code": "OK",
    "message": "已受理朝下查看",
    "result": {}
  }
}
```

**终态回包** `/device/flex-endo/v1/response`

```json
{
  "Device": "flex-endo",
  "type": "Response",
  "timestamp": 1796536804970,
  "sequenceId": 1,
  "data": {"requestId": "1daafdca-ef3d-4d03-a73e-e586f3e3f2d5"},
  "body": {
    "action": "look_down",
    "eventSeq": 2,
    "state": "SUCCEEDED",
    "code": "OK",
    "message": "已到达朝下查看姿态",
    "result": {"preset": "look_down"}
  }
}
```

## Flex-Endo 指令空白模板

### 字段说明

| 字段                                                     | 填写                                                         |
| -------------------------------------------------------- | ------------------------------------------------------------ |
| `Device`                                                 | 固定填写 `flex-endo`                                         |
| `body.action`                                            | 填新动作名，使用小写英文和下划线                             |
| `body.target` / `body.params`                            | 填动作目标和参数。默认值为 `null` 和 `{}`                    |
| `timestamp`、`sequenceId`、`data.requestId`              | 发送时生成。回包沿用原命令的序号和请求 ID                    |
| `body.state`、`body.code`、`body.message`、`body.result` | 填终态、状态码、说明和动作结果。终态的 `eventSeq` 按实际回包次数递增 |

### 报文模板

**下发** `/device/flex-endo/v1/command`

```json
{
  "Device": "flex-endo",
  "type": "Command",
  "timestamp": 0,
  "sequenceId": 0,
  "data": {"requestId": "", "ttlMs": 5000},
  "body": {"action": "", "target": null, "params": {}}
}
```

**受理回包** `/device/flex-endo/v1/response`

```json
{
  "Device": "flex-endo",
  "type": "Response",
  "timestamp": 0,
  "sequenceId": 0,
  "data": {"requestId": ""},
  "body": {
    "action": "",
    "eventSeq": 1,
    "state": "ACCEPTED",
    "code": "OK",
    "message": "",
    "result": {}
  }
}
```

**终态回包** `/device/flex-endo/v1/response`

```json
{
  "Device": "flex-endo",
  "type": "Response",
  "timestamp": 0,
  "sequenceId": 0,
  "data": {"requestId": ""},
  "body": {
    "action": "",
    "eventSeq": 2,
    "state": "",
    "code": "",
    "message": "",
    "result": {}
  }
}
```

## 任务状态查询

**查询任务状态** `/device/scrub-nurse/v1/query`（示例查询前文递送任务）

```json
{
  "Device": "scrub-nurse",
  "type": "Query",
  "timestamp": 1796536831000,
  "sequenceId": 3,
  "data": {"requestId": "c0f1b145-57d2-41b4-82d9-24cdea315a68", "ttlMs": 5000},
  "body": {}
}
```

**查无记录回包示例** `/device/scrub-nurse/v1/response`（若原请求已被设备遗忘）

```json
{
  "Device": "scrub-nurse",
  "type": "Error",
  "timestamp": 1796536831030,
  "sequenceId": 3,
  "data": {"requestId": "c0f1b145-57d2-41b4-82d9-24cdea315a68"},
  "body": {"code": "NOT_FOUND", "message": "设备网关未查到这条请求"}
}
```
