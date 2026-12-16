# `reaching_command_callback` 当前逻辑总结

当前使用的回调函数位于：

`src/sn_control/sn_control/sn_control_node_mag.py` 中的 `reaching_command_callback()`。

## 抓取高度开关

配置项位于 `src/sn_control/config/delivery_tracking.yaml`：

```yaml
use_fixed_grasp_depth: true # true：各器具固定 world Z；false：深度相机解算并经 TF 转换后的 world Z
```

默认保留固定高度。设为 `false` 时，`grasp_z = msg.target_pose.pose.position.z`，不使用各器具的 `*_fixed_world_z` 参数；相机光学坐标中的原始深度必须先转换到 world。两种模式均保留下面的接近和抬升偏移。此开关在每次抓取开始时读取，运行时切换只影响下一次抓取：

```bash
ros2 param set /sn_control_node_mag use_fixed_grasp_depth false
ros2 param get /sn_control_node_mag use_fixed_grasp_depth
# 恢复固定高度
ros2 param set /sn_control_node_mag use_fixed_grasp_depth true
```

## 通用抓取流程

所有器械共享以下运动流程：

1. 调用 `/gripper/reset` 重置夹爪。
2. 使用 PTP 移动到预抓取位置：`Z = grasp_z + 0.05 m`，速度为 `0.2`。
3. 使用 LIN 下降到抓取位置：普通夹爪和电磁铁为 `Z = grasp_z + 0.01 m`，舵机夹爪组为 `Z = grasp_z - 0.008 m`，速度为 `0.2`。
4. 根据器械类别执行对应的夹取方式。
5. 如果当前动作是单独的 `grasp`，使用 LIN 抬升到 `Z = grasp_z + 0.10 m`。
6. 如果当前动作是 `grasp_and_deliver`，则跳过普通抬升步骤，直接执行 `execute_delivery()`。

运动中的 X、Y 坐标和完整的四元数姿态，均直接使用检测节点发布的 `target_pose`。

## 各器械处理方式

| 器械类别 | 中文名称 | Z 坐标来源 | 夹取装置 | 夹取时机 |
|---|---|---|---|---|
| `clip` | 手术夹 | 固定 `0.822 m` 或相机解算 Z | 普通夹爪 `/gripper/grasp` | 下降到 `Z + 0.01 m` 后 |
| `curved_grasper` | 弯抓钳 | 固定 `0.842 m` 或相机解算 Z | 舵机夹爪 `/gripper/gripper_servo` | 下降到 `Z - 0.008 m` 后 |
| `forceps` | 镊子 | 固定 `0.822 m` 或相机解算 Z | 普通夹爪 `/gripper/grasp` | 下降到 `Z + 0.01 m` 后 |
| `gauze` | 纱布 | 固定 `0.823 m` 或相机解算 Z | 普通夹爪 `/gripper/grasp` | 下降到 `Z + 0.01 m` 后 |
| `laparoscopic_scissors` | 腹腔镜剪刀 | 固定 `0.842 m` 或相机解算 Z | 舵机夹爪 `/gripper/gripper_servo` | 下降到 `Z - 0.008 m` 后 |
| `mayo_scissors` | 梅奥剪 | 固定 `0.843 m` 或相机解算 Z | 电磁铁 `/gripper/magnet` | 在下降前的预抓取位置开启 |
| `needle_holder` | 持针器 | 固定 `0.823 m` 或相机解算 Z | 电磁铁 `/gripper/magnet` | 在下降前的预抓取位置开启 |
| `straight_grasper` | 直抓钳 | 固定 `0.842 m` 或相机解算 Z | 舵机夹爪 `/gripper/gripper_servo` | 下降到 `Z - 0.008 m` 后 |

表中固定高度为源码默认值，选择由 `use_fixed_grasp_depth` 决定；实际高度以运行时参数为准。

## 器械分组

### 电磁铁

- `mayo_scissors`
- `needle_holder`

定义位置：`src/sn_control/sn_control/sn_control_node_mag.py:470`

### 舵机夹爪

- `curved_grasper`
- `laparoscopic_scissors`
- `straight_grasper`

定义位置：`src/sn_control/sn_control/sn_control_node_mag.py:474`

### 普通夹爪

- `clip`
- `forceps`
- `gauze`

不在电磁铁或舵机夹爪集合中的器械，会默认调用 `/gripper/grasp`。

## `forceps` 高度示例

`use_fixed_grasp_depth=true` 时，`forceps` 的检测 Z 坐标会被覆盖，回调使用参数 `forceps_fixed_world_z`，当前默认值为 `0.822 m`。

因此 `forceps` 的默认运动高度为：

- 预抓取：`0.872 m`
- 接近抓取：`0.832 m`
- 单独抓取后抬升：`0.922 m`

`use_fixed_grasp_depth=false` 时，上述三步分别使用相机解算的 world Z 加 `0.05`、`0.01`、`0.10 m`。

参数定义位置：`src/sn_control/sn_control/sn_control_node_mag.py:463`

## 失败处理

以下任一操作失败时，当前抓取流程会停止并调用 `clear_workflow()`：

- 夹爪重置失败。
- 预抓取移动失败。
- 下降运动失败。
- 普通夹爪、舵机夹爪或电磁铁调用失败。
- 抬升或后续交付流程失败。

## 注意事项

- 日志中写有 `grasp & magnet`，但 `mayo_scissors` 和 `needle_holder` 实际只会调用电磁铁，不会再调用普通夹爪。
- 电磁铁在机械臂下降前开启；普通夹爪和舵机夹爪在下降完成后启动。
- `msg.trigger` 为 `False` 时，回调会直接返回，不执行任何运动。
