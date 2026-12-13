# MQTT 双机械臂通信报文 v1



该协议采用基于DDS的“客户端-发送端“通信，通过订阅特定topic完成    双机械臂<------>Broker<------>语音模块     的通信

当前先用同一局域网Xiaomi_94007联调，设备初始化接入该Broker地址以及端口：**192.168.31.216:1883**

并每隔30s通过各自的心跳topic发布一条心跳，以告知Broker该设备的存活状态，可以先用mqttx软件进行可视化通信测试。

以下是json包的字段说明，时间戳和uuid由python/C的功能包生成。



机械臂2的协议需要做进一步补充和更改，详见example和模版。



## 字段说明

指令、查询和回包使用 `QoS=1`，心跳使用 `QoS=0` 和 `retain=false`。

| 字段 | 作用 |
|---|---|
| `Device` | 设备名。`scrub-nurse` 为机械臂 1，`arm-02` 为机械臂 2，`voice-host` 为外部语音模型的心跳设备名。MQTT Topic 使用原值，ROS 2 名称空间用下划线拼写 |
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

## 三端心跳

每端通过自身 MQTT 客户端在连接或重连后立即发一个心跳，之后每 **30 秒**发送一次。每次填写当前 Unix 毫秒时间戳，`Device` 与 Topic 中的设备名一致，`data` 和 `body` 都填 `{}`。

Broker 按有效心跳的接收时间计时。首次收到前显示「等待心跳」，收到后显示「在线」，距最后一次有效心跳达到 **90 秒**时显示「离线」。再次收到有效心跳即恢复在线。

**外部语音模型** `/device/voice-host/v1/heartbeat`

```json
{
  "Device": "voice-host",
  "type": "Heartbeat",
  "timestamp": 1796947200000,
  "sequenceId": 0,
  "data": {},
  "body": {}
}
```

**机械臂 1** `/device/scrub-nurse/v1/heartbeat`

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

**机械臂 2** `/device/arm-02/v1/heartbeat`

```json
{
  "Device": "arm-02",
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

## 机械臂 2 Example · Look Down

**下发** `/device/arm-02/v1/command`

```json
{
  "Device": "arm-02",
  "type": "Command",
  "timestamp": 1796536802000,
  "sequenceId": 1,
  "data": {"requestId": "1daafdca-ef3d-4d03-a73e-e586f3e3f2d5", "ttlMs": 5000},
  "body": {"action": "look_down", "target": null}
}
```

**受理回包** `/device/arm-02/v1/response`

```json
{
  "Device": "arm-02",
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

**终态回包** `/device/arm-02/v1/response`

```json
{
  "Device": "arm-02",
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

## 机械臂 2 指令空白模板

### 字段说明

| 字段                                                     | 填写                                                         |
| -------------------------------------------------------- | ------------------------------------------------------------ |
| `Device`                                                 | 机械臂 2 填 `arm-02`或者自己起个名字                         |
| `body.action`                                            | 填新动作名，使用小写英文和下划线                             |
| `body.target` / `body.params`                            | 填动作目标和参数。默认值为 `null` 和 `{}`                    |
| `timestamp`、`sequenceId`、`data.requestId`              | 发送时生成。回包沿用原命令的序号和请求 ID                    |
| `body.state`、`body.code`、`body.message`、`body.result` | 填终态、状态码、说明和动作结果。终态的 `eventSeq` 按实际回包次数递增 |

### 报文模板

**下发** `/device/arm-02/v1/command`

```json
{
  "Device": "arm-02",
  "type": "Command",
  "timestamp": 0,
  "sequenceId": 0,
  "data": {"requestId": "", "ttlMs": 5000},
  "body": {"action": "", "target": null, "params": {}}
}
```

**受理回包** `/device/arm-02/v1/response`

```json
{
  "Device": "arm-02",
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

**终态回包** `/device/arm-02/v1/response`

```json
{
  "Device": "arm-02",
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

**查询任务状态** `/device/scrub-nurse/v1/query`

```json
{
  "Device": "scrub-nurse",
  "type": "Query",
  "timestamp": 1796536831000,
  "sequenceId": 4,
  "data": {"requestId": "3f5c76a4-f0a0-4829-b672-62f4d30f5e48", "ttlMs": 5000},
  "body": {}
}
```

**查无记录回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Error",
  "timestamp": 1796536831030,
  "sequenceId": 4,
  "data": {"requestId": "3f5c76a4-f0a0-4829-b672-62f4d30f5e48"},
  "body": {"code": "NOT_FOUND", "message": "设备网关未查到这条请求"}
}
```

