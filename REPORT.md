# CRF 近期改动与持针器抓取故障排查

2026-12-15 · 香港时间（UTC+8）· CRF `main@0b36e76`

**14:21 的 Grab Needle Holder 确实失败了。** Ubuntu 网关收到了正确的 `grasp / needle_holder`，视觉识别成功，MoveIt 也算出了完整路径。控制器在下发抓取轨迹前等待逐点有效性校验，直到规划时限耗尽。网关记录的最终结果为 `FAILED / GRASP_FAILED / Grasp timed out in VALIDATING`。现有日志无法确定哪一批校验请求未完成。

**实机重试前有两项问题需要处理。** 同一轮 5 次远端 Stop 全部被拒绝，Windows 的本机停止确认不能证明 Scrub Nurse 已停稳。UR 驱动还报告实机标定与运动学配置不匹配。建议暂停实机重试，先核对标定和远端停止能力。`operation_mode:=test` 仍可能驱动实机。

## 1. 这次 WebUI 请求发生了什么

网关记录的 `requestId` 为 `03d0a56d-3088-4dd3-81a5-48833a819a46`，`sequenceId=2`，最终回执 `eventSeq=2`。下表使用命令、回执及 ROS 日志各自的时间戳。跨机时间差仅供定位。

| 时间 | 事件 | 证据与判断 |
| --- | --- | --- |
| 14:20:35–36 | 启动 CRF 的 ROS 2 工作区 | 启动日志指向 CRF 的 `install/sn_control` 和 `src/sn_control/config/delivery_tracking.yaml`。MQTT 已连接。UR 驱动同时报标定不匹配。 |
| 14:21:14.372 | Reset 成功 | 序号 1 的 `move_to_startup_pose` 返回 `SUCCEEDED / OK`。这是单独的请求。 |
| 14:21:24.793 | Grab 命令发出 | 网关保存的目标为 `needle_holder`。控制器在本次抓取流程中再次确认到达启动姿态。 |
| 14:21:26.749 | 识别完成 | 检测节点使用 `needle_holder_midpoint_middle_depth_rotated_90`，记录像素 `(384, 373)`、深度 `0.5268 m`。控制器已收到结果。 |
| 14:21:26.832–26.835 | 路径计算完成，进入 `VALIDATING` | MoveIt 返回 88 个路径点，覆盖率 100%。后续样条校验另行采样，88 不能当作已通过的校验次数。 |
| 14:21:34.354、37.929 | 两次 Stop 被拒 | 序号 3、4 返回 `REJECTED / BUSY`。原抓取仍在途。 |
| 14:21:38.801–38.822 | 抓取超时 | 校验等待约 11.97 秒后进入 `STOPPING → IDLE`，网关记录 `GRASP_FAILED`。没有进入抓取的 `READY_TO_PREPARE` 或 `EXECUTING`。 |
| 14:21:43.161、52.971、56.485 | 又有三次 Stop 被拒 | 序号 5–7 均为 `REJECTED / UNSUPPORTED_ACTION`。没有远端停止成功回执。 |

### Windows 端为什么会显示两条错误

[WebUI](src/utilities/ui/dashboard.js) 把 Grab（[Index 17](TASKS.md)）和器械值发往 `/api/scrub-nurse/task`，由 [应用后端](src/app.py) 交给 [TaskCoordinator.select_scrub](src/utilities/runtime/tasks.py)。[MQTT 会话](src/utilities/mqtt_broker/session.py) 发出 `grasp`，仅 Give（18）在匹配的抓取成功回执后才会追加 `deliver`。两者第一步报文相同，网关不保存按钮编号。本轮没有递送命令。

按用户描述选择 17，用同一轮 7 条命令和各自最终回执离线回放，当前面板渲染出以下两行。它们来自本地模拟界面，未取得当时的 Windows 截图。

```text
17 · needle_holder · FAILED · GRASP_FAILED · Grasp timed out in VALIDATING
Remote STOP unconfirmed · REJECTED · UNSUPPORTED_ACTION
```

抓取失败结束了原任务。Stop 使用独立请求 ID，拒绝回执会让普通远端按钮继续锁定。控制器因超时自行进入的 `STOPPING` 也不能代替对远端 Stop 的确认。这里的 12 秒来自 ROS 端规划时限，MQTT 的 5 秒 TTL 用于检查指令受理时是否过期。

## 2. CRF 与 `~/sn_ws` 的差异

[CRF 工作区](src/scrub_nurse_robo/README.md) 保留了源快照。持针器故障当次使用的是 CRF 安装目录。对照端为 `~/sn_ws` 的 `dev@33643d9` **加本地未提交改动**。两边分别比对了抓取规划、轨迹、主控制器、检测、网关、协议和请求日志这 7 个 Python 文件，各自的源码与安装副本逐字节一致。

| 检查项 | CRF 的 `ros2_ws` | `~/sn_ws` 当前工作区 |
| --- | --- | --- |
| [轨迹校验](src/scrub_nurse_robo/ros2_ws/src/sn_control/sn_control/grasp_motion.py) | 20 ms 定时器驱动，最多 12 个未完成请求。采样发完且 `pending` 清空才继续。 | 最多 8 个。进入校验即发送，收到回执立即补发。逐点计数，超时输出 `passed / sent / pending / elapsed`，中断时取消未完成的 Future。两版规划时限均为 12 秒。 |
| [抓取和抬升](src/scrub_nurse_robo/ros2_ws/src/sn_control/sn_control/sn_control_node_mag.py) | 接近与下探使用样条，抓取后的抬升按器械分支处理。 | 增加等效朝向选择、腕关节行程检查、分阶段抬升和姿态恢复。[运动参数](src/scrub_nurse_robo/ros2_ws/src/sn_control/config/delivery_tracking.yaml)也有差异。 |
| [检测](src/scrub_nurse_robo/ros2_ws/src/sn_detection/sn_detection/grasp_pose_detect_node.py)与手部追踪 | 支持 `needle_holder`，使用通用关键点阈值。 | 增加按器械设置的阈值、器械清单上报和 RTMPose 选项。本次已通过器械检测，尚未进入递送。 |
| [MQTT 网关](src/scrub_nurse_robo/ros2_ws/src/sn_mqtt/sn_mqtt/mqtt_bridge.py)与 Stop | 网关对在途任务返回 `BUSY`。控制器只接受复位、抓取、递送，空闲时拒绝 `stop`。 | 网关优先处理 Stop，控制器增加 `stop.py`。当前实现确认停稳后还会请求松爪，成功回执包含松爪确认。迁移前须单独评审持械时的行为。 |
| 数据与部署 | [被动观察器](src/utilities/scrub_stream/README.md)通过 WebSocket 提供数据，[安装脚本](src/scrub_nurse_robo/ros2_ws/install_streaming.py)调整已安装的启动文件。 | 另有 MQTT 遥测、复用已持器械和核对递送目标的可选参数。CRF [集成 ACL](src/utilities/mqtt_broker/acl.conf) 未列出新版 `telemetry/*` 主题。 |

**版本差异容易漏掉。** CRF 的 `grasp_motion.py` 与 `~/sn_ws` 的 `9ab1d07` 对应文件相同。`463f9de` 已引入优先 Stop 等改动，但截至 `33643d9` 仍使用 12 个在途请求。8 个请求的窗口、回执补发逻辑和相应测试都在 `~/sn_ws` 的本地修改中。只检出分支提交会漏掉这些变化。

### 为什么优先排查校验回执

[抓取状态机](src/scrub_nurse_robo/ros2_ws/src/sn_control/sn_control/grasp_motion.py)在 `start()` 设置总期限，等待输入、控制器检查、路径规划和校验共用这段时间。[样条采样](src/scrub_nurse_robo/ros2_ws/src/sn_control/sn_control/grasp_trajectory.py)后逐点调用 `/check_state_validity`。若明确收到 `valid=false`，代码会报 `Grasp spline failed MoveIt state validity check`。本轮记录的是等待超时，无法据此认定发生碰撞。

本机 Humble 的 `rclpy` 客户端默认服务配置为 `KEEP_LAST`、深度 10。CRF 允许 12 个请求在途，只要有一个回执一直未处理，状态机就无法正常推进。**并发窗口与回执处理是首要排查方向。** 队列深度与在途数不同，单凭 12 和 10 无法证明丢包。现有日志也无法区分服务变慢、回调调度延迟和回执缺失。

历史记录提供了对照。12 月 14 日 15:36，使用 `~/sn_ws` 配置时也出现过同一器械、同一阶段的超时。12 月 15 日 10:23，`~/sn_ws` 的一次持针器抓取从校验到准备约 22 ms，随后完成抓取和抬升，网关返回成功。该次接近路径为 36 点，且同样有 UR 标定告警。两轮条件不同，无法把成功单独归因于窗口变化，也无法把下午的超时归因于标定告警。

## 3. 仓库近期改动

“刚刚”按今天的 4 次提交及报告编写前的工作区整理。`4e94aa5..0b36e76` 共涉及 143 个文件，新增 13,363 行、删除 1,625 行。这个范围内 `ros2_ws/src/` 没有改动，远端控制器仍沿用 12 月 13 日 `72f7a32` 引入的版本。

| 提交或工作区 | 主要变化 |
| --- | --- |
| 10:59 · `a2aa77e` | [Windows 启动器](src/flex_endo_robo/flex_endo/Start-FlexControl.ps1)增加 `-VoiceOnly`，配套独立 Broker 和控制台。更新语音 SDK、双麦选择、LISTEN 门控和远端任务协调。重整面板、Stop 回执与时延显示，快捷键保留 `I` 中断。 |
| 11:54 · `d038368` | MQTT 负责命令和流地址发现，机器人、感知、系统、RGB、深度使用 5 路独立 WebSocket。集成面板、录制和回放接入远端数据，深度以 16 位 PNG 保存。Live 页面支持切换语义分割叠层。 |
| 13:33 · `a12bec8` | 修复相机标定数据中 NumPy 数值的兼容问题，增加各通道连接错误和重连诊断。这项修复涉及相机消息，UR 机械臂标定告警仍需独立处理。 |
| 14:13 · `0b36e76` | 补充 Ubuntu 启动与无麦克风构建说明。安装脚本增加 `--crf-no-mic`、检测器模型路径处理及缺失 Ultralytics 目录的补齐检查，新增相应测试。 |
| 未提交的 [README.md](README.md) | Ubuntu 启动命令改为分行，参数不变，移除 `2>&1 \| tee ~/CRF/launch_test.log`。根目录旧日志截至约 14:10，未覆盖 14:21 的抓取。 |

## 4. 建议与复核依据

1. **先核对实机条件。** 按[部署说明](src/scrub_nurse_robo/README.md)核对实际机械臂的标定与加载的运动学模型，确认独立停止手段。不要只改校验和，也不要把网关在线或本机中断成功当作远端已停稳。
2. **单独验证校验逻辑。** 保留原始快照，将 `~/sn_ws` 未提交的校验改动及 `src/sn_control/test/test_grasp_motion.py` 固定成可追溯补丁。在隔离仿真中用同一组采样点对比两版，记录总数、发出数、通过数、待回数量和最久等待时间。覆盖迟到、乱序、缺失、无效回执及中断，验证未全部通过时不会发送抓取轨迹。保留碰撞检查和原有时限。
3. **单独评审 Stop 兼容性。** 联合检查网关、控制节点、执行器和 Windows 回执判定。用模拟端分别验证忙时停止、停稳未确认、松爪失败和断线恢复。避免整目录覆盖带入速度、姿态、松爪和遥测策略变化。

**本机证据**（日志与数据库均未写入仓库）

- 只读查询 `~/.ros/sn_mqtt/scrub-nurse.sqlite3` 的 `requests` 表，按上文 `requestId` 定位。表中保留命令与最新回执，不包含全部中间事件。
- `~/.ros/log/` 下的 `2026-12-15-14-20-35-*/launch.log`、`python3_2777305_1797315644561.log`（检测）、`python3_2777715_1797315646311.log` 第 10–21 行（控制）、`move_group_2777000_1797315638958.log` 第 110–112 行（规划）、`ros2_control_node_2776618_1797315636244.log` 第 13 行（标定）。历史对照来自同目录 `python3_1146735_1797233610613.log` 和 `python3_2432232_1797300936817.log`。
- 本机默认服务参数见 `/opt/ros/humble/local/lib/python3.10/dist-packages/rclpy/node.py` 第 1405 行及 `/opt/ros/humble/include/rmw/rmw/qos_profiles.h` 第 64–68 行。

**离线验证**通过了 8 项 Node 测试和 28 项选定的 Python 测试，覆盖面板、远端任务协调、流数据及录制回放。此机没有 `crf` Conda 环境，使用系统 Python 3.10 并禁用不兼容的 pytest 插件自动加载。回放使用模拟心跳、固定时钟和内存发布函数，验证报文映射与界面状态，未复现现场网络时序。未导入或运行 ROS 2 源快照、启动硬件或发送真实命令。本次只编写报告，未修改控制代码或部署。
