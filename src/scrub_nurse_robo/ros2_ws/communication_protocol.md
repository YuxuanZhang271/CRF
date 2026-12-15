# MQTT 双机械臂通信报文 v1

两台机械臂与上位机通过 MQTT Broker 交换 JSON 报文，ROS 2 在各设备内部传递控制和传感器消息。联调地址以部署配置为准，历史示例为 `192.168.31.216:1883`。每端连接或重连后立即发送心跳，此后每 30 秒发送一次。

[机械臂状态](#arm-state) · [夹爪状态](#gripper) · [器械识别](#instruments) · [手部定位](#hand) · [STOP](#stop) · [递送＋器械](#give) · [需求与验收](scrub_nurse_requirements.md)

> MQTT 传输请求、回包和心跳。实时数据和 RGB-D 使用[独立 WebSocket 服务](../../utilities/scrub_stream/README.md)。仓库中的 ROS 2 控制器不支持远端 STOP。

## 字段说明

指令、查询和回包用 `QoS=1`，心跳用 `QoS=0`。全部设 `retain=false`。控制报文上限 16 KiB，WebSocket `Data` 上限 64 KiB。

| 字段 | 作用 |
|---|---|
| `Device` | 设备名。`scrub-nurse` 为机械臂 1，`arm-02` 为机械臂 2，`voice-host` 为外部语音模型的心跳设备名。MQTT Topic 使用原值，ROS 2 名称空间用下划线拼写 |
| `type` | `Command` 下发指令，`Response` 回报任务状态，`Query` 请求重发已有任务的最新 `Response`，`Error` 回报协议或查询错误，`Heartbeat` 为心跳，`Data` 为独立遥测 |
| `timestamp` | 首次生成报文时的 Unix 毫秒 |
| `sequenceId` | 上位机按设备递增的日志序号，回包和查询沿用原指令值。心跳使用独立的 `uint32` 序号，进程重启时可归零 |
| `data.requestId` | 每条新指令的 UUID。同一设备上重发、查询和回包沿用原值，网关据此去重 |
| `data.taskId` | Voice Only 附加的任务编号，0 停止、1 回原位、17 抓取、18 抓取后递送。18 的两条指令使用不同的 `requestId` 和 `sequenceId`。网关仍按动作执行，按请求 ID 去重，无需回传任务编号 |
| `data.ttlMs` | 指令和查询的有效期，单位毫秒。普通指令首次派发前校验。已送达的有效 STOP 例外 |
| `body.action` | 动作名。`move_to_startup_pose` 回原位，`stop` 停止运动，`grasp` 抓取，`deliver` 递送当前持械，`look_down` 朝下查看 |
| `body.target` | `grasp` 填工具标识，其余示例填 `null` |
| `body.params` | 可选的动作参数对象，省略时为 `{}`。查询的 `body` 填 `{}` |
| `body.eventSeq` | 任务状态序号，从 1 递增。上位机以较大的序号更新任务状态 |
| `body.state` | `ACCEPTED` 已受理，`RUNNING` 执行中，`SUCCEEDED` 完成，`REJECTED` 拒绝，`FAILED` 执行失败，`CANCELED` 已取消，`UNKNOWN` 待核实 |
| `body.code` / `body.message` | 机器可读状态码和说明。`OK` 表示当前阶段正常，`BUSY` 表示设备忙，`NOT_FOUND` 表示查询无记录 |
| `body.result` | 动作结果。姿态类回包的 `preset` 为预设名，抓取回包的 `target` 为工具标识。无结果时填 `{}` |
| `body.result.gripConfirmation` | `ACTUATOR_ACK` 为夹持执行器回执，`TOOL_CONFIRMED` 为本机已确认持械 |
| `body.result.outcome` | 递送结果。`RELEASED` 为到位并释放，`ARRIVED_HOLDING` 为到位并保持夹持，`ARRIVED_NO_RELEASE` 为测试递送到位并保持夹爪原状 |

抓取的 `target` 可填 `clip`（手术夹）、`curved_grasper`（弯抓钳）、`forceps`（镊子）、`gauze`（纱布）、`laparoscopic_scissors`（腹腔镜剪刀）、`mayo_scissors`（梅奥剪）、`needle_holder`（持针器）或 `straight_grasper`（直抓钳）。

<details>
<summary>上报字段与重连规则</summary>

| 字段 | 含义 |
|---|---|
| `sequenceId` / `data.source.sourceSequence` | 设备上报序号 / 单条数据流序号，重启后重置 |
| `data.messageId` | 单条上报的 UUID，用于去重 |
| `data.requestId` | 关联的任务 ID，无关联时为 `null` |
| `data.sessionId` | 可选的录制 UUID。Windows 本地录制时为 `null` |
| `data.source.stamp` / `data.frameId` | ROS 采样时刻（秒、纳秒）和坐标系 |
| `data.dropped` | 网关累计未提交的上报包数 |

`Data` 无需回包。重连后重新上报当前状态，不补传离线记录。接收端另记到达时间。

</details>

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

<a id="arm-state"></a>

## 机械臂 1 · 关节与末端状态

有新样本或状态变化时上报，默认最高 **50 Hz**。六轴按名称排序，缺失值填 `null`。

**上报** `/stream/robot`

```json
{
  "Device": "scrub-nurse",
  "type": "Data",
  "timestamp": 1796536807150,
  "sequenceId": 123,
  "data": {
    "schemaVersion": 1,
    "stream": "robot.state",
    "messageId": "82fb8f0a-21dc-4721-90e3-e778a5a7daa3",
    "sessionId": null,
    "requestId": "db6b55b1-be5a-498f-bc63-84208d9250d8",
    "frameId": "base_link",
    "dropped": 0,
    "source": {
      "kind": "ros2",
      "topic": "/joint_states",
      "stamp": {"sec": 1796536807, "nanosec": 120000000},
      "clockId": "ros_system",
      "sourceSequence": 56
    }
  },
  "body": {
    "status": "OK",
    "jointNames": [
      "shoulder_pan_joint", "shoulder_lift_joint", "elbow_joint",
      "wrist_1_joint", "wrist_2_joint", "wrist_3_joint"
    ],
    "positionRad": [0.1, -0.2, 0.3, 0.0, 0.1, -0.1],
    "velocityRadS": [0.0, 0.01, 0.0, 0.0, 0.0, -0.01],
    "effortNm": [0.1, 0.2, 0.1, 0.0, 0.0, 0.1],
    "reference": {
      "topic": "/scaled_joint_trajectory_controller/controller_state",
      "stamp": {"sec": 1796536807, "nanosec": 119000000},
      "positionRad": [0.1, -0.2, 0.3, 0.0, 0.1, -0.1],
      "velocityRadS": [0.0, 0.01, 0.0, 0.0, 0.0, -0.01]
    },
    "tcp": {
      "frameId": "world",
      "childFrameId": "tcp",
      "stamp": {"sec": 1796536807, "nanosec": 120000000},
      "positionM": [0.32, 0.21, 0.91],
      "orientationXyzw": [0, 0, 0, 1]
    }
  }
}
```

<details>
<summary>状态与单位</summary>

`OK` 正常，`NO_FEEDBACK` 无反馈，`STALE` 超过 500 ms，`INCOMPLETE` 关节数据不全。

位置用 rad，速度用 rad/s，力矩用 N·m。`reference` 为控制器参考值，`tcp` 为末端位姿，位置用米，姿态用 xyzw 四元数。

</details>

<a id="gripper"></a>

## 机械臂 1 · 夹爪状态

每次抓取开始时上报一次，之后仅在命令或状态变化时上报。**执行器回执不能证明已夹住器械。**

**上报** `/stream/robot`

```json
{
  "Device": "scrub-nurse",
  "type": "Data",
  "timestamp": 1796536820132,
  "sequenceId": 775,
  "data": {
    "schemaVersion": 1,
    "stream": "robot.gripper",
    "messageId": "82fb8f0a-21dc-4721-90e3-e778a5a7daa4",
    "sessionId": null,
    "requestId": "db6b55b1-be5a-498f-bc63-84208d9250d8",
    "frameId": null,
    "dropped": 0,
    "source": {
      "kind": "ros2",
      "topic": "/gripper/state",
      "stamp": {"sec": 1796536820, "nanosec": 120000000},
      "clockId": "ros_system",
      "sourceSequence": 3
    }
  },
  "body": {
    "command": "GRASP",
    "state": "ACTUATOR_ACK",
    "ack": "GRASP_DONE",
    "positionM": null,
    "forceN": null,
    "graspRequestId": "db6b55b1-be5a-498f-bc63-84208d9250d8"
  }
}
```

<details>
<summary>夹爪命令与状态</summary>

- 命令为 `RESET`、`GRASP`、`RELEASE`、`MAGNET` 或 `GRIPPER_SERVO`。
- 状态为 `UNKNOWN`、`EXECUTING`、`ACTUATOR_ACK` 或 `FAILED`。
- `graspRequestId` 关联最近一次抓取。无开度和力传感器时，`positionM`、`forceN` 填 `null`。

</details>

<a id="instruments"></a>

## 机械臂 1 · 器械识别

检测端提供结构化结果时上报。需要实时跟踪时，随坐标变化更新。

**上报** `/stream/perception`

```json
{
  "Device": "scrub-nurse",
  "type": "Data",
  "timestamp": 1796536821232,
  "sequenceId": 831,
  "data": {
    "schemaVersion": 1,
    "stream": "perception.instrument",
    "messageId": "82fb8f0a-21dc-4721-90e3-e778a5a7daa5",
    "sessionId": null,
    "requestId": "db6b55b1-be5a-498f-bc63-84208d9250d8",
    "frameId": "camera1_color_optical_frame",
    "dropped": 0,
    "source": {
      "kind": "ros2",
      "topic": "/instrument/detections",
      "stamp": {"sec": 1796536821, "nanosec": 220000000},
      "clockId": "ros_system",
      "sourceSequence": 2
    }
  },
  "body": {
    "status": "OK",
    "counts": {"forceps": 1},
    "objects": [
      {
        "target": "forceps",
        "confidence": 0.96,
        "obbPx": [[10, 12], [80, 12], [80, 31], [10, 31]],
        "keypoints": [[12, 22, 0.9], [43, 22, 0.93], [77, 22, 0.95]]
      }
    ]
  }
}
```

<details>
<summary>空视野与识别异常</summary>

- 未检测到器械时，`counts={}`、`objects=[]`。无图像或推理失败时，`status` 为 `NO_FRAME` 或 `ERROR`，`counts=null`。
- `obbPx` 为四个像素顶点。`keypoints` 为 [x, y, 置信度]，缺失时填 `null`。仅坐标或置信度变化不重发。

</details>

<a id="hand"></a>

## 机械臂 1 · 手部定位

仅在递送期间上报，最高 **20 Hz**。手部不可见或定位数据超过 500 ms 时，发送 `visible=false`、`pose=null`。

**上报** `/stream/perception`

```json
{
  "Device": "scrub-nurse",
  "type": "Data",
  "timestamp": 1796536824432,
  "sequenceId": 994,
  "data": {
    "schemaVersion": 1,
    "stream": "perception.hand",
    "messageId": "82fb8f0a-21dc-4721-90e3-e778a5a7daa6",
    "sessionId": null,
    "requestId": "c0f1b145-57d2-41b4-82d9-24cdea315a68",
    "frameId": "world",
    "dropped": 0,
    "source": {
      "kind": "ros2",
      "topic": "/delivery/hand_pose",
      "stamp": {"sec": 1796536824, "nanosec": 420000000},
      "clockId": "ros_system",
      "sourceSequence": 3
    }
  },
  "body": {
    "phase": "TRACKING",
    "side": "right",
    "visible": true,
    "pose": {
      "positionM": [0.36, -0.12, 0.96],
      "orientationXyzw": [0, 0, 0, 1]
    }
  }
}
```

<details>
<summary>递送阶段与坐标</summary>

`WAITING_HAND` 等待手部、`MOVING_TO_START` 移至起点、`TRACKING` 跟踪、`PAUSED` 暂停、`RELEASING` 释放。停止或结束时不再上报。

位置用米，姿态用 xyzw 四元数。姿态未知时，仅将 `orientationXyzw` 设为 `null`。

</details>

<a id="stop"></a>

## 机械臂 1 · STOP

> 本节规定新版协议。集成 WebUI、Voice Only 和 [Broker 控制台](../../utilities/mqtt_broker/standalone/README.md)已支持发送。仓库中的旧版 ROS 网关仍有忙碌和过期限制，控制节点尚未实现 STOP。联调前需确认 Ubuntu 端版本。

有效 STOP 优先受理，不受任务忙、普通队列已满或动作 TTL 限制。停止运动，取消后续步骤，不主动松爪。

**下发** `/device/scrub-nurse/v1/command`

```json
{
  "Device": "scrub-nurse",
  "type": "Command",
  "timestamp": 1796536799500,
  "sequenceId": 10,
  "data": {"requestId": "f581fe5c-5603-4615-b4ae-9ae8952c880f", "ttlMs": 5000},
  "body": {"action": "stop", "target": null}
}
```

**受理回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536799510,
  "sequenceId": 10,
  "data": {"requestId": "f581fe5c-5603-4615-b4ae-9ae8952c880f"},
  "body": {
    "action": "stop",
    "eventSeq": 1,
    "state": "ACCEPTED",
    "code": "OK",
    "message": "已受理停止请求",
    "result": {}
  }
}
```

**执行中回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536799520,
  "sequenceId": 10,
  "data": {"requestId": "f581fe5c-5603-4615-b4ae-9ae8952c880f"},
  "body": {
    "action": "stop",
    "eventSeq": 2,
    "state": "RUNNING",
    "code": "OK",
    "message": "正在取消运动并核对关节反馈",
    "result": {}
  }
}
```

**终态回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536799820,
  "sequenceId": 10,
  "data": {"requestId": "f581fe5c-5603-4615-b4ae-9ae8952c880f"},
  "body": {
    "action": "stop",
    "eventSeq": 3,
    "state": "SUCCEEDED",
    "code": "OK",
    "message": "已确认停稳",
    "result": {
      "stopped": true,
      "motion_state": "STOPPED",
      "feedbackStampNs": 1796536799810000000,
      "maxVelocityRadS": 0.008,
      "settledMs": 206,
      "canceledRequestId": null,
      "canceledGoalIds": []
    }
  }
}
```

**停稳条件** 控制器确认取消，活动目标均已结束。默认要求六轴速度绝对值均 ≤ 0.02 rad/s，持续 ≥ 0.2 秒，反馈距今 ≤ 0.25 秒。

> **4 秒内未确认停稳** 则返回 `UNKNOWN / STOP_UNCONFIRMED`。原任务取消不代表已停稳。软件 STOP 不能替代实体急停。

<details>
<summary>查看未确认回包与重试规则</summary>

**未确认回包** `/device/scrub-nurse/v1/response`

```json
{
  "Device": "scrub-nurse",
  "type": "Response",
  "timestamp": 1796536803550,
  "sequenceId": 10,
  "data": {"requestId": "f581fe5c-5603-4615-b4ae-9ae8952c880f"},
  "body": {
    "action": "stop",
    "eventSeq": 3,
    "state": "UNKNOWN",
    "code": "STOP_UNCONFIRMED",
    "message": "未确认停稳，请核查控制器和关节反馈",
    "result": {"stopped": null}
  }
}
```

- 未确认时拦截普通运动，允许查询和新 STOP。迟到的停稳确认可更新结果。
- 新 STOP 使用新 UUID。原 ID 重发只回放最新回包。原任务与 STOP 分别查询。
- 已发往 Arduino 的动作无法撤销。SQLite 写入失败时只在内存保留回包。
- 新版控制器需支持配置停稳参数。`feedbackStampNs` 用纳秒，`canceledGoalIds` 用十六进制。

</details>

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

<a id="give"></a>

## 控制台 · 递送＋器械

**① [抓取镊子](#grasp) → ② 确认抓取成功 → ③ [递送](#deliver)**

控制台先发 `grasp`。抓取成功（`SUCCEEDED / OK`）、器械匹配且收到 `ACTUATOR_ACK` 后，再用新的 `requestId` 和 `sequenceId` 发 `deliver`。

每步最多等待 **120 秒**。失败、超时、STOP、断线或结果未知时，取消自动递送。

<details>
<summary>回包匹配与中断规则</summary>

控制台按设备、请求 ID、序号和动作匹配回包，只处理递增的 `eventSeq`。查询或迟到的回包不会恢复已中断的递送。关闭网页不会停止已提交的任务。

</details>

<a id="grasp"></a>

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
    "message": "抓取流程完成，执行器已确认",
    "result": {"target": "forceps", "gripConfirmation": "ACTUATOR_ACK"}
  }
}
```

<a id="deliver"></a>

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

