# CRF 后续开发计划

后续重点是把 Scrub Nurse 的传感器、机器人状态、感知结果和通信事件送入 FlexEndo 所属 Broker，并统一录制、回放和分析；同时让 Scrub Nurse 真正执行 Task 0 STOP。主程序继续通过 [PowerShell 启动器](README.md#run)启动，支持三个组件禁用开关和独立的 `-VoiceOnly` 模式。

## 0. 当前基线（已完成项，仅作现状记录）

| 范围 | 当前实现 | 尚未覆盖 |
|---|---|---|
| FlexEndo Broker | Windows 后端托管 Mosquitto，Paho MQTT 5 客户端连接本机 Broker；按配置绑定地址，并使用 ACL 与配对凭据。 | 暂无 Scrub Nurse 全量遥测发布/订阅 Topic。 |
| 远端任务 | WebUI 和集成语音通过同一任务协调器将 Reset、Grab、Give 送至 Scrub Nurse；Give 是关联的 `grasp`、`deliver` 两步。实时状态与首响 latency 可显示。 | `ScrubNurse.snapshot()` 和 MQTT latency 未写入 session recording。 |
| Task 0 | Windows 端 Task 0 会独立发送高优先级 `action=stop` 请求，并保留本机停止路径。 | 原 Scrub Nurse 网关/控制器不实现此 MQTT 动作；请求不等于远端停机确认。 |
| 录制与回放 | [Recorder](src/utilities/runtime/status.py) schema v3 使用分段 JSONL、单调/UTC 时间、20 Hz 本机状态、JPEG 旁路、麦克风 PCM、LLM/任务/命令/日志/性能事件；旧录制由 [viewer](src/utilities/recording/viewer.py) 回放。 | 未录制 Scrub Nurse 实时数据；没有 RGB-D depth、Scrub Nurse 臂/夹爪遥测、器械识别与手部定位流。 |
| Scrub Nurse 源码 | [ROS 2 源码树](src/scrub_nurse_robo/README.md) 是保留的原始快照，不是 Windows App 的运行依赖。 | 后续 Scrub Nurse 发布器应在可部署的 Scrub Nurse 工作区实现；不要把快照改造成 Windows 依赖，也不要在此仓库配置/运行其 ROS 测试。 |

## 1. P0 安全与运行回归

- [ ] 将后端 8 种组件开关组合纳入持续回归。模拟硬件和模型，分别覆盖配置禁用、命令行禁用及两者组合；确认禁用项不会被重新启用。
- [ ] 在获准的实机测试中核对 Ctrl+C、Dashboard 结束会话、INTERRUPT 和 Task 0 的本机设备确认及耗时。停止请求和确认不得依赖语音线程退出；UR5、Flex 和远端 Scrub Nurse 的结果必须分别记录。模拟测试不能替代这一步。
- [ ] 分别在 Test 和 Full 模式验证语音与界面跟踪，包括 Freedrive、设备未就绪、切换校正、观察超时和等待期间 Stop。拒绝请求应保持原目标，较新的相机选择不得被回滚。
- [ ] 对录制写入中断、队列饱和、远端断线和相机掉帧做联合测试。控制与预览仍须可用；诊断须区分设备故障、传输缺口和录制失败，已完成分段仍可回放。

## 2. P2 FlexEndo 本机配置、预览与控制边界

涉及 [设备配置](src/utilities/config.py)、[标定工具](src/scope/calibrate/)、[应用组装](src/app.py)、[控制节点](src/flex_endo_robo/control_node.py) 和[任务协调](src/utilities/runtime/tasks.py)。

### 2.1 分离组件配置解析

- [ ] 复用设备识别、完整本机配置优先级和仓库相对路径解析，分别提供相机、机器人、驱动、语音、视觉和录制配置读取接口。
- [ ] 标定录制和默认内参输出只读取需要的配置。显式指定输入/输出文件的离线求解不依赖设备配置。
- [ ] 用无效的模拟气泵端口验证标定工具仍可解析相机设置；相机参数无效时，应在打开设备前报错。主启动器继续在启动硬件前验证完整配置。

### 2.2 精简无机器人预览

- [ ] 定义预览所需的最小控制接口。使用 `-NoFlexEndo` 时跳过 URDF、KDL 初始化和机器人 125 Hz 控制线程。
- [ ] 给数字变焦任务提供独立计时机制。保留停止和数字变焦（当前运行时 ID 0、3、4）、状态快照、语音、相机校正和录制；拒绝需要硬件的任务且不改变现有选择。
- [ ] 交叉验证 `-NoSCOPE` 时只保留采集和预览，`-NoLLM` 时 LISTEN 保持禁用；检查旧录制仍能独立回放。

### 2.3 整理界面状态和控制边界

- [ ] 统一 Dashboard 与 Live View 的相机版本、请求等待和锁定状态。用 Node 测试模拟乱序响应、断线重连和多窗口同时切换。
- [ ] 将 Freedrive 进入条件收拢到机器人模块，保留控制锁、输入租约、CB3 兼容调用及停止确认；HTTP 层负责参数校验与响应。
- [ ] 继续收拢任务执行器中的原生驱动状态判断。使用模拟反馈对照验证任务完成、拒绝、限位及超时语义。

## 3. P3 双机通信与集中录制

> 当前传输方案见 [Scrub Nurse WebSocket](src/utilities/scrub_stream/README.md)。MQTT 负责指令、事件、查询和心跳。五条独立 WebSocket 负责实时遥测和图像，Windows 按到达时间录制并保留源时间与配对 ID。下文第 3.3 节中通过 MQTT 发送遥测和分块媒体的原方案已由 WebSocket 取代，离线补传和跨机时钟同步仍为后续工作。

FlexEndo 是 session、Broker 和录制的所有者；Scrub Nurse 发布本机的实时数据和事件。所有数据通过本机 Broker 路由到 FlexEndo subscriber，再进入统一 session。Scrub Nurse 不另建一个互不关联的录制 session。

### 3.1 系统边界与部署

| 目录 | 所属系统 | 责任 |
|---|---|---|
| [utilities/mqtt_broker](src/utilities/mqtt_broker/README.md) | Windows · FlexEndo | Mosquitto、ACL、Paho 收发、校验、连接状态及遥测接收。 |
| [utilities/runtime/status.py](src/utilities/runtime/status.py) 和 [utilities/recording](src/utilities/recording/) | Windows · FlexEndo | 建立 session 时间线、写 JSONL/媒体附件、记录丢失情况并供回放分析。 |
| 可部署的 Scrub Nurse ROS 2 工作区 | Ubuntu · Scrub Nurse | 读取 ROS/设备数据，发布有源时间戳的 MQTT 状态、事件、感知和媒体。 |
| [scrub_nurse_robo/ros2_ws/src](src/scrub_nurse_robo/ros2_ws/src/) | 本仓库的来源快照 | 用作消息/Topic 盘点和协议参考；保持原样，不作为部署分支或运行依赖。 |

继续使用 `config/flex-endo.local.json` / 示例配置和本机 Broker 配对流程。禁止把密码、密钥、认证 Token 或配对文件放进事件、manifest、日志或录制配置。

### 3.2 现有 MQTT v1 控制约定

当前前缀为 `/device/scrub-nurse/v1/`。FlexEndo 发布 `command`、`query` 并订阅 `heartbeat`、`response`；心跳只证明网关在线，不证明机械臂就绪、运动完成或停稳。命令使用 QoS 1、`retain=false`、唯一 `requestId` 和 5 秒受理 TTL；恢复时查询原请求，不重发旧动作。

| Topic | 当前方向 | 当前用途 |
|---|---|---|
| `heartbeat` | Scrub Nurse → FlexEndo | 在线心跳，QoS 0。 |
| `response` | Scrub Nurse → FlexEndo | `Response` / `Error`，按 request ID、sequence ID、action 和 event sequence 关联，QoS 1。 |
| `command` | FlexEndo → Scrub Nurse | Reset、Grasp、Deliver，以及原版控制器不支持的 STOP 请求，QoS 1。 |
| `query` | FlexEndo → Scrub Nurse | 恢复已发送请求的最新状态，不执行动作，QoS 1。 |

### 3.3 集中录制、回放与时延

#### 数据范围

新增的记录必须同时保留原始数据与处理结果，并能通过 session 时间、source frame、request ID 或 ROS goal ID 关联起来。

| 流 | 原始数据与来源 | 处理后/高层数据 |
|---|---|---|
| 机械臂与末端 | 六轴关节反馈、关节名、位置/速度/力矩、控制器实际与参考状态、TCP/TF、speed scaling；夹爪独立的位置/状态/力/驱动回执。记录单位、frame 和来源 Topic。 | 目标关节/位姿、MoveIt/trajectory goal、运动阶段、任务完成/失败/停止结果、夹爪动作及结果。ROS `Joints` 有 `joint1..joint7`，部署端必须以关节名映射，不能假设第七轴就是夹爪。 |
| RGB-D | 原始彩色和 depth `sensor_msgs/Image` 字节、编码、尺寸、step、端序、采集时间、相机 ID；彩色/深度 `CameraInfo`、RealSense depth-to-color `Extrinsics`、深度比例、相机 metadata 和校准修订。保留 aligned/raw 模式。 | RGB/depth 配对关系、有效性、同步偏差、缺帧和数据新鲜度。 |
| 器械识别 | 被分析的 RGB-D frame 和模型/config 版本。 | 候选类别、置信度、OBB/多边形、handle/middle/bottom 像素关键点及各自置信度、深度样本、选择的 grasp target、相机坐标系 grasp pose。覆盖 `clip`、`curved_grasper`、`forceps`、`gauze`、`laparoscopic_scissors`、`mayo_scissors`、`needle_holder`、`straight_grasper`。 |
| 人手/递送 | 被分析 RGB-D frame、采集时刻、相机标定和 TF。 | 左/右手识别、可见/无效原因、可用时的 landmarks、`PoseStamped` 手掌/腕部位置和方向、camera→world 变换、handoff ROI 结果、`/delivery/state`、跟踪暂停/恢复、等待接手和释放判据。 |
| 语音与 LLM | 可用时的原始音频、ASR transcript 和 `VoiceOriginWords` 中的 stamp/voice angle/text。 | LLM 原始 JSON、解析出的 action/target、校验拒绝原因、发布的 MQTT 命令及关联 ID。与 FlexEndo 本地 LLM 分开标识。 |
| 任务和通信 | MQTT 原始 UTF-8 JSON、Topic、QoS、retain、CorrelationData、ResponseTopic、expiry、连接/订阅变化、Heartbeat、PUBACK、解析/校验错误、ROS action/service 反馈和日志。 | Task 1/17/18/0 状态、任务步骤、结果、网络首响 latency、执行耗时、查询/超时/重连、数据序号缺口与队列丢弃。PUBACK 必须和远端机器人确认分开。 |

#### JSON 事件包

小型状态、任务、感知和诊断消息使用独立的 `Data` schema；扩展现有 16 KiB 命令解析器时，不得放宽 `Command` 校验。建议形式：

```json
{
  "Device": "scrub-nurse",
  "type": "Data",
  "timestamp": 1796536807000,
  "sequenceId": 123,
  "data": {
    "schemaVersion": 1,
    "sessionId": "flex-endo-session-uuid",
    "messageId": "source-message-uuid",
    "stream": "robot.state",
    "source": {
      "kind": "ros2",
      "topic": "/joint_states",
      "stamp": {"sec": 1796536807, "nanosec": 120000000},
      "clockId": "ros_system",
      "sourceSequence": 456
    },
    "frameId": "base_link"
  },
  "body": {
    "jointNames": ["shoulder_pan_joint", "shoulder_lift_joint", "elbow_joint", "wrist_1_joint", "wrist_2_joint", "wrist_3_joint"],
    "positionRad": [0.1, -0.2, 0.3, 0.0, 0.1, -0.1],
    "velocityRadS": [0.0, 0.01, 0.0, 0.0, 0.0, -0.01],
    "effortNm": [0.0, 0.2, 0.1, 0.0, 0.0, 0.1]
  }
}
```

- `timestamp` 是发布端 Unix 毫秒；`source.stamp` 是原始传感器/ROS 时间。FlexEndo 在接收边界增加自己的 `received_monotonic_s` 和 UTC 时间，不能覆写 source 时间。每个数据都要有明确 `clockId`、单位、frame 和来源；缺失数据使用 `null`/显式状态，不用 0 伪造。
- `sequenceId` 是设备级 uint32 发布序号；`sourceSequence` 可选。以 `Device + sessionId + stream + sequenceId/messageId` 去重并发现缺口。原始 MQTT packet 与规范化后的解析对象均保留，凭据和 secrets 必须过滤。
- JSON Topic 固定为 `/device/scrub-nurse/v1/telemetry/state`、`.../telemetry/perception`、`.../event`；FlexEndo 订阅这些 Topic 和 `.../recording/status`。所有数据 Topic 禁止 retained message。新 data parser 和 ACL 必须按 Topic 限制允许的 `stream` 类型。
- 固定的逻辑 stream 名至少包括：`robot.state`、`robot.gripper`、`motion.command`、`motion.state`、`perception.instrument`、`perception.hand`、`delivery.state`、`voice.transcript`、`communication`、`diagnostic`、`ros.log`。
- 控制/事件 JSON 上限单独定义并校验；MQTT parser 必须验证设备、Topic、schema version、长度、数值范围、request/session ID 和重复键。超大图像不得 Base64 塞进 JSON。

#### RGB-D 媒体包与会话控制

- FlexEndo `Recorder.start()` 创建 `sessionId` 后，在 `/device/scrub-nurse/v1/recording/control` 发 `SessionStart`，包含 session ID、选定 streams 和 profile。Scrub Nurse 在 `/device/scrub-nurse/v1/recording/status` 回 `READY` / `ERROR` 并带可用 streams；`Recorder.stop()` 请求 `SessionStop`，远端 flush 后回传每个 stream 的最后序号、frame 数、丢弃数和未发送数。若传输中断，明确标记 session incomplete。
- 媒体走独立二进制 Topic：`/device/scrub-nurse/v1/media/<camera_id>/<stream>`，`retain=false`。每条 payload 为 **4 字节网络序 header 长度 + UTF-8 JSON header + 二进制 chunk**。Header 含 `schemaVersion`、`sessionId`、`messageId`、`cameraFrameId`、`pairId`、`sourceStamp`、`clockId`、`coordinateFrame`、`encoding`、`width/height/step/isBigendian`、`codec`、`uncompressedBytes`、`chunkIndex/chunkCount`、`chunkBytes` 和 frame hash/校验和。单 chunk 暂定不超过 256 KiB。
- 颜色与深度保持同一 `pairId` 和各自 source timestamp；支持相机实际输出的 encoding（例如 `rgb8`/`bgr8`、`16UC1`/`32FC1`），只允许无损压缩，以便回放/分析还能访问原始测量。媒体接收器按 session/frame/chunk 有界重组、校验和去重，写完成 frame 及 JSONL 索引；不完整帧写 `transport_gap`，不能静默拼接或当作完整帧。
- 状态、命令、结果和诊断使用 QoS 1；媒体采用 QoS 1 分块、无 retain。运行前测量目标相机分辨率/FPS 下的吞吐、磁盘和命令首响；Scrub Nurse 使用独立采集/发送队列，不得阻塞机器人控制回调。断线期间为会话数据使用有界本地 spool 并按原 source time/ID 补传；队列耗尽必须生成明确缺口和计数，不能静默丢弃。控制命令不得进入遥测重传队列。
- 记录 MQTT 接收/发送时间、可测的一程往返时间和任务执行时间；只有时钟同步并记录同步误差时才分析单向 latency。PUBACK、网关响应、控制器终态和“实际停稳”是不同的确认级别。

#### FlexEndo 接收、存储和回放工作

- [ ] 更新 [MQTT client](src/utilities/mqtt_broker/client.py)、session 和 [ACL](src/utilities/mqtt_broker/acl.conf)：订阅状态、事件、感知、媒体及 recording status；仅允许 `scrub-nurse` 发布相应 Topics，FlexEndo 身份只向控制/录制 Topic 发布。网络回调只校验/入有界队列，不拿 motion lock、不等待磁盘。
- [ ] 让 `Status.snapshot()` 包含不含凭据的 Scrub Nurse 实时缓存；加入连接代次、Heartbeat age、Arm/Gripper/任务状态、最近错误和数据新鲜度。每条遥测事件仍按原 source rate/timestamp 录制，不以 20 Hz 状态轮询替代高频源数据。
- [ ] 升级 [Recorder](src/utilities/runtime/status.py) 为 schema v4（或兼容扩展），保留旧 schema v3 可读。新增 `mqtt_tx`、`mqtt_rx`、`remote_state`、`remote_motion`、`remote_perception`、`remote_log`、`transport_gap` 等事件及媒体索引；session manifest 记录设备/软件/模型/校准版本、stream 清单、采样率、时钟和丢弃计数。
- [ ] 评估 Mosquitto persistence、MQTT 消息大小/队列上限、subscriber 重连、分片吞吐和磁盘 flush 语义。API/PUBACK 只报告相应边界，不向用户声称数据已永久落盘，除非 recorder 确认写入。
- [ ] 扩展 [recording viewer/server](src/utilities/recording/viewer.py) 与 [录制 UI](src/utilities/ui/recording.js)：同一播放时间轴呈现两台机械臂/夹爪、RGB 与 depth、器械/手部输出、任务/Stop/通信事件和 latency；支持 source frame 对齐、原始/派生层切换、CSV/JSON 导出以及不同来源/时钟/掉帧提示。

### 3.4 Scrub Nurse 数据发布工作

- [ ] 在**可部署的 Scrub Nurse 工作区**实现 collector/publisher；将 ROS 数据转为上述统一 envelope 并经本机 Broker 发布。当前快照中的关键源包括 `/joint_states`、`/scaled_joint_trajectory_controller/controller_state`、UR speed scaling/TF、夹爪服务/状态、RealSense color/depth/CameraInfo/Extrinsics、`/detect_grasp_target`、`/target_grasp_pose`、`/hand_pose/{left,right}`、`/hand_pose/right_visible`、`/delivery/hand_pose`、`/delivery/state` 与 `arm_task/event`。按部署端实际 Topic/消息版本核实映射。
- [ ] 记录六轴实际/参考关节位置速度及 effort、末端 pose 和独立夹爪状态；明确关节顺序、弧度/米单位、坐标系、feedback freshness。计划全率捕获可用的控制/关节来源（目标至少 50 Hz，保留原生 source stamp）；不能以目标轨迹代替实测反馈。
- [ ] 记录相机源帧和完整标定，以及相机帧到 instrument/hand detection/action result 的关联。器械候选的 OBB/keypoints/confidence、3D grasp pose，手部 PoseStamped/visibility、推理耗时、同步偏差、拒帧原因、tracking/delivery phase 都要可追溯。
- [ ] 记录 ROS command/action/service 入参、目标 ID、反馈、取消/终态、夹爪回执及节点日志；将 ROS 操作关联到 MQTT `requestId`，不依赖日志文本推断任务结果。
- [ ] 发布器应有每 stream sequence、连接与 spool 状态、掉帧/过期 frame 计数、最后 source stamp、丢包和恢复报告；可观测到的状态要覆盖“未就绪、无反馈、stale、无检测”，不能只发布成功样本。
- [ ] 使用 `SessionStart/SessionStop` 响应 FlexEndo session；收到停止录制请求后 flush 并返回 stream 收尾清单。Broker 断线不能影响本机运动安全，恢复传输不能重新派发任何过期运动命令。
- [ ] 原始音频/语音文本含敏感信息；采集范围、提示/同意、访问控制、保留期限和导出规则必须纳入部署验收。不得把数据内容写进普通诊断日志。

## 4. WebUI 任务与 MQTT v1

### 4.1 按钮、编号和执行端（现状）

[Dashboard](src/utilities/ui/dashboard.js) 从 `/api/config` 获取按钮。本机 `/api/task` 使用运行时 ID 0–16，ID 1 是前进、ID 12 是复位。显示编号、执行设备和本机运行时 ID 必须区分。

| WebUI 按钮 | 当前执行路径 | MQTT `body.action` | `body.target` |
|---|---|---|---|
| 0 Stop · INTERRUPT | 本机停止并独立请求远端停止 | `stop`（远端尚未实现） | `null` |
| 1 Reset · FlexEndo（默认） | 本机 ID 12 | 不发送 | — |
| 1 Reset · ScrubNurse | 仅远端复位 | `move_to_startup_pose` | `null` |
| 17 Grab | 选择器械后单独抓取 | `grasp` | 器械标识 |
| 18 Give | 后端核对持械或抓取，再递送 | 第一步 `grasp`（`reuseHeld=true`），第二步 `deliver`（`expectedTarget`） | 第一步器械标识，第二步 `null` |

远端 Reset/Grab/Give 由 WebUI 通过 `POST /api/scrub-nurse/task` 请求，或由已开启 LISTEN 的集成语音服务请求。两者共用 `TaskCoordinator.select_scrub`，仅由 MQTT 工作线程发包。快捷键和回放不能派发这些动作。白名单、握手、revision、多窗口和在途请求由后端重复校验。支持的器械为 `clip`、`curved_grasper`、`forceps`、`gauze`、`laparoscopic_scissors`、`mayo_scissors`、`needle_holder`、`straight_grasper`。

### 4.2 Task 18 的两步流程（现状约束）

`sn_control_node_mag.py` 的 MQTT 入口分别接受 `move_to_startup_pose`、`grasp` 和 `deliver`，不把 Give 转为单个 `give` 或 `grasp_and_deliver` 命令。

1. Give 通过 `grasp.params.reuseHeld=true` 请求控制器核对持械或抓取。仅当回包为 `SUCCEEDED / OK`、`result.target` 与请求一致且 `gripConfirmation` 为 `ACTUATOR_ACK`、`TOOL_CONFIRMED` 或本次明确请求复用的 `HELD_RECORD` 时，才可进入第二步。持械记录和执行器回执均不能证明传感器已确认持械。PUBACK 或 `ACCEPTED` 不能触发递送。
2. `deliver` 使用新 UUID、新序号和新时间戳。分别保留抓取和递送结果；`RELEASED`、`ARRIVED_HOLDING`、`ARRIVED_NO_RELEASE` 语义不得混淆。
3. 任一步失败、取消、超时、断线或结果未知时禁止自动衔接。恢复查询及迟到回包不得恢复递送；抓取成功后递送失败要提示可能仍持械，不自动重新抓取。

### 4.3 现有控制报文约定

当前 v1 Topic、字段、状态、查询和错误语义如下。实时数据由独立 WebSocket 传输，不改变现有运动 Command/Query schema。

- 所有设备 Topic 共用 `/device/scrub-nurse/v1/` 前缀，MQTT 5.0、`retain=false`。`timestamp` 为 Unix 毫秒，`sequenceId` 为 uint32，新增运动命令含唯一 `data.requestId` 和 `ttlMs=5000`。
- 命令 `body` 为 `action`、`target` 和可省略的空 `params`；MQTT 5 `ResponseTopic`、`CorrelationData` 必须匹配本次请求。仅按设备、request ID、sequence ID、action 及递增 `body.eventSeq` 接受回包。
- `ACCEPTED`、`RUNNING` 是过程状态；`SUCCEEDED`、`FAILED`、`REJECTED`、`CANCELED` 是终态；`UNKNOWN` 表示待核实。`Error` 单独保留 code/message。PUBACK、Heartbeat 和网关任务 Response 均不是等价的物理状态。
- 未决请求重连后查询原 UUID/sequence，不重复执行旧命令。`PENDING`、`NOT_FOUND` 或无结果均不代表成功。

### 4.4 报文示例

**心跳** `/device/scrub-nurse/v1/heartbeat`

```json
{"Device":"scrub-nurse","type":"Heartbeat","timestamp":1796536799000,"sequenceId":0,"data":{},"body":{}}
```

**Task 0 当前从 FlexEndo 发出的 STOP 请求** `/device/scrub-nurse/v1/command`。目前远端不能据此保证停止。

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536799500,"sequenceId":0,
 "data":{"requestId":"f581fe5c-5603-4615-b4ae-9ae8952c880f","ttlMs":5000},
 "body":{"action":"stop","target":null}}
```

**Task 1 Reset** `/device/scrub-nurse/v1/command`

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536800000,"sequenceId":1,
 "data":{"requestId":"f49b63b3-fd49-4741-a4f5-89724e5256a7","ttlMs":5000},
 "body":{"action":"move_to_startup_pose","target":null}}
```

**Task 17 Grab / Task 18 第一步** `/device/scrub-nurse/v1/command`

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536807000,"sequenceId":2,
 "data":{"requestId":"db6b55b1-be5a-498f-bc63-84208d9250d8","ttlMs":5000},
 "body":{"action":"grasp","target":"forceps"}}
```

**Task 18 第二步** `/device/scrub-nurse/v1/command`

```json
{"Device":"scrub-nurse","type":"Command","timestamp":1796536822400,"sequenceId":3,
 "data":{"requestId":"c0f1b145-57d2-41b4-82d9-24cdea315a68","ttlMs":5000},
 "body":{"action":"deliver","target":null}}
```

### 4.5 TODO · Scrub Nurse Task 0 STOP 实现

> **部署差异待评审。** [更新层](src/scrub_nurse_robo/README.md#updated-workspace)已加入优先 STOP。它在确认停稳后请求松爪，器械可能掉落，与下方原计划的保持夹爪要求冲突。以下保留原验收目标。未经评审和独立硬件验收，不能视作满足该目标。新版报文详见[协议](src/scrub_nurse_robo/ros2_ws/communication_protocol.md#stop)。

原版系统中，Windows 端已独立排队并发送 STOP；Scrub Nurse 端还不能接收并安全执行它。现有网关只有一个普通 `inflight` 操作时可能回 `BUSY`，控制节点的 MQTT action allowlist 不包含 `stop`。本项必须由可部署的 Scrub Nurse 团队实现，并同步更新协议/ACL 和集成测试。

- [ ] **网关优先接收。** 让 `action=stop,target=null` 走独立高优先级路径，可在 Reset/Grasp/Deliver 在途时接受，不因普通 `inflight` 返回 `BUSY`。STOP 使用独立 request ID/sequence/event sequence；重复 request ID 幂等，不重复触发有害动作，并能按原请求 Query。
- [ ] **连接控制器取消。** 在 Scrub Nurse coordinator 中屏蔽未发送的后续任务（尤其 Give 的递送步骤）；取消所有活动的 MoveIt/trajectory 目标，调用现有 grasp/delivery stop 入口和底层机器人 stop/hold 接口。保留任务与 goal ID，管理迟到的 Goal acceptance/result，避免旧 callback 恢复运动。
- [ ] **夹爪状态不作猜测。** STOP 默认只停止运动并保持当前夹爪状态；不得因 Stop 自动张开或释放器械。若特定夹爪动作本身正在执行，明确处理策略并在协议结果中报告实际状态。
- [ ] **返回真实确认。** 依次发布匹配的 `ACCEPTED` / `RUNNING` / 终态。只有控制器停止成功且新鲜实测反馈满足定义好的停稳阈值和持续时间，才能 `SUCCEEDED`, `code=OK`。按[通信协议](src/scrub_nurse_robo/ros2_ws/communication_protocol.md)，result 必须含 `stopped: true` 和 `motion_state: STOPPED`。建议另附被取消 request/goal IDs、反馈时间/新鲜度、实测最大关节速度和持续停稳时间。无反馈、超时或状态冲突回 `UNKNOWN`/`FAILED`，绝不伪报成功。
- [ ] **优先级和边界。** STOP 不得等待语音、LLM、规划线程或普通命令队列；中断后旧任务响应仍按原 request ID 保存。软件 STOP 不是安全认证急停；保留实体 E-stop/安全控制器作为独立保护。远端失联时 WebUI 继续显示未确认，不能推断已停稳。
- [ ] **测试与验收。** 在可部署 Scrub Nurse 分支的假控制器/模拟网关测试：空闲 Stop、每种在途动作 Stop、并发/重复 Stop、迟到响应、断线/重连/Query、控制器取消拒绝、反馈 stale、反馈未停稳和夹爪保持。用双机测试验证 BUSY 不阻断 STOP、原任务和 STOP 各自状态可查询；获准的实机验收须独立检查实际停稳和安全策略。

## 5. Dashboard 布局与 MQTT latency（已实现的显示基线）

主 Dashboard 当前包含 FlexEndoRobo、ScrubNurseRobo、LLM、SCOPE、COMM 五组状态和 Performance 卡的 MQTT 首响 latency。MQTT latency 是本机单调时钟测量的发布到匹配首个 `ACCEPTED`、`REJECTED` 或协议 `Error` 的时间；样本过期后显示 `—`。该指标目前只用于实时显示，不等同远端执行时间，也尚未写入录制。

后续录制 UI 在第 3.3 节扩展；不要将 Broker PUBACK、心跳在线或 Task terminal 混作机械臂停稳反馈。

## 6. 实施顺序与验收

1. [ ] **冻结数据契约。** FlexEndo 与 Scrub Nurse 确认 envelope、Topic、消息大小、QoS、会话开始/结束、source clock、stream rates、ACL、媒体分块及断线 spool。提交 JSON/媒体样例和 schema 校验测试；运动 v1 报文保持兼容。
2. [ ] **先完成 STOP 端到端安全路径。** Scrub Nurse 实现 Task 0 优先处理和真实停稳确认；FlexEndo 用独立模拟网关验证请求关联、Task UI 状态、超时及原任务取消。未通过实机授权验收前不宣称远端 Stop 已受支持。
3. [ ] **完成低流量遥测闭环。** 模拟发布 robot/gripper state、motion/task、communication/log 和 perception JSON，验证 Broker ACL、重连、去重、source/receive clock、Recorder v4、schema v3 兼容和 viewer 查询。
4. [ ] **接入 RGB-D 媒体。** 用目标分辨率/FPS 做无硬件吞吐与资源基准；测试 chunk reorder/duplicate/missing、checksum、断线 spool、完整率、磁盘饱和和控制首响。媒体队列不得阻塞命令与控制。
5. [ ] **接入可部署 Scrub Nurse。** 在批准的运行配置验证 ROS→MQTT map、数据新鲜度、标定/坐标系、instrument/hand frame 关联、每 stream 序号与收尾统计；原始快照不导入、不配置依赖、不运行其测试。
6. [ ] **双机验收。** 同一 session 同步回放本地/远端机器人状态、RGB-D、感知、语音/命令、通信日志、STOP 和结果；报告数据缺口率、时钟误差、吞吐、latency 分布及所有未确认状态。硬件验证需单独获准，离线测试不得启动设备。

## 每次合并前

在已激活的 `crf` 环境中执行相关无硬件回归。设备验证与离线测试分开记录。

```powershell
python -m unittest discover -s tests
node --test tests/test_distortion.js tests/test_llm.js tests/test_scrub_nurse.js
git diff --ignore-submodules=all --check
```
