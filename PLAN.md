# CRF 后续开发计划

本期重点是[双机通信](#3-p3-双机通信与集中录制)、[WebUI 任务](#4-webui-任务与-mqtt-v1)和[状态栏与性能卡](#5-dashboard-布局与-mqtt-latency)。主程序继续使用 [PowerShell 启动器](README.md#run)，保留三个公开开关。

## 1. 先验证退出与任务切换

- [ ] 把后端的 8 种组件开关组合纳入持续回归。模拟全部硬件和模型，分别覆盖配置禁用、命令行禁用和两者组合。确认禁用项不会被重新启用。
- [ ] 在获准的实机测试中核对 Ctrl+C、Dashboard 结束会话和 INTERRUPT 的设备确认记录。检查语音模型加载或释放较慢时，停止请求和确认不依赖语音线程退出。记录 UR5 和 Flex 各自的确认结果及耗时。模拟测试无法替代这一步。
- [ ] 分别在 Test 和 Full 模式验证语音与界面跟踪。覆盖 Freedrive、设备未就绪、切换校正、观察超时和等待期间 Stop。拒绝请求应保持原目标，较新的相机选择不得被回滚。
- [ ] 对录制写入中断、队列饱和和相机短暂掉帧做联合测试。确认控制和预览仍可用，诊断能区分录制失败与相机失败，回放可读取已写入的分段。

## 2. P2 组件配置和预览模式

### 2.1 分离组件配置解析

涉及 [设备配置](src/utilities/config.py) 和 [标定工具](src/scope/calibrate/)。

- [ ] 复用设备识别、完整本机配置优先级和仓库相对路径解析，分别提供相机、机器人、驱动、语音、视觉和录制配置读取接口。
- [ ] 标定录制和默认内参输出只读取需要的配置。显式指定输入及输出文件的离线求解不依赖设备配置。
- [ ] 用无效的模拟气泵端口验证标定工具仍可解析相机设置。相机参数无效时，工具应在打开设备前报错。主启动器继续在启动硬件前验证完整配置。

### 2.2 精简无机器人预览

涉及 [应用组装](src/app.py)、[控制节点](src/flex_endo_robo/control_node.py) 和 [任务协调](src/utilities/runtime/tasks.py)。

- [ ] 定义预览所需的最小控制接口。使用 `-NoFlexEndo` 时跳过 URDF、KDL 初始化和机器人 125 Hz 控制线程。
- [ ] 给数字变焦任务提供独立计时机制。保留停止和数字变焦（当前运行时 ID 0、3、4）、状态快照、语音、相机校正和录制。拒绝需要硬件的任务且不改变现有选择。
- [ ] 交叉验证 `-NoSCOPE` 时只保留采集和预览，`-NoLLM` 时 LISTEN 保持禁用。检查旧录制仍能独立回放。

### 2.3 整理界面状态和控制边界

- [ ] 统一 Dashboard 与 Live View 的相机版本、请求等待和锁定状态。用 Node 测试模拟乱序响应、断线重连和多窗口同时切换。
- [ ] 将 Freedrive 进入条件收拢到机器人模块，保留控制锁、输入租约、CB3 兼容调用及停止确认。让 HTTP 层负责参数校验与响应。
- [ ] 继续收拢任务执行器中的原生驱动状态判断。使用模拟反馈对照验证任务完成、拒绝、限位及超时语义。

## 3. P3 双机通信与集中录制

Windows 端自动托管本机 Broker，只与 `scrub-nurse` 网关通信。[任务表](TASKS.md)中的 1、17、18 仅从 WebUI 发往远端。已受理的 Task 0 同时走本机停止和远端 STOP 请求两条路径。`voice-host` 仍集成在 `flex-endo`，语音映射、LISTEN、录制和回放接口不变。

### 3.1 源码迁移与部署

| 目录 | 所属系统 | 范围 |
|---|---|---|
| [utilities/mqtt_broker](src/utilities/mqtt_broker/README.md) | Windows · flex-endo | Mosquitto 启停、ACL、Paho 客户端、握手、指令和回包处理。复用现有 Dashboard，不启动独立控制台。 |
| [scrub_nurse_robo/ros2_ws/src](src/scrub_nurse_robo/ros2_ws/src/) | Ubuntu · scrub-nurse | 保留原始 ROS 2 包。Windows 不加载或改造远端代码，不配置或测试其依赖。 |

- [x] Windows 使用 [pyproject.toml](pyproject.toml) 声明的 Paho 及本机 Mosquitto。运行文件、锁、生成的配置和配对密钥均不入 Git。
- [x] [启动器](src/flex_endo_robo/flex_endo/Start-FlexControl.ps1) 和 [后端](src/app.py) 使用同一份[设备配置](src/utilities/config.py)。优先读取 `config/flex-endo.local.json`，回退到 [示例](config/flex-endo.example.json)。按 `mqtt.broker_host` 和 `mqtt.broker_port` 绑定指定本机网卡。启动原生驱动前检查 KDL 导入。
- [x] 原版网关使用 ROS 参数 `mqtt_host`、`mqtt_port` 以及环境变量 `SN_MQTT_USERNAME`、`SN_MQTT_PASSWORD`。[远端配置示例](config/scrub-nurse.example.json)仅供对照。局域网使用独立控制端和网关凭据，详见[连接说明](src/utilities/mqtt_broker/README.md#connection)。

### 3.2 自动启动与握手

1. **启动。** 保留现有三个公开开关。启动器完成配置校验后自动托管一个 Broker，由 `broker.py` 管理 Mosquitto。检查进程、端口和状态目录锁。端口冲突、依赖缺失或绑定失败时在 COMM 显示原因并禁用远端任务，不接管未知服务。对端缺席不阻塞本机预览、控制和停止。
2. **订阅。** [应用后端](src/app.py) 在后台连接本机 Broker，确认 CONNACK 和回包、心跳订阅的 SUBACK。只监听 `scrub-nurse`。启动、连接和握手均不发机器人动作，也不扫描其他设备。
3. **握手。** 源网关没有 Hello 接口。将当前连接完成订阅后收到的首个合法、非保留 `Heartbeat` 作为握手完成条件。网关连接或重连时立即发一次，此后每 30 秒一次。错过首包时等下一次。按本机单调时钟计时，90 秒无有效心跳即离线。Broker 或订阅断开时立即失效，重连后重新握手。不使用旧缓存解锁按钮。
4. **就绪边界。** 心跳只证明网关在线。源 launch 先启动网关，控制节点延迟约 10 秒启动。实际能否执行由远端受理回包决定。遇到 `NOT_READY` 或 `BUSY` 显示原因，不自动重试。
5. **退出。** 先禁止新派发和 Give 的后续步骤，保留本机停止确认流程，再关闭客户端、Broker 和本次启动的 Mosquitto 子进程。覆盖 Ctrl+C、Dashboard STOP、后端启动失败及异常退出。断开 MQTT 不代表远端运动已经停止。

### 3.3 集中录制、回放与时延

**本期仅更新实时显示。** 当前 `mqtt_bridge.py` 对外只发 `heartbeat` 和 `response`（含 `Error`）。本机根据心跳判断网关是否在线。关节、速度、真实运动、图像、音频、检测和日志没有对应的 MQTT 数据流。暂不增加遥测 Topic 或要求远端实现新接口。

- [x] 在后端维护线程安全的实时缓存。按连接代次、请求 ID 和事件序号更新，实时 HTTP 响应只读缓存，不在运动锁中等待网络。新字段仅在 Dashboard 的 `/api/state`、`/api/performance` 响应副本上合并。
- [x] [录制器](src/utilities/runtime/status.py) 也会调用 `app_state()` 和 `PerformanceMonitor.snapshot()`。保持这两个共享快照、现有命令审计、schema v3、媒体旁路、SDK 归档及[回放](src/utilities/recording/viewer.py)不变。不给 recorder 新增 MQTT 事件或订阅。
- [x] Performance 的 MQTT 指标按第 5 节实时计算。仅保存当前显示所需的短时样本，不写入录制。

**后续目标。** 待 `scrub-nurse` 支持全量广播后，由 `flex-endo` 统一录制本机和远端数据，`scrub-nurse` 不另建录制会话。届时再确定数据流编码、分片、带宽和排队策略。沿用单个 `session_id`、分段 JSONL 和媒体旁路，保存来源、流、`clock_id`、源序号、采集、发送及接收时间。按 NTP/PTP 实测误差对齐时间线，标记断线、乱序、缺片和溢出，保持旧录制可读。单向延时分析、语音广播和跨机语音任务另行规划。

## 4. WebUI 任务与 MQTT v1

### 4.1 按钮、编号和执行端

[Dashboard](src/utilities/ui/dashboard.js) 从 `/api/config` 获取按钮。目前 `/api/task` 接受本机 ID 0–16，ID 1 是前进，ID 12 是复位。**新版 Index 1 不能直接提交给旧接口。** 给按钮显式区分显示编号、设备和运行时动作。

| WebUI 按钮 | 执行路径 | MQTT `body.action` | `body.target` |
|---|---|---|---|
| 0 Stop · INTERRUPT | 本机停止并独立请求远端停止 | `stop`（确认停稳后请求松爪） | `null` |
| 1 Reset · FlexEndo（默认） | 本机 ID 12 | 不发送 | — |
| 1 Reset · ScrubNurse | 仅远端复位 | `move_to_startup_pose` | `null` |
| 17 Grab | 选择器械后单独抓取 | `grasp` | 器械标识 |
| 18 Give | 选择器械后连续完成抓取和递送 | 第一步 `grasp`，第二步 `deliver` | 第一步为器械标识，第二步为 `null` |

- [x] 本机 WebUI 按 [TASKS.md](TASKS.md) 显示编号，Index 2–12 映射到本机 ID 1–11，0、13–16 沿用原 ID。同步按钮高亮、标题、任务反馈和快捷键提示，保留 INTERRUPT 和 TRACKING 的独立入口。旧 API、[语音映射](src/llm/mapping.py) 和执行器继续使用原 ID。任务 1 的两个目标明确分开，一次点击只操作一端。
- [x] 远端按钮通过独立的请求结构（`POST /api/scrub-nurse/task`，接收 `index`、`target` 和防止重复提交的 `revision`）进入[共享协调器](src/utilities/runtime/tasks.py)，再交给远端适配层。校验设备、白名单、器械、握手、关闭状态和在途请求。保留原有停止、Freedrive、任务切换与控制锁约束。协调器只在锁内检查和登记，网络派发与等待回包均在锁外进行。禁止前端传任意 Topic 或动作，任务 1、17、18 不允许由 LLM、快捷键或回放派发到远端。
- [x] 17、18 共用独立器械选择器，不借用 SCOPE 跟踪类别。源控制器支持 `clip`、`curved_grasper`、`forceps`、`gauze`、`laparoscopic_scissors`、`mayo_scissors`、`needle_holder`、`straight_grasper`。未选择时禁用这两个按钮。
- [x] 握手前、离线、请求在途或结果未核实时禁用远端按钮，后端重复校验，防止双击和多窗口重复提交。远端任务状态独立于本机 `TaskState`。`-NoLLM` 和 `-NoSCOPE` 不影响 WebUI 远端任务。`-NoFlexEndo` 只禁用本机机器人，界面明确标注远端执行目标，离线回归始终使用模拟对端。
- [x] 已受理的 Task 0（含快捷键和语音 Stop）以及 Dashboard 会话 STOP 撤销尚未发出的任务和递送。握手在线时优先发送独立 `stop` 请求，无需等待原任务结束。保留原任务 ID、序号和状态，防止迟到回包触发递送。离线不补发。匹配的 STOP 回包需要同时包含 `SUCCEEDED`、`OK`、停稳和松爪确认以及有效的松爪时间戳。
- [x] **远端确认停稳后会请求松爪，手持器械可能掉落。** 旧版控制器可能拒绝 `stop`。界面独立显示 `BUSY`、`UNSUPPORTED_ACTION`、离线及超时。本机确认不表示远端已停止。

### 4.2 Task 18 的两步流程

`sn_control_node_mag.py` 的其他入口虽有 `grasp_and_deliver`，但 MQTT 对应的 `arm_task_callback` 分别处理 `move_to_startup_pose`、`grasp`、`deliver` 和 `stop`。因此 **一次 Give 点击由后端串联两条命令**，不发送 `give` 或 `grasp_and_deliver`。

1. 创建一个本地操作 ID，锁定所选器械，显示「抓取中 1/2」。发出 `grasp` 请求 A，给整次操作保留远端任务占用权。
2. 只在 A 的匹配回包为 `SUCCEEDED`、`result.target` 一致且收到当前实现的 `gripConfirmation=ACTUATOR_ACK` 后继续。该值代表执行器回执，不代表传感器确认持械。`ACCEPTED`、PUBACK 或 Task 17 的成功回包均不能触发递送。
3. 原子检查操作仍有效、连接代次未变、未中断且未发过第二步。显示「递送中 2/2」，以新 UUID、新序号和新时间戳发出带 `params.expectedTarget` 的 `deliver` 请求 B。两步都成功才结束 Give。分别呈现 `RELEASED`、`ARRIVED_HOLDING` 和测试模式的 `ARRIVED_NO_RELEASE`，只有第一种显示已释放。
4. 任一步失败、拒绝、取消、超时、断线或结果未知时，中止自动衔接。重连查询和迟到回包只更新已发步骤的结果，不恢复自动递送。抓取成功后递送失败要保留两步结果，提示可能仍持械，不自动重新抓取。已有持械记录时远端可能拒绝新抓取，不跳过第一步。

### 4.3 现有网关的报文约定

所有设备 Topic 共用前缀 `/device/scrub-nurse/v1/`，所有报文的 `Device` 均为 `scrub-nurse`，包括本机发出的指令。MQTT 5.0，`retain=false`。本期不使用 `/device/flex-endo/v1/voice/*`，不广播本机状态或语音。

| 后缀 | 方向 | QoS | 用途 |
|---|---|---|---|
| `heartbeat` | 网关 → 本机 | 0 | `Heartbeat`，`data`、`body` 均为 `{}`，独立 uint32 序号 |
| `response` | 网关 → 本机 | 1 | `Response` 或 `Error`，按请求关联 |
| `command` | 本机 → 网关 | 1 | `Command`，远端复位、抓取、递送及独立 STOP 请求 |
| `query` | 本机 → 网关 | 1 | `Query`，仅恢复已发请求的状态，不执行动作 |

- 指令用 UTF-8 JSON，最大 16 KiB。`timestamp` 为 Unix 毫秒，`sequenceId` 为 uint32，每条新指令生成唯一的 `data.requestId`。沿用源控制台的 `ttlMs=5000` 和 MQTT `MessageExpiryInterval=5` 秒。时钟需对齐，有效期用于受理检查，不能作为任务执行时限。
- `body` 只含 `action`、`target` 和可省略的空 `params`。不传 `recipient`、UI 编号或本地操作 ID。MQTT 5 的 `ResponseTopic` 指向同设备的 `response`，`CorrelationData` 为请求 UUID 的 UTF-8 字节。
- 按设备、请求 ID、序号及动作核对 `Response`，仅接受递增的 `body.eventSeq`。保留 `state`、`code`、`message`、`result`。`ACCEPTED`、`RUNNING` 表示受理和执行。终态为 `SUCCEEDED`、`FAILED`、`REJECTED`、`CANCELED`。`UNKNOWN` 可被后续确认更新。`Error` 按请求 ID 和序号关联，单独展示错误码与说明。
- 网关用 SQLite 保存请求和最近一次回包，断线期间不会保证主动补发。重新握手后对未决的复位、抓取、递送请求用原 UUID 和原序号、新时间戳及有效期、空 `body` 查询。`PENDING`、`NOT_FOUND` 或未收到结果均不能据此判定成功或重发动作。防止客户端重连后自动排出旧命令。同一 UUID 不得改写原指令内容。

### 4.4 报文示例

**心跳** `/device/scrub-nurse/v1/heartbeat`

```json
{"Device":"scrub-nurse","type":"Heartbeat","timestamp":1796536799000,"sequenceId":0,"data":{},"body":{}}
```

**Task 0 的远端停止请求** `/device/scrub-nurse/v1/command`。原版控制器会拒绝此动作。

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536799500,"sequenceId":0,
 "data":{"requestId":"f581fe5c-5603-4615-b4ae-9ae8952c880f","ttlMs":5000},
 "body":{"action":"stop","target":null}}
```

**Task 1 的远端复位** `/device/scrub-nurse/v1/command`

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536800000,"sequenceId":1,
 "data":{"requestId":"f49b63b3-fd49-4741-a4f5-89724e5256a7","ttlMs":5000},
 "body":{"action":"move_to_startup_pose","target":null}}
```

**Task 18 的抓取请求 A** `/device/scrub-nurse/v1/command`。Task 17 使用同一格式，收到抓取终态后结束。

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536807000,"sequenceId":2,
 "data":{"requestId":"db6b55b1-be5a-498f-bc63-84208d9250d8","ttlMs":5000},
 "body":{"action":"grasp","target":"forceps"}}
```

**请求 A 的受理和终态** `/device/scrub-nurse/v1/response`。以下是两条独立消息。

```json
{"Device":"scrub-nurse","type":"Response","timestamp":1796536807040,"sequenceId":2,
 "data":{"requestId":"db6b55b1-be5a-498f-bc63-84208d9250d8"},
 "body":{"action":"grasp","eventSeq":1,"state":"ACCEPTED","code":"OK","message":"已受理","result":{}}}
```

```json
{"Device":"scrub-nurse","type":"Response","timestamp":1796536822030,"sequenceId":2,
 "data":{"requestId":"db6b55b1-be5a-498f-bc63-84208d9250d8"},
 "body":{"action":"grasp","eventSeq":2,"state":"SUCCEEDED","code":"OK","message":"抓取流程完成，执行器已确认",
         "result":{"target":"forceps","gripConfirmation":"ACTUATOR_ACK"}}}
```

**Task 18 的递送请求 B** `/device/scrub-nurse/v1/command`

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536822400,"sequenceId":3,
 "data":{"requestId":"c0f1b145-57d2-41b4-82d9-24cdea315a68","ttlMs":5000},
 "body":{"action":"deliver","target":null}}
```

**请求 B 的终态示例** `/device/scrub-nurse/v1/response`

```json
{"Device":"scrub-nurse","type":"Response","timestamp":1796536830320,"sequenceId":3,
 "data":{"requestId":"c0f1b145-57d2-41b4-82d9-24cdea315a68"},
 "body":{"action":"deliver","eventSeq":2,"state":"SUCCEEDED","code":"OK","message":"递送完成","result":{"outcome":"RELEASED"}}}
```

**若请求 B 的终态丢失，查询原请求** `/device/scrub-nurse/v1/query`

```json
{"Device":"scrub-nurse","type":"Query","timestamp":1796536831000,"sequenceId":3,
 "data":{"requestId":"c0f1b145-57d2-41b4-82d9-24cdea315a68","ttlMs":5000},"body":{}}
```

## 5. Dashboard 布局与 MQTT latency

### 5.1 中间下方的 Status bar

调整 [index.html](src/utilities/ui/index.html)、[dashboard.css](src/utilities/ui/dashboard.css) 和 [dashboard.js](src/utilities/ui/dashboard.js)。中间列从上到下为相机预览、Zoom、Camera shortcut tips、Status bar。状态栏只保留以下五组。

| FlexEndoRobo | ScrubNurseRobo | LLM | SCOPE | COMM |
|---|---|---|---|---|
| Flex · Arm · Motion | Arm · Motion | 语音服务 | 视觉推理 | Broker · 网关 |

- **布局。** 桌面横排五组，组名一行，下方用小圆点和短文字并排显示子项。机器人两组优先分配宽度，整组换行，窄屏按两行或多行排列。长错误信息放到详情和 Console，保留文字、焦点提示和读屏标签。将现有 `task-status` 移到右侧 Tasks 卡标题旁，保留本机阶段与错误，另显示远端步骤和结果。
- **FlexEndoRobo。** 依次复用 [systemStatus](src/utilities/ui/status.js) 的 Flex、Arm、Motion 状态，保留 Disabled、Freedrive、Tracking、Stopping 和故障提示。
- **ScrubNurseRobo。** Arm 默认显示 `Unknown`，控制节点回报 `NOT_READY` 时显示「未就绪」及原因。Motion 仅显示任务反馈，如「已受理」「执行中」「结果未知」。终态移到 Tasks 卡，缺少实时运动反馈时显示 `—`。心跳不能推出 Arm 已连接，任务成功也不能推出机械臂静止。
- **LLM 和 SCOPE。** LLM 复用 [speechStatus](src/utilities/ui/status.js) 和现有 LISTEN 状态。SCOPE 读取 [Camera.status()](src/scope/camera.py) 中的 `scope_enabled`、`vision_status`、`error` 和 `detection_error`。禁用时显示 Disabled，预览可用不等同于推理就绪。
- **COMM。** 区分 Broker 启动、连接失败、等待握手、在线、超时、重连。详情显示最近有效心跳距今时间和最近错误。断线立即清除过期在线指示。只改主 Dashboard，避免改变共享组件在 Live View 和回放中的行为。

### 5.2 Performance 卡

- 在 CPU、RAM、GPU 旁增加 **MQTT latency**，显示最近一次有效指令首响的毫秒数和样本时间。后端用同一个单调时钟测量，从发布复位、抓取或递送命令到收到匹配的首次 `ACCEPTED`、`REJECTED` 或协议 `Error`。该值包含网关和受理处理时间。Give 的两步分别采样，首次收到的若只有执行终态则不补算首响。重复回包、恢复查询和执行终态不计入。
- 在 [performance.js](src/utilities/ui/performance.js) 和 [performance.css](src/utilities/ui/performance.css) 复用 60 秒窗口，MQTT 使用独立的毫秒刻度和离散采样点。无样本、超过 60 秒或断线显示 `—`，空闲期间不填零、不重复绘制旧值，不发探测动作。保留 CPU、RAM、GPU 百分比坐标及旧回放分支。
- 本机 Broker 的 PUBACK 只说明本机发布已确认。心跳间隔用于在线判定。两者均不代替指令首响。不用两机时间戳相减估算单向延迟。

## 6. 迁移顺序与验收

1. [ ] **协议对照。** 使用独立的模拟 MQTT 对端和第 4 节样例验证器械白名单、过期、重复 UUID、错误目标、`BUSY`、`NOT_READY`、`PRECONDITION_FAILED` 和乱序终态。
2. [ ] **启动与握手。** 使用隔离的本机 Broker 和模拟网关，覆盖缺少依赖、端口冲突、网关晚到、订阅失败、错误设备、保留消息、90 秒超时和重连。验证重复启动、退出与异常清理，不残留子进程，不影响原有三个启动开关。
3. [ ] **任务联调。** 用 Python 和 Node 测试核对全部显示编号与本机 ID。分别验证两种 Reset、Grab 单步、Give 两步、双击、多窗口、抓取失败、中断、断线、迟到成功和三种递送结果。断言只发允许的远端动作，语音只通过 Task 0 发出 STOP 请求，任何异常均不会重复递送。
4. [ ] **显示与隔离。** 用模拟时钟验证首响、样本过期和重连清空。在桌面和窄屏检查 tips 下五组状态、任务反馈和图表刻度。检查 Live View、现有录制快照和旧回放不变。模拟通过后另行安排获准的双机实测。

## 每次合并前

在已激活的 `crf` 环境中执行无硬件回归。设备验证与离线测试分开记录。

```powershell
python -m unittest discover -s tests
node --test tests/test_distortion.js tests/test_llm.js tests/test_scrub_nurse.js
git diff --ignore-submodules=all --check
```
