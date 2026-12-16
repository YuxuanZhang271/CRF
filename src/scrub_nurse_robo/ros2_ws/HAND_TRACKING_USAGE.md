# 手部 Tracking 使用简表

配置文件：[delivery_tracking.yaml](src/sn_control/config/delivery_tracking.yaml)。下表数值为当前工程配置；启动时可通过 `delivery_config` 指定其他 YAML。

完整系统的器具抓取使用同一个关节轨迹控制器。识别得到固定抓取点后，MoveIt 生成经过预抓取平面并垂直下探的路径，控制节点再将整条路径重定时为位置、速度、加速度连续的五次轨迹。经过预抓取点时不等待，TCP 到达并停稳后才夹持。普通和电磁铁器具沿用原抓取高度；舵机器具保留较高的抓取点，预抓取平面也随之抬高。电磁铁在轨迹发送前确认启用。

可在同一配置中调整 `grasp_joint_velocity_rad_s`、`grasp_joint_acceleration_rad_s2` 和 `grasp_blend_m`。路径不完整或采样碰撞检查失败时，抓取会终止并记录原因。运动中可调用 `ros2 service call /grasp/stop std_srvs/srv/Trigger '{}'` 请求取消。

## 1. 功能流程

```text
收到递送指令 → 等待控制器、关节和参考反馈就绪
  ├─ 已看到有效右手 → 原 PBVS tracking
  └─ 未看到手 → MOVING_TO_START：连续五次关节轨迹移动到预设 start_pose
       ├─ 途中看到手且 TF 可用 → 新 tracking 目标直接接替当前轨迹
       └─ 到位仍无手 → WAITING_HAND：静止等待，超时则结束

camera1 检测手掌 → /hand_pose/right → 按图像时间查询 TF
→ /delivery/hand_pose（world）→ 原 PBVS 小步接近 → IK → 连续关节轨迹
→ 到位、手部稳定、机械臂停稳 → 释放并结束
```

目标 TCP 位置 = 手掌在 world 下的位置 + `delivery_offset`。默认每次目标沿用实测 TCP 朝向；可选择保持夹爪垂直向下。两次视觉测量之间使用最近有效位置，不预测手部运动。

### 没有 camera2 时的递送起始移动

工程配置默认开启 `delivery_use_start_pose`。收到 `/trigger_placing_command` 或业务递送请求后，只有 camera1 尚未提供有效手部位置时才移动到预设关节位置；已有手部位置就直接执行原 tracking。初始移动期间不因“没有手”暂停，仍持续检查控制器反馈、动作接受、执行期限和停止请求。一轮递送只发送一次预设目标；本来就在该位置时直接静止等手，不重复做零距离运动。

参数位于 `src/sn_control/config/delivery_tracking.yaml`：

```yaml
delivery_use_start_pose: true # false 恢复原来的静止等手方式
delivery_start_pose_deg: [-180.0, -95.0, 96.0, -95.0, -90.0, 0.0] # 六轴绝对关节角，单位度
delivery_start_pose_tolerance_rad: 0.02 # 预设关节位置到位容差
delivery_start_hand_wait_sec: 5.0 # 控制就绪期限，以及到达 start_pose 后的静止等手期限
```

六轴依次为 `shoulder_pan_joint`、`shoulder_lift_joint`、`elbow_joint`、`wrist_1_joint`、`wrist_2_joint`、`wrist_3_joint`。默认角度取自当前源码 `move_to_startup_pose()`，但递送准备的角度以后以 YAML 为准；该旧函数仍供独立的手动归位和抓取准备使用。请修改源码配置，不要直接修改 `install` 中的副本。

初始移动的执行时间不占用五秒等手预算：即使低速移动用了十秒，也只在到位停稳后才开始静止等手计时。需要更长时间展示手掌时，增大 `delivery_start_hand_wait_sec`。尚在初始轨迹中看到有效手且 TF 可用时立即切换；切换后按原 tracking 的丢帧容错、暂停和恢复规则执行，不再重新回到 start_pose。没有手时不会张开夹爪。

起始移动与 tracking 共用 `send_joint_target()`：预测当前控制器参考 `q/v/a`，使用同一个 `plan_quintic()` 和同一个 `FollowJointTrajectory` 接口。交接后的五次多项式满足起点 `q(0)=q_ref`、`q'(0)=v_ref`、`q''(0)=a_ref`，终点为新目标和零速度、零加速度；新目标直接接替旧目标，不先取消，因此按同一控制器的参考状态连续插值。速度、加速度预算及最短段时长仍由原有 `delivery_joint_velocity_rad_s`、`delivery_joint_acceleration_rad_s2`、`delivery_trajectory_min_duration_sec` 决定，PBVS 误差、比例步进、IK 和到位规则没有更换。实际交接仍取决于反馈有效、IK 可解和控制器及时接受目标。

开启新准备阶段后，语音和“抓取后递送”入口不再先执行旧的阻塞收臂/转腕动作，而是交给统一递送状态机；固定 start_pose 模式下，语音方位角仅保留在命令记录中，不额外覆盖 YAML 的起始关节角。关闭新阶段时，语音入口保留旧的方位收臂准备，直接 tracking 服务则恢复原来的静止等手。

预设移动是关节空间五次轨迹，不提供整段路径的碰撞规划；需要使用已确认可通行的预设位置。`delivery_keep_vertical_down` 在进入 tracking 时按原算法生效，预设移动途中不额外施加垂直姿态约束。tracking 工作区和朝向目标也在实际交接位置初始化，避免把开始递送时的 TCP 当作交接后的起点。

### 部分手部可见时

默认启用部分关键点定位，腕部不再必须有有效深度。完整掌部仍使用原实测结果；部分掌部缺失时，使用当前帧可见点的 RealSense 深度，与 MediaPipe 的相对三维手形配准，推算同一个掌心及可选掌面坐标系。`hand_world_landmarks` 是模型输出的相对手形，**不是机械臂的 world 坐标**，必须先经过实测配准，再按图像采集时刻进行 TF 变换。[MediaPipe 输出说明](https://developers.google.com/edge/mediapipe/solutions/vision/hand_landmarker?tab=Python)

```text
当前帧仍检测到手
  ├─ 腕部、食指根、中指根、小指根深度完整 → 原来的四点掌心
  └─ 部分掌部缺失 → 收集指根、拇指根和近端指关节的有效深度
       ├─ 至少 3 个非共线、尺度和残差合格的一致点 → 配准并补全同一个掌心
       └─ 配准失败 → 在最近 0.5 秒的可信参考上验证本帧至少 3 个掌部点的一致位移
            ├─ 位移一致且小于 10 cm → 仅更新掌心位置，不输出掌面朝向
            └─ 没有新深度、参考过期或位移不一致 → 本帧无效，沿用漏帧容错及暂停逻辑
```

估计模型为 `相机三维点 = s × R × 模型三维点 + t`，其中 `s`、`R`、`t` 由当前帧实测对应点计算。先单独验证腕部及四个指根构成的掌部点集，失败后才加入拇指和近端指关节，避免大量弯曲手指点否决可靠的掌部。每个候选点集至少三个且超过半数采样点一致，再用内点重新拟合；重新拟合后的边界异常点可被剔除，但不扩大误差阈值。尺度仍仅允许 0.5–2 倍，拒绝近共线几何、测距范围外以及距离可见点中心超过 25 cm 的外推掌心。这些条件用于过滤失配，不代表估计精度保证。

模型配准短时失败时，位置回退采用 `新掌心 = 可信参考掌心 + 同编号掌部点实测位移的均值`，先通过位移中值剔除不一致点。必须有至少三个新的掌部深度点、位移残差合格，且参考未过期。它只近似短时平移；明显旋转或深度突变应被拒绝。回退不刷新参考的原始采集时间，不输出伪造朝向，也不在没有新深度时重复发布旧位置。左右手参考独立，相机内参变化时清空。

掌心原点始终按 `(腕部 + 食指根 + 中指根 + 小指根) / 4` 定义，缺失点由合格配准估计，避免随可见点集合改变而直接切换原点。掌面坐标系仍按腕到中指方向定义 X 轴，掌面法线定义 Z 轴；法线无法可靠计算时只发布有效位置，当前运动控制仍可继续使用位置。夹爪是否朝下仍由 `delivery_keep_vertical_down` 决定，不跟随补全的手掌朝向。

检测节点启动参数（不属于 `delivery_tracking.yaml`）：

| 参数 | 默认值 | 含义 |
|---|---|---|
| `partial_hand_enabled` | `true` | 启用部分关键点配准；关闭时恢复原掌部深度规则 |
| `partial_hand_max_fit_error_m` | `0.015` | 参与配准的实测三维点允许残差，单位米；不是掌心绝对定位精度 |
| `partial_hand_reference_timeout_sec` | `0.5` | 模型短时失败时可信掌心参考的最长年龄；回退不会延长此期限 |

参数在 `/hand_pose_detect_node` 启动时读取，修改后重启检测节点。`full_system` 使用默认启用值，无须修改递送速度、偏移或轨迹参数。诊断日志中的 `partial_palm` 表示模型配准成功次数，`partial_palm_translation` 表示短时位置回退成功次数，`partial_palm_model_rejected` 表示模型路径失败次数，`partial_palm_rejected` 表示两条路径都失败。若输入没有米制手形模型，则兼容旧定位规则，不进行补全。

这个功能仍要求 MediaPipe 在当前图像中识别到手并输出关键点。手被裁切过多导致模型完全无输出时，不能仅靠深度恢复手；模型也没有为这里提供独立、可靠的逐点遮挡判断，因此画面内部被物体遮挡的预测点仍可能错误。补全部分属于估计结果，不能等同于缺失关键点的直接实测。

## 2. 重要运动参数

| 参数 | 当前值 | 作用及调整方向 |
|---|---|---|
| `delivery_frame` / `delivery_tcp_frame` | `world` / `tcp` | 手掌与 TCP 的共同参考系、实际使用的末端帧 |
| `delivery_offset` | `[0.1, 0.0, 0.15]` m | 目标相对手掌沿 **world 的 XYZ** 偏移：X +10 cm、Z +15 cm |
| `delivery_use_start_pose` | `true` | 无手时先移动到预设位置，途中见手直接接入原 tracking |
| `delivery_start_pose_deg` | `[-180, -95, 96, -95, -90, 0]` ° | 递送找手的预设关节位置；只影响本轮初始移动 |
| `delivery_start_pose_tolerance_rad` | `0.02` rad | 预设关节目标到位误差，约 1.15° |
| `delivery_keep_vertical_down` | `true` | `true`：让 TCP +Z 轴保持朝向参考系 -Z；`false`：保留每次实测 TCP 朝向 |
| `delivery_joint_velocity_rad_s` | `1.5` rad/s | 关节速度预算；减小后运动更慢，规划使用预算的 80% |
| `delivery_joint_acceleration_rad_s2` | `3.0` rad/s² | 关节加速度预算；减小后加减速更缓，规划使用预算的 80% |
| `delivery_pbvs_kp` | `0.5` | 每次向目标接近的误差比例；较小更缓、响应更慢，不是每秒增益 |
| `delivery_max_translation_step_m` | `0.04` m/步 | PBVS 单次最多请求前进 4 cm；这是步长，不是 TCP 速度 |
| `delivery_replan_rate_hz` | `20.0` Hz | PBVS/IK 的最高更新频率，实际受计算与响应时间影响 |
| `delivery_control_rate_hz` | `50.0` Hz | 状态、反馈和停止条件的检查频率，不代表相机检测频率 |
| `delivery_trajectory_min_duration_sec` | `0.4` s | 每段有限五次轨迹的最短虚拟时长；新目标可以提前接替，不必逐段停下 |
| `delivery_ik_max_joint_step_rad` | `0.5` rad | 任意关节的 IK 解相对实测角度超过此值就跳过，避免突然换支 |
| `delivery_workspace_enabled` | `true` | 启用目标工作区裁剪 |
| `delivery_workspace_half_extent_m` | `[0.7, 0.7, 0.4]` m | 以本轮开始时的实际 TCP 位置为中心，限制 XYZ 目标范围 |
| `delivery_position_tolerance_m` | `0.025` m | TCP 到目标距离小于 2.5 cm，才认为位置到位 |

`delivery_keep_vertical_down=false` 时朝向误差为零。开启后，启动时通过最短倾转确定一份固定朝下姿态，随后用原 PBVS 渐进调整：`delivery_max_rotation_step_rad` 限制每步转角，`delivery_rotation_tolerance_rad` 定义姿态到位容差；位置和姿态均到位后才允许释放。绕竖直轴的朝向由启动姿态确定，丢手恢复不重新选取。六个关节仍由 IK 联动，没有锁定某个 wrist 关节。五次关节插值期间可能有小幅姿态偏差，此选项是末端姿态目标，并非整条轨迹的严格几何约束。

当前 URDF 中 TCP +Z 沿夹爪伸出方向，`world` +Z 向上。更换夹爪模型或参考系后，应核对这两个轴的定义。

```yaml
delivery_keep_vertical_down: true # 夹爪垂直向下；改为 false 恢复原行为
```

修改后重启节点生效。开启后若起始姿态倾斜，追踪开始时夹爪会一边跟随一边逐步转向下方。`delivery_trajectory_rate_hz` 是旧配置兼容项，当前不按它逐点发送轨迹。

### 接手与超时参数

| 参数 | 当前值 | 含义 |
|---|---|---|
| `release_after_delivery` | `true` | 到位、手稳定且实际停稳后调用 `/gripper/release` |
| `delivery_hand_stable_hold_sec` | `3.0` s | 手部保持稳定的时间，可在接近过程中累计，并非到位后重新等 3 秒 |
| `delivery_hand_stable_radius_m` | `0.02` m | 有效手部位置相对稳定参考点的允许半径，超出后重新计时 |
| `delivery_release_min_samples` | `4` | 至少需要 4 个独立有效手部样本 |
| `delivery_stopped_velocity_rad_s` | `0.02` rad/s | 最终释放等阶段判断实际关节已停稳的阈值 |
| `delivery_start_hand_wait_sec` | `5.0` s | 启动等待就绪，以及到预设位置后静止等手的期限，不包含初始移动时间 |
| `delivery_hand_missing_frames` | `5` | 连续 5 次无效检测才暂停；单次漏检也会重置稳定计时 |
| `delivery_pose_timeout_sec` | `1.5` s | 最近有效手部测量过期后暂停，不再追旧目标 |
| `delivery_hand_lost_timeout_sec` | `3.0` s | 暂停后的恢复窗口；收到新测量且取消完成、停稳、反馈有效后恢复 |
| `delivery_feedback_timeout_sec` | `0.25` s | 关节、控制器参考和速度缩放反馈的时效限制 |
| `delivery_response_timeout_sec` | `0.5` s | 配置查询、IK、动作目标接受的响应期限 |
| `delivery_execution_margin_sec` | `3.0` s | 按 UR 缩放后的虚拟执行时间计算的余量 |
| `delivery_cancel_timeout_sec` | `3.0` s | 请求取消后等待运动终态与实际停止确认的期限；不是跟踪总时限 |
| `delivery_stop_settle_sec` | `0.2` s | 最新轨迹已确认终止后，持续确认实测与控制器参考停稳这么久，才回收已被接替的旧句柄 |

短时漏检期间继续使用最后有效目标；达到漏检帧数或测量过期条件后才取消运动并暂停。当前没有跟踪总时限。

`release_after_delivery=false` 时，满足同样的到位、稳定和停稳条件后以 `ARRIVED` 结束并保持夹持，并不会无限继续跟随。

### 首次低速试跑

可在原 YAML 的对应位置调整以下几项，再重启系统：

```yaml
delivery_joint_velocity_rad_s: 0.15
delivery_joint_acceleration_rad_s2: 0.3
delivery_max_translation_step_m: 0.01
delivery_trajectory_min_duration_sec: 0.6
release_after_delivery: false
```

**`delivery_*` 参数在节点启动时读取并缓存。修改 YAML 后重启；仅执行 `ros2 param set` 不能保证这些参数实际参与的控制计算改变。** UR 示教器速度滑块还会进一步影响实际速度。

工作区裁剪只限制目标位置。IK 使用规划场景检查目标解，当前没有整段关节轨迹的动态人体避障规划。

## 3. 启动系统

```bash
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
source install/setup.bash

ros2 launch sn_bringup full_system.launch.py \
  delivery_config:=/home/nanjun/sn_ws/src/sn_control/config/delivery_tracking.yaml \
  start_mqtt:=false start_mic:=false \
  color_profile:=1280x720x30 \
  align_depth:=false pointcloud:=false show_preview:=true
```

示教器运行 External Control；保持当前工具对应的 URDF `tcp` 定义正确。相机标定外参应已接入运行中的 TF，单独生成标定 YAML 不会自动替换外参。标定自动采集、`/Move` 手动运动等任务保持空闲，机械臂停稳后再开始跟踪。

## 4. 开始、停止与查看状态

在另一个终端先加载环境：

```bash
source /opt/ros/humble/setup.bash
source /home/nanjun/sn_ws/install/setup.bash

# 开始一轮递送：没看到手时先移动到配置的 start_pose，途中见手后开始 tracking
ros2 service call /trigger_placing_command std_srvs/srv/Trigger '{}'

# 停止当前跟踪
ros2 service call /delivery/stop std_srvs/srv/Trigger '{}'
```

服务返回成功表示请求已提交；实际执行阶段以状态话题为准。在单独终端持续观察：

```bash
ros2 topic echo /delivery/state
```

常见状态：`WAITING_HAND` 等待就绪或在 start_pose 静止等手，`MOVING_TO_START` 正在向预设起始位置移动并找手，`TRACKING` 跟随，`PAUSED` 暂停等待恢复，`RELEASING` 释放，`SUCCEEDED` 成功，`ARRIVED` 到位并保持夹持，`CANCELED` 取消，`FAILED` 失败。`STOPPING` 仍在等待停止确认；`FAULT` 表示存在未确认的运动/响应，工作流仍被占用。

### 停止后再次启动

已到本轮关节目标、实测停稳且参考位置/速度/加速度均已到终点时，程序先等待正常 Action 结果，避免在“控制器刚到位、结果还没发出”的窗口重复取消。其他目标仍正常发送取消，取消响应异常或被拒绝后按响应期限重试；普通“取消已接受”不会当作运动结束，只有服务端明确返回“目标已终止”才能作为终态证据。

Humble 的控制器会在实时线程先设置成功，再由非实时定时器发布 Action 结果；取消回调也可能对已不在实时活动指针上的目标返回接受。`runNonRealtime` 不会为处于取消中的目标发布成功，因此目标会卡在 `CANCELING`。本次用真实控制器插件和 GenericSystem 模拟硬件复现了这个窗口：原插件接受取消后不返回终态。[控制器源码](https://github.com/ros-controls/ros2_controllers/blob/2.54.1/joint_trajectory_controller/src/joint_trajectory_controller.cpp)、[实时目标句柄源码](https://github.com/ros-controls/realtime_tools/blob/2.15.1/include/realtime_tools/realtime_server_goal_handle.hpp)。

工程中的 `ur_controllers/ScaledJointTrajectoryController` 现在包装原取消回调：先执行原来的取消与保持位置逻辑，再在同一非实时互斥回调组中，每 10 ms 检查已接受取消的目标。只有目标已进入 `CANCELING` 且不再是实时活动目标时，才发布真正的 `CANCELED` 结果；不会把取消报成成功，也不修改实时插值、速度缩放、PBVS 或 IK。旧目标的补全只清理属于该目标的结果定时器，不影响新目标。**Action 取消终态不等于机械臂已经停稳**，客户端仍执行下述反馈确认。

必须编译 `ur_controllers` 并完整重启系统才能加载此修复；只编译 Python 包或只重启控制节点不够。启动后可只读检查：

```bash
ros2 param get /scaled_joint_trajectory_controller cancel_completion_guard_version
# 预期：String value is: 1；若未声明此参数，说明仍在加载旧插件
```

连续重规划中，已被接替的历史 Action 可能仍有未返回的结果。只有满足以下条件才允许回收这些历史句柄：

- **最新一次轨迹请求**已经收到真实终态，或取消服务明确确认其已终止；之后没有更新的发送或 IK 请求待处理。
- 剩余句柄全部已被最新请求接替，且接受结果已知；不存在未知的运动执行结果。
- 收到最新终态之后的新鲜关节与参考反馈；实际关节停稳，参考速度和加速度归零，参考位置接近实际位置，并持续满足 `delivery_stop_settle_sec`。

这时才回收历史句柄、完成原会话并解除工作流占用，允许再次启动；历史结果迟到不会影响新会话。若已经进入 `FAULT`，后来上述确认补齐，也会自动完成清理。**只有肉眼停住、只收到取消接受或仅仅等待超时，都不会强制解除占用。** 当前会话若刚处于暂停或故障中，重复触发将打印具体状态及未确认项，不会排队自动启动另一轮运动。

终态话题仍保留 `CANCELED`、`FAILED`、`ARRIVED` 等结果供查看，内部已回到 `IDLE` 后可重新触发。若仍不接受启动，查看 `Delivery stop confirmation timeout`、`Tracking request rejected` 或语音入口的 `Robot workflow busy`。递送活跃时提示具体状态、未结束目标编号、状态、取消标记、未知 I/O 与实际停稳情况；其他工作流占用时显示抓取目标和递送待启动标记，不会直接清空 busy 标志。

## 5. 关键检查命令

```bash
# 手部位置输出频率；关注长时间断流，不只看平均频率
ros2 topic hz /delivery/hand_pose --window 100

# 当前手部检测有效性
ros2 topic echo /hand_pose/right_visible --once

# 检测器是否启用了部分关键点补全
ros2 param get /hand_pose_detect_node partial_hand_enabled
ros2 param get /hand_pose_detect_node partial_hand_max_fit_error_m
ros2 param get /hand_pose_detect_node partial_hand_reference_timeout_sec

# 实际 TCP 在 world 下的位姿
ros2 run tf2_ros tf2_echo world tcp

# 相机光学帧到 tool0 的运行中变换
ros2 run tf2_ros tf2_echo tool0 camera1_color_optical_frame

# 确认加载的目标偏移和速度参数
ros2 param get /sn_control_node_mag delivery_offset
ros2 param get /sn_control_node_mag delivery_joint_velocity_rad_s
ros2 param get /sn_control_node_mag delivery_use_start_pose
ros2 param get /sn_control_node_mag delivery_start_pose_deg

# 控制器状态：scaled_joint_trajectory_controller 应为 active
ros2 control list_controllers

# UR 速度缩放；当前驱动的 100.0 表示 100%
ros2 topic echo /speed_scaling_state_broadcaster/speed_scaling --once
```

不启动时查看 `/delivery/state` 和控制节点日志，重点检查手部消息、TF、关节反馈、`/compute_ik` 与轨迹控制器是否就绪。跟踪中保持不动时，也检查目标是否被工作区裁剪、是否持续出现 IK 失败，以及是否已满足稳定到位条件而结束。

## 6. 更新代码后生效

本工程当前运行的是 `install` 中的安装副本。源码修改后，应在确认机械臂已停稳、退出旧系统后更新对应包并重新启动，避免只改源码而继续运行旧版本：

```bash
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
CMAKE_BUILD_PARALLEL_LEVEL=2 MAKEFLAGS=-j2 colcon build \
  --packages-select ur_controllers sn_control sn_hand_detect --executor sequential
source install/setup.bash
```

2026-11-13 合计 198 项离线回归通过，包括起始移动与 tracking 交接，以及 busy 时各语音入口显示实际原因且不放行新运动的回归。C++ 控制器在 `/tmp/sn_cancel_race_validation` 隔离编译通过，没有覆盖工程现有 `install`。独立 ROS 域 219、独立命名空间和 GenericSystem 模拟硬件下，原插件复现了“到位后、成功结果发布前取消”无终态的问题；修复插件的 4 项真实 ROS Action 回归全部通过，覆盖该竞态、运动中正常取消、旧目标取消不影响新目标成功，以及运行时版本检查。未执行实机运动测试，实际识别成功率和追踪效果仍需现场验证。
