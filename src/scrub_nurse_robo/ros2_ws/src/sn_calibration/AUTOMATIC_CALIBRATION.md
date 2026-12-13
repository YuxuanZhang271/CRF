# 按视点自动采集标定数据

拍完一批数据后直接运行 `sn_calibrate_all` 即可标定（自动选择最新会话，也可传 root 指定），四组划分和人工审核均为可选。

已沿用 `image_capture` 的视点 YAML 和 `/scaled_joint_trajectory_controller/follow_joint_trajectory`。原 `image_capture` 程序保持不变。自动标定流程由 `sn_calibration/auto_capture` 执行：

```text
调用 auto_start
    ↓
读取视点文件，等待相机、实际反馈、控制器配置就绪
    ↓
低速移动到当前关节视点
    ↓
动作成功 + 实际关节到位 + 停稳 + dwell_seconds
    ↓
请求采集新图像 → 检查完整棋盘格和曝光前后停稳反馈
    ↓
SAVED：保存 PNG、实际 TCP 位姿、视点名称和用途
    ↓
下一个视点 → 全部完成后保持最后视点
```

动作失败、反馈过期或拍照超时会终止本轮，不会继续驶向下一点。调用 `auto_stop` 后取消当前动作，并等待动作终态和实际停稳；无法确认时进入 `FAULT`，阻止启动新一轮。停止响应表示请求已发出，以最终状态为准。

## 1. 参数与视点

相机、棋盘格和零偏置 TCP 仍在 `config/calibration.yaml` 中配置。自动运行额外使用 `config/automatic.yaml`。

| 参数 | 默认值 | 含义 |
|---|---|---|
| `auto_joint_velocity_rad_s` | 0.15 | 关节速度预算，规划使用 80%，不是 TCP 线速度 |
| `auto_joint_acceleration_rad_s2` | 0.3 | 关节加速度预算，规划使用 80% |
| `auto_target_tolerance_rad` | 0.02 | 拍照前的实际关节到位容差 |
| `auto_motion_timeout_sec` | 300 | 每个动作的墙钟期限；UR 速度滑块会影响完成时间 |
| `capture_group` | handeye | 未填写 `group` 的视点默认用途，可在两轮之间修改 |
| `viewpoints_file` | 启动参数指定 | 原 `image_capture` 格式，支持每点增加 `group` |

`move_seconds` 是该段的最短规划时长。程序根据关节位移、速度/加速度预算自动延长，发送终点位置及零速度、零加速度，利用现有控制器五次样条从静止起点运动到静止终点。控制器需使用工程已有的 `open_loop_control=true`、`interpolation_method=splines`、`set_last_command_interface_value_as_state_on_activation=false`；程序会查询这些设置，并检查初始参考位置与实际位置一致。

视点示例（角度沿用原 `middle`，不代表这个位置一定能看到你的标定板）：

```yaml
joint_names:
  - shoulder_pan_joint
  - shoulder_lift_joint
  - elbow_joint
  - wrist_1_joint
  - wrist_2_joint
  - wrist_3_joint

viewpoints:
  - name: middle
    joints: [-3.145796, -1.004, 0.733, -1.281, -1.571, 0.003]
    move_seconds: 5.0
    dwell_seconds: 1.0
    group: handeye
```

`group` 可为 `intrinsics`、`intrinsics_check`、`handeye`、`validation`。在同一 YAML 中为不同视点指定用途，就能一次采完四组；有显式 `group` 时优先使用它。也可分轮切换视点文件/默认用途，所有数据保存在同一个采集节点会话下。

当前 `image_capture/config/viewpoints.yaml` 只有 6 个视点，可先验证自动流程。正式标定需要补充具有不同倾角、距离及画面覆盖的视点；仅重复这 6 个位置不能增加有效的几何激励。建议内参 20–30 张、内参检查 3–5 张、手眼 20–25 个姿态、独立验证 5–10 个姿态。

此处仍是与 `image_capture` 相同的直接关节轨迹接口，**没有路径碰撞规划**。使用已确认的视点与连接路径，标定期间只让一个运动程序控制机械臂。手眼及验证组固定标定板，采集期间保持相机安装、图像配置和活动 TCP 定义一致。

## 2. 启动自动模式

先启动现有机器人驱动

~~~bash
ros2 launch sn_bringup full_system.launch.py
~~~

本包启动相机和标定节点，`auto_start` 服务才会触发运动。

```bash
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
colcon build --packages-select sn_calibration --symlink-install
source install/setup.bash

ros2 launch sn_calibration calibration.launch.py \
  config:=/home/nanjun/sn_ws/src/sn_calibration/config/calibration.yaml \
  auto_config:=/home/nanjun/sn_ws/src/sn_calibration/config/automatic.yaml \
  automatic:=true \
  viewpoints_file:=/home/nanjun/sn_ws/src/sn_calibration/config/viewpoints.yaml \
  start_camera:=false show_preview:=true
```

已有 camera1 时将 `start_camera` 改为 `false`。`automatic:=false` 或省略该参数，仍使用原手动标定模式。

另一个终端：

```bash
source /opt/ros/humble/setup.bash
source /home/nanjun/sn_ws/install/setup.bash

# 查看状态（持续运行在单独终端）
ros2 topic echo /sn_calibration/auto_status
```

开始、停止：

```bash
# 启动一轮；接下来会实际移动机械臂
ros2 service call /sn_calibration/auto_start std_srvs/srv/Trigger '{}'

# 中止本轮运动和待采集请求
ros2 service call /sn_calibration/auto_stop std_srvs/srv/Trigger '{}'
```

运行中手动拍照请求会被拒绝，`cancel_capture` 也会中止自动任务。状态 `COMPLETED` 表示所有视点已保存；`FAILED`/`CANCELED` 表示本轮终止；`FAULT` 表示停止或动作终态尚未确认。自动模式期间，预览的 i/c/h/v 手动采集键不会插入额外样本。

## 3. 分轮采四类数据

如果 YAML 没有逐点 `group`，可在上一轮 `COMPLETED` 后修改默认用途和文件，再启动下一轮：

```bash
ros2 param set /sn_calibration_capture capture_group intrinsics
ros2 param set /sn_calibration_capture viewpoints_file /home/nanjun/sn_ws/intrinsics_viewpoints.yaml
ros2 service call /sn_calibration/auto_start std_srvs/srv/Trigger '{}'

# 完成后，再切换成检查组或手眼组，使用实际准备好的对应视点文件
ros2 param set /sn_calibration_capture capture_group handeye
ros2 param set /sn_calibration_capture viewpoints_file /home/nanjun/sn_ws/handeye_viewpoints.yaml
ros2 service call /sn_calibration/auto_start std_srvs/srv/Trigger '{}'
```

运行时会锁定这两个参数，避免中途换计划。每轮开始重新读取文件，所以补充视点后可在同一会话再次采集。修改相机、棋盘格或 TCP 参数仍需重启节点，新建会话。

## 4. 数据与后处理

样本沿用原格式，额外保存 `automation`：本轮编号、视点索引、视点名称、目标关节角及数据用途。`auto_runs/<run_id>.jsonl` 记录完整计划、速度预算、动作时长、状态和保存的 sample_id；机器人记录仍是实际反馈，不用目标角度替代。

采集后在 MATLAB 中执行一个入口：

```matlab
addpath('/home/nanjun/sn_ws/src/sn_calibration/matlab');
root = '/home/nanjun/sn_ws/calibration_data/实际会话目录';
[intrinsicDir,handeyeDir] = sn_calibrate_all(root);
```

该入口全程自动检测角点并求解，不再逐图询问。不要求四组齐全：只有 handeye 数据时复用其图像估计内参，直接求解手眼，并自动在手眼结果目录的 ros/ 下导出 YAML。独立验证组可选；存在时保持留出。已有人工审核的角点方向或排除记录仍会被尊重。

## 5. 本次验证

- sn_calibration 独立包构建、系统依赖和安装后启动参数检查通过。
- 隔离域 Python/ROS 测试共 33 项通过，含自动内参组/手眼组采集、动作失败、拍照失败、运动中取消及目标接受前取消。
- MATLAB 的 sn_calibrate_all 已使用已知参数合成数据跑通；原点审核复用该合成数据的已审核对应点。
- 未连接实机执行运动。实际棋盘格可见性、视点间路径和标定精度需要用现场数据确认。

五次样条字段对应关系参考 [ROS 2 Humble 轨迹插值说明](https://control.ros.org/humble/doc/ros2_controllers/joint_trajectory_controller/doc/trajectory.html)。





Origin:

![image-20261111173438566](/home/nanjun/.config/Typora/typora-user-images/image-20261111173438566.png)

![image-20261111223945751](/home/nanjun/.config/Typora/typora-user-images/image-20261111223945751.png)
