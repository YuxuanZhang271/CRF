# 手部 Tracking 使用简表

[轨迹规划简明原理](DELIVERY_TRAJECTORY_MATH.md) · 配置文件 [delivery_tracking.yaml](../updates/src/sn_control/config/delivery_tracking.yaml)。下表数值为当前工程配置；启动时可通过 `delivery_config` 指定其他 YAML。

完整系统的器具抓取使用同一个关节轨迹控制器。识别得到固定抓取点后，MoveIt 生成经过预抓取平面并垂直下探的路径，控制节点再将整条路径重定时为位置、速度、加速度连续的五次轨迹。经过预抓取点时不等待，TCP 到达并停稳后才夹持。普通和电磁铁器具沿用原抓取高度；舵机器具保留较高的抓取点，预抓取平面也随之抬高。电磁铁在轨迹发送前确认启用。

抓取接近和下探时，规划器在转腕结束等需要降速的位置提前减速，并平滑调整相邻段的用时。每轮调整都会重新检查六轴速度和加速度，保留耗时最短的合规方案。日志中的 `Grasp approach plan` 给出轨迹点数和预计运动时长，不含夹爪准备时间。持械抬升、找手和最终递送沿用原有时间分配。

可在同一配置中调整 `grasp_joint_velocity_rad_s`、`grasp_joint_acceleration_rad_s2` 和 `grasp_blend_m`。路径不完整或采样碰撞检查失败时，抓取会终止并记录原因。运动中可调用 `ros2 service call /grasp/stop std_srvs/srv/Trigger '{}'` 请求取消。

### 抓取选向和抬升回正

```text
到达初始位 → 记录 world 系 TCP 朝向 → 选择较近的夹持方向
→ 下探停稳 → 夹持 → 竖直抬升并同步回正 → 到位停稳 → 抓取完成或继续递送
```

夹爪的两个方向按相差 180° 的对称抓取处理。以实测 TCP 为起点，比较检测姿态及绕工具自身 Z 轴转半圈的等价姿态，保留抓取位置和接近轴。若规划路径中第六轴相对起点的偏移超过 90°，换另一方向重新规划一次。两条路径都超限则抓取失败，不执行长转。

`grasp_lift_m` 默认 **0.065 m**。从实际夹持位置沿 world +Z 抬升，按抬升进度沿最短弧回正。升到一半时完成一半转角，全程只发送一条抬升轨迹。检查路径和碰撞采样后执行，确认高度、朝向和停稳状态后才允许递送。失败时保留持械记录。

持械时保持初始位 TCP 在 world 中的完整朝向，第六轴会随其他关节补偿。当前模型的初始 TCP 相对竖直有约 4° 倾角。器械从离开台面时就随夹爪旋转，需核对两面夹持是否等效，以及整个抬升过程的器械净空。MoveIt 只能检查已建模的物体。

## 1. 功能流程

```text
收到递送指令 → 等待控制器就绪及本轮新定位（首帧窗口 0.2 s）
  ├─ 已看到有效右手 → 跳过预设位，平滑起步跟随
  └─ 未看到手 → MOVING_TO_START：连续五次关节轨迹移动到预设 start_pose
       ├─ 途中看到手且 TF 可用 → 快速运动时先减速，低速时接入跟随
       └─ 到位仍无手 → WAITING_HAND：静止等待，超时则结束

camera1 检测手掌 → /hand_pose/right → 按图像时间查询 TF
→ /delivery/hand_pose（world）→ 原 PBVS 小步接近 → IK → 连续关节轨迹
→ 跟随到位、手部稳定、机械臂停稳 → 锁定手心 → 最后一段递送 → 到位停稳后释放
```

跟随阶段使用滤波后的手心位置加 `delivery_offset`。手部稳定判定和最终锁定使用原始测量。**锁定后不再跟随手部变化，手移开或被遮挡也会继续前往锁定位置。** 当前 TCP 目标位于手心正上方 3 cm，器械最低点的净空取决于装夹。

### 没有 camera2 时的递送起始移动

工程默认开启 `delivery_use_start_pose`。启动递送后优先等待本轮的新定位，窗口内见手就跳过预设位。没有手时只发送一次预设目标，到位后继续等手。运动中仍检查控制器反馈、动作响应、执行期限和停止请求。

参数位于 `src/sn_control/config/delivery_tracking.yaml`：

```yaml
delivery_use_start_pose: true # false 恢复原来的静止等手方式
delivery_start_pose_deg: [-180.0, -95.0, 96.0, -95.0, -90.0, 0.0] # 六轴绝对关节角，单位度
delivery_start_pose_tolerance_rad: 0.02 # 预设关节位置到位容差
delivery_start_hand_wait_sec: 5.0 # 控制就绪期限，以及到达 start_pose 后的静止等手期限
```

六轴依次为 `shoulder_pan_joint`、`shoulder_lift_joint`、`elbow_joint`、`wrist_1_joint`、`wrist_2_joint`、`wrist_3_joint`。默认角度取自当前源码 `move_to_startup_pose()`，但递送准备的角度以后以 YAML 为准；该旧函数仍供独立的手动归位和抓取准备使用。请修改源码配置，不要直接修改 `install` 中的副本。

预设移动不占用到位后 5 秒的等手时间。进入跟随后即使丢手也不会返回预设位，按丢手减速和恢复流程处理。

途中见手时，若关节实测或参考速度超过 0.18 rad/s，或参考加速度超过 0.6 rad/s²，优先沿原方向减速。临近终点时可沿用原轨迹自然减速。进入低速区即可用最新手部位置求逆解，发送前再次检查速度和加速度。新轨迹继承控制器参考位置、速度和加速度。主动 STOP 不等待交接。以上阈值分别取规划速度和加速度上限的 15% 和 25%。

开启新准备阶段后，语音和“抓取后递送”入口不再先执行旧的阻塞收臂/转腕动作，而是交给统一递送状态机；固定 start_pose 模式下，语音方位角仅保留在命令记录中，不额外覆盖 YAML 的起始关节角。关闭新阶段时，持械递送仍保持初始朝向，只有空手语音入口保留旧的方位收臂准备。

持械找手时，MoveIt 由预设关节角正解 TCP 位置，再按初始朝向规划笛卡尔路径。预设关节角应与初始朝向相容，否则路径终点校验会拒绝执行。期间见手可提前切入跟踪。空手找手保留原五次关节轨迹。跟踪工作区以实际交接位置为中心。

### MediaPipe 部分手部可见时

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

掌心原点始终按 `(腕部 + 食指根 + 中指根 + 小指根) / 4` 定义，缺失点由合格配准估计，避免随可见点集合改变而直接切换原点。掌面坐标系仍按腕到中指方向定义 X 轴，掌面法线定义 Z 轴；法线无法可靠计算时只发布有效位置，当前运动控制仍可继续使用位置。夹爪不跟随补全的手掌朝向。

检测节点参数位于 [delivery_tracking.yaml](../updates/src/sn_control/config/delivery_tracking.yaml) 顶部的 `/hand_pose_detect_node` 段。

| 参数 | 默认值 | 含义 |
|---|---|---|
| `partial_hand_enabled` | `true` | 启用部分关键点配准；关闭时恢复原掌部深度规则 |
| `partial_hand_max_fit_error_m` | `0.015` | 参与配准的实测三维点允许残差，单位米；不是掌心绝对定位精度 |
| `partial_hand_reference_timeout_sec` | `0.5` | 模型短时失败时可信掌心参考的最长年龄；回退不会延长此期限 |

参数在 `/hand_pose_detect_node` 启动时读取，修改后重启检测节点。`full_system` 使用默认启用值，无须修改递送速度、偏移或轨迹参数。诊断日志中的 `partial_palm` 表示模型配准成功次数，`partial_palm_translation` 表示短时位置回退成功次数，`partial_palm_model_rejected` 表示模型路径失败次数，`partial_palm_rejected` 表示两条路径都失败。若输入没有米制手形模型，则兼容旧定位规则，不进行补全。

这个功能仍要求 MediaPipe 在当前图像中识别到手并输出关键点。手被裁切过多导致模型完全无输出时，不能仅靠深度恢复手；模型也没有为这里提供独立、可靠的逐点遮挡判断，因此画面内部被物体遮挡的预测点仍可能错误。补全部分属于估计结果，不能等同于缺失关键点的直接实测。

### RTMPose-M 部分手部可见时

RTMDet-Nano 检测手框，RTMPose-M 输出 21 个二维关键点。左右手沿用工程的分类约定，使用已有 `hand_landmarker.task` 中的 [TFLite 模型](https://github.com/google-ai-edge/mediapipe/blob/master/mediapipe/tasks/cc/vision/hand_landmarker/hand_landmarks_detector_graph.cc) 在 CPU 上检查手部存在性和左右手。位置由 RTMPose 和当前帧深度确定。左右手置信度不足或两只不同的手被判为同侧时，不发布该侧位置。

| 当前帧 | 掌心定位方式 |
|---|---|
| 腕部、食指根、中指根、小指根的三维测量完整且跨度合理 | 沿用四点三维均值和可选掌面朝向 |
| 部分点出画或缺深度 | 按掌部、近端关节、其余手指的顺序补充画内实测点。用一致点的深度中值反投影到原四点定义的二维掌心，仅发布位置 |
| 掌心本身出画、深度不足或分散 | 本帧无效，不沿用旧深度。右手失效时沿用现有丢帧和减速逻辑 |

在 [delivery_tracking.yaml](../updates/src/sn_control/config/delivery_tracking.yaml) 的 `/hand_pose_detect_node.ros__parameters` 下调整 RTMPose-M 参数，重启检测节点后生效。

| 参数 | 默认值 | 含义 |
|---|---|---|
| `rtmpose_min_detection_score` | `0.20` | RTMDet 手部检测框最低分数，范围 0 到 1 |
| `rtmpose_min_presence_score` | `0.40` | 手部存在最低置信度，范围 0 到 1 |
| `rtmpose_min_handedness_score` | `0.50` | 左右手共用，范围 0.5 到 1。默认右手分数大于 0.50 判右手，小于 0.50 判左手，平分时丢弃 |
| `rtmpose_min_keypoint_score` | `0.15` | 低于该分数的关键点不采样 |
| `rtmpose_min_depth_points` | `3` | 部分定位所需的不同实测点数，范围 3 到 21 |
| `rtmpose_depth_tolerance_m` | `0.045` | 部分定位时深度与中值的最大偏差，单位米 |

画外点不采样。符合深度偏差要求的点须占多数，且点群有足够跨度、靠近掌心。画内点也可能被遮挡，手指深度与掌心可能不同。该估计仍需用真实 RGB-D 核验。

`partial_hand_enabled` 默认开启，关闭后 RTMPose 要求掌心四点完整。配准残差和参考超时只用于 MediaPipe。DEBUG 统计中 `rtmpose_visible_depth` 表示可见点估深成功次数，`rtmpose_palm_rejected` 表示掌心定位失败次数。

## 2. 重要运动参数

| 参数 | 当前值 | 作用及调整方向 |
|---|---|---|
| `delivery_frame` / `delivery_tcp_frame` | `world` / `tcp` | 手掌与 TCP 的共同参考系、实际使用的末端帧 |
| `delivery_offset` | `[0.1, 0.0, 0.15]` m | 跟随时 TCP 相对手心的 world 偏移 |
| `delivery_final_offset` | `[0.0, 0.0, 0.03]` m | 最终 TCP 相对锁定手心的 world 偏移 |
| `delivery_final_position_tolerance_m` | `0.005` m | 最终位置容差 |
| `delivery_final_max_distance_m` | `0.30` m | 限制两组偏移之差和末段实际请求位移 |
| `delivery_final_speed_m_s` | `0.06` m/s | 按末段位移和平均速度上限确定最短时长 |
| `delivery_final_timeout_sec` | `5.0` s | 从锁定到确认到位的总时限，包含规划等待和速度缩放影响 |
| `delivery_brake_min_duration_sec` | `0.3` s | 丢手时新减速段的最短虚拟时长 |
| `delivery_use_start_pose` | `true` | 首帧窗口结束仍无手时向预设位移动 |
| `delivery_first_hand_wait_sec` | `0.2` s | 启动时等待新定位，设为 0 可跳过窗口 |
| `delivery_start_pose_speed_scale` | `0.65` | 仅找手段，速度上限乘此系数，加速度上限乘其平方 |
| `delivery_tracking_ramp_sec` | `0.8` s | 首次跟随提速时间，按 UR 虚拟时间计 |
| `delivery_resume_ramp_sec` | `0.3` s | 减速或暂停后重新跟随的提速时间 |
| `delivery_hand_filter_tau_sec` | `0.10` s | 小幅抖动的滤波时间常数，越大越平缓 |
| `delivery_hand_filter_scale_m` | `0.03` m | 越小越快响应手部移动 |
| `delivery_start_pose_deg` | `[-180, -95, 96, -95, -90, 0]` ° | 递送找手的预设关节位置；只影响本轮初始移动 |
| `delivery_start_pose_tolerance_rad` | `0.02` rad | 预设关节目标到位误差，约 1.15° |
| `delivery_keep_vertical_down` | `true` | 仅影响空手跟踪。持械时保持初始位的 TCP 世界朝向 |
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

持械时，找手、跟踪、丢手恢复及最终递送共用抓取前记录的初始 TCP 朝向。空手时，`delivery_keep_vertical_down=true` 将 TCP +Z 轴转向 world -Z，关闭则保持实测朝向。跟踪时 `delivery_max_rotation_step_rad` 限制每步转角，`delivery_rotation_tolerance_rad` 定义姿态到位容差。关节插值和跟随误差可能引起小幅姿态偏差。

当前 URDF 中 TCP +Z 沿夹爪伸出方向，`world` +Z 向上。更换夹爪模型或参考系后，应核对这两个轴的定义。

```yaml
delivery_keep_vertical_down: true # 空手时使夹爪垂直向下
```

修改后重启节点生效。空手开启后若起始姿态倾斜，追踪开始时夹爪会一边跟随一边逐步转向下方。`delivery_trajectory_rate_hz` 是旧配置兼容项，当前不按它逐点发送轨迹。

### 接手与超时参数

| 参数 | 当前值 | 含义 |
|---|---|---|
| `release_after_delivery` | `true` | 到位、手稳定且实际停稳后调用 `/gripper/release` |
| `delivery_hand_stable_hold_sec` | `1.0` s | 以原始手心位置判定稳定，跟随时可累计，漏检即重计 |
| `delivery_hand_stable_radius_m` | `0.02` m | 有效手部位置相对稳定参考点的允许半径，超出后重新计时 |
| `delivery_release_min_samples` | `4` | 至少需要 4 个独立有效手部样本 |
| `delivery_stopped_velocity_rad_s` | `0.02` rad/s | 最终释放等阶段判断实际关节已停稳的阈值 |
| `delivery_start_hand_wait_sec` | `5.0` s | 启动等待就绪，以及到预设位置后静止等手的期限，不包含初始移动时间 |
| `delivery_slowdown_frames` | `2` | 连续漏检达到此帧数，提前减速 |
| `delivery_slowdown_timeout_sec` | `0.20` s | 测量过旧或定位断流时提前减速 |
| `delivery_resume_samples` | `2` | 减速或暂停后恢复所需的连续有效新定位数 |
| `delivery_hand_missing_frames` | `8` | 持续漏检后必须停稳再恢复 |
| `delivery_pose_timeout_sec` | `3.0` s | 定位过期或提前减速后未恢复，进入正式暂停流程 |
| `delivery_hand_lost_timeout_sec` | `5.0` s | 暂停后的恢复窗口；减速停稳后开始计时，等待新的手部测量和有效反馈 |
| `delivery_feedback_timeout_sec` | `0.25` s | 关节、控制器参考和速度缩放反馈的时效限制 |
| `delivery_response_timeout_sec` | `0.5` s | 配置查询、IK、动作目标接受的响应期限 |
| `delivery_execution_margin_sec` | `3.0` s | 按 UR 缩放后的虚拟执行时间计算的余量 |
| `delivery_cancel_timeout_sec` | `3.0` s | 请求取消后等待运动终态与实际停止确认的期限；不是跟踪总时限 |
| `delivery_stop_settle_sec` | `0.2` s | 最新轨迹已确认终止后，持续确认实测与控制器参考停稳这么久，才回收已被接替的旧句柄 |

- 首次漏检会丢弃待返回的逆解，停止向旧手心追加目标。
- 短暂漏检时保持 `TRACKING`，沿原方向提前减速。减速段若会反向、越过原终点或超限，就沿当前轨迹自然减速。收到连续两帧新定位后可从当前参考位置、速度和加速度接回。
- 持续漏检时进入 `BRAKING`，复用已发送的减速段。停稳后进入 `PAUSED`，重新等新定位。主动 STOP 始终立即处理。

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

`delivery_final_offset` 可通过 ROS 运行时调整，在下一轮递送开始时读取。例如将最终 TCP 高度改为 12 cm。

```bash
ros2 param set /sn_control_node_mag delivery_final_offset "[0.0, 0.0, 0.12]"
```

永久修改请编辑 YAML 后重启。其他递送参数在节点启动时缓存。UR 速度缩放会影响实际时长，当前缩放下计划无法在锁定期限内完成时，控制器会拒绝发送末段轨迹并保持夹持。

工作区裁剪只限制目标位置。IK 使用规划场景检查目标解，当前没有整段关节轨迹的动态人体避障规划。

## 3. 启动系统

默认从 [delivery_tracking.yaml](../updates/src/sn_control/config/delivery_tracking.yaml) 顶部的 `/hand_pose_detect_node.ros__parameters` 读取配置。默认使用 RTMPose-M 和 GPU。`inference_max_width` 默认 640 像素，深度仍使用原图。

命令行指定的模型或设备只覆盖本次启动的对应项。省略该项或指定 `config` 就会读取 YAML。

| 方案 | 启动参数 |
|---|---|
| MediaPipe 使用 GPU | `hand_backend:=mediapipe hand_inference_device:=gpu` |
| RTMPose-M 使用 GPU（默认） | `hand_backend:=rtmpose_m hand_inference_device:=gpu` |
| RTMPose-M 使用 CPU | `hand_backend:=rtmpose_m hand_inference_device:=cpu` |

GPU 模式下 RTMDet 和 RTMPose 使用 ONNX Runtime CUDA，初始化失败会报错。首次在其他机器启用 RTMPose 时，在工作区根目录安装额外依赖并构建检测包。仅使用 MediaPipe 时无需安装这些额外依赖。

以下命令从仓库内执行，假定已有 ROS 2 构建环境。先将 `hand_landmarker.task`、`rtmdet.onnx` 和 `rtmpose.onnx` 放到仓库根目录的 `models/scrub-nurse/`。RTMPose-M 也需要 `hand_landmarker.task` 判断左右手。

```bash
cd "$(git rev-parse --show-toplevel)/src/scrub_nurse_robo/updated_ws"
export SN_WORKSPACE_DIR="$PWD"
mkdir -p src/sn_hand_detect/models
for model in hand_landmarker.task rtmdet.onnx rtmpose.onnx; do
  test -e "src/sn_hand_detect/models/$model" || ln -sr "../../../models/scrub-nurse/$model" "src/sn_hand_detect/models/$model"
done
python3 -m pip install --user -r requirements-rtmpose.txt
source /opt/ros/humble/setup.bash
colcon build --packages-select sn_hand_detect sn_bringup
source install/setup.bash
```

`src/sn_hand_detect/models/` 中的模型随包安装，启动时不联网。权重来自 OpenMMLab 的 [RTMDet-Nano Hand](https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmdet_nano_8xb32-300e_hand-267f9c8f.zip) 和 [RTMPose-M Hand5](https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-m_simcc-hand5_pt-aic-coco_210e-256x256-74fb594_20230320.zip)。

手部关键点推理默认使用 `hand_inference_device:=gpu`。启动时核对日志中的 `RTMDet-Nano + RTMPose-M initialized on GPU`。切换到 MediaPipe 时检查 `MediaPipe Hand Landmarker initialized with GPU delegate`。GPU 初始化失败会报告错误。如需改用 CPU，在启动命令中将参数改为 `hand_inference_device:=cpu` 后重启。该参数只影响手部模型，器械识别、深度处理和控制参数保持原配置。

本机 MediaPipe 0.10.21 的 GPU 后端在首帧记录过 `tensor.cc:410` 张量重复写入错误。离线测试能继续输出关键点，但不能据此确认实机定位精度。接入机械臂前应先对照相机画面检查左右手分类、掌心位置和定位连续性。

```bash
cd "$(git rev-parse --show-toplevel)/src/scrub_nurse_robo/updated_ws"
export SN_WORKSPACE_DIR="$PWD"
source /opt/ros/humble/setup.bash
source install/setup.bash

ros2 launch sn_bringup full_system.launch.py \
  delivery_config:="$PWD/src/sn_control/config/delivery_tracking.yaml" \
  start_mqtt:=false start_mic:=false \
  color_profile:=1280x720x30 \
  align_depth:=false pointcloud:=false show_preview:=true
```

示教器运行 External Control；保持当前工具对应的 URDF `tcp` 定义正确。相机标定外参应已接入运行中的 TF，单独生成标定 YAML 不会自动替换外参。标定自动采集、`/Move` 手动运动等任务保持空闲，机械臂停稳后再开始跟踪。

### D435 连接恢复

`full_system` 启动时按序列号寻找 camera1，未找到时每 1 秒重试。若相机已枚举却持续报 `Frames Timeout`，在任务结束、旧系统退出后，给上面的启动命令追加 `camera1_initial_reset:=true`。驱动会在打开图像流前复位一次 camera1。正常启动默认关闭复位，camera2 不受影响。

用 `lsusb -t` 检查 D435 所在的 `uvcvideo` 分支是否为 `5000M`。若频繁出现 `USB disconnect`，任务停止后将相机改接主机独立 USB 3 端口，保留相机安装位置，再检查彩色和深度两路。窗口刷新率不能单独用来判断 USB 是否断连。

退出相机节点后，在工作区根目录执行独立检查。脚本只记录时间和帧号，预热 1 秒后按工程配置采样 30 秒。

```bash
python3 src/sn_bringup/scripts/check_d435_usb.py
journalctl -k --since '3 minutes ago' | grep -Ei 'usb |uvcvideo|xhci'
```

| 现象 | 排查顺序 |
|---|---|
| 无法枚举、地址分配失败或只有 480 Mbps | 断开相机两端，换短 USB 3 数据线，直连主机，再核对速率 |
| 已有 5000 Mbps，但两路同时停帧并伴随 USB 重置 | 依次替换线材、主机端口、相机，每次只换一项，重复同一测试 |
| SDK 双流正常，ROS 图像仍少于同时间段的相机元数据 | 检查 DDS 传输和订阅端的处理耗时 |

脚本以两路各 ≥29 FPS 且最长间隔 <200 ms 为本工程的初筛条件，间隔包含首尾断流。跳过的帧号仅统计相邻已收帧之间的空缺。实际递送前还需核对内核日志和标定。

`full_system` 只给 camera1 发布端加载 [16 MiB Fast DDS 配置](../updates/src/sn_bringup/bringup/camera_fastdds.xml)。使用自定义 DDS 配置、其他中间件或 `ROS_LOCALHOST_ONLY=1` 时沿用原设置。此项只影响 ROS 传输，无法恢复未枚举的 USB 设备。

## 4. 开始、停止与查看状态

在另一个终端先加载环境：

```bash
source /opt/ros/humble/setup.bash
source "$(git rev-parse --show-toplevel)/src/scrub_nurse_robo/updated_ws/install/setup.bash"

# 开始一轮递送：没看到手时先移动到配置的 start_pose，途中见手后开始 tracking
ros2 service call /trigger_placing_command std_srvs/srv/Trigger '{}'

# 停止当前跟踪
ros2 service call /delivery/stop std_srvs/srv/Trigger '{}'
```

服务返回成功表示请求已提交；实际执行阶段以状态话题为准。在单独终端持续观察：

```bash
ros2 topic echo /delivery/state
```

常见状态：`WAITING_HAND` 等待就绪或在 start_pose 静止等手，`MOVING_TO_START` 正在向预设起始位置移动并找手，`TRACKING` 跟随，`BRAKING` 丢手减速，`PAUSED` 暂停等待恢复，`FINAL_APPROACH` 锁定手心后递送，`RELEASING` 释放，`SUCCEEDED` 成功，`ARRIVED` 到位并保持夹持，`CANCELED` 取消，`FAILED` 失败。`STOPPING` 仍在等待停止确认；`FAULT` 表示存在未确认的运动/响应，工作流仍被占用。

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
ros2 param get /hand_pose_detect_node hand_backend
ros2 param get /hand_pose_detect_node hand_inference_device
ros2 param get /hand_pose_detect_node partial_hand_enabled
ros2 param get /hand_pose_detect_node partial_hand_max_fit_error_m
ros2 param get /hand_pose_detect_node partial_hand_reference_timeout_sec

# 实际 TCP 在 world 下的位姿
ros2 run tf2_ros tf2_echo world tcp

# 相机光学帧到 tool0 的运行中变换
ros2 run tf2_ros tf2_echo tool0 camera1_color_optical_frame

# 确认加载的目标偏移和速度参数
ros2 param get /sn_control_node_mag delivery_offset
ros2 param get /sn_control_node_mag delivery_final_offset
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
cd "$(git rev-parse --show-toplevel)/src/scrub_nurse_robo/updated_ws"
export SN_WORKSPACE_DIR="$PWD"
source /opt/ros/humble/setup.bash
CMAKE_BUILD_PARALLEL_LEVEL=2 MAKEFLAGS=-j2 colcon build \
  --packages-select ur_controllers sn_control sn_hand_detect --executor sequential
source install/setup.bash
```

2026-11-13 合计 198 项离线回归通过，包括起始移动与 tracking 交接，以及 busy 时各语音入口显示实际原因且不放行新运动的回归。C++ 控制器在 `/tmp/sn_cancel_race_validation` 隔离编译通过，没有覆盖工程现有 `install`。独立 ROS 域 219、独立命名空间和 GenericSystem 模拟硬件下，原插件复现了“到位后、成功结果发布前取消”无终态的问题；修复插件的 4 项真实 ROS Action 回归全部通过，覆盖该竞态、运动中正常取消、旧目标取消不影响新目标成功，以及运行时版本检查。未执行实机运动测试，实际识别成功率和追踪效果仍需现场验证。
