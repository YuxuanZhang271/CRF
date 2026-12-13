# 眼在手外自动采集

操作顺序与原包相同：启动自动模式 → 查看状态 → 显式 `auto_start` → 移动、实际到位和停稳 → 拍照保存 → 下一视点。场景是固定相机观察末端棋盘格。

## 1. 配置专用视点

先按 [README](README.md) 准备 `eye_to_hand_local.yaml`：填写实测板尺寸、实际 TCP、`tcp_definition_confirmed: true`、`board_mount_confirmed: true`。自动模式同样使用这些检查。

本包不预设运动姿态。`config/viewpoints.yaml` 是空模板；未提供有效文件时 `auto_start` 拒绝运行。眼在手上旧视点不一定让外部相机看见板，也不保证视点间路径合适，不能直接套用。

将现场已经检查过的真实六轴角度填入模板，单位弧度：

```yaml
joint_names:
  - shoulder_pan_joint
  - shoulder_lift_joint
  - elbow_joint
  - wrist_1_joint
  - wrist_2_joint
  - wrist_3_joint
viewpoints: [] # 替换为下面格式的多条记录，不能保留空列表
```

每条视点格式为：

```text
- name: view_01
  joints: [q1, q2, q3, q4, q5, q6]  # 用实际弧度数值替换 q1...q6
  move_seconds: 5.0
  dwell_seconds: 1.0
  group: handeye
```

`group` 可为 `intrinsics`、`intrinsics_check`、`handeye`、`validation`；省略时使用 `capture_group`。固定板与活动 TCP 的关系和固定相机安装在整个会话中保持不变。

自动动作通过 `/scaled_joint_trajectory_controller/follow_joint_trajectory`，没有路径碰撞规划。只使用已检查的视点及连接路径，运行期间不让其他运动节点同时控制机械臂。

## 2. 启动及运行

机器人驱动已经运行后：

```bash
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
source install/setup.bash
ros2 launch sn_calibration_eye_to_hand calibration.launch.py \
  config:=/home/nanjun/sn_ws/eye_to_hand_local.yaml \
  auto_config:=/home/nanjun/sn_ws/src/sn_calibration_eye_to_hand/config/automatic.yaml \
  automatic:=true \
  viewpoints_file:=/home/nanjun/sn_ws/eye_to_hand_viewpoints.yaml \
  start_camera:=false show_preview:=true
```

若 camera1 尚未运行，使用 `start_camera:=true`。默认相机序列号为 `_254622071983`。启动自动节点本身不会运动，必须调用启动服务。

```bash
# 在单独终端持续观察
ros2 topic echo /sn_calibration_eye_to_hand/auto_status

# 开始一轮，随后会实际移动机械臂
ros2 service call /sn_calibration_eye_to_hand/auto_start std_srvs/srv/Trigger '{}'

# 停止；以终态确认停止完成
ros2 service call /sn_calibration_eye_to_hand/auto_stop std_srvs/srv/Trigger '{}'
```

`COMPLETED` 表示全部视点保存完毕，机械臂保持最后姿态。动作失败、实际反馈过期、棋盘格不可见导致采集超时等会终止本轮。`auto_stop` 会请求取消并等待动作终态和实际停稳；`FAULT` 表示停止尚未确认，不允许开始新一轮。

默认速度预算 0.15 rad/s，加速度预算 0.3 rad/s²，规划使用 80%；`move_seconds` 是最短时长，较大关节位移会自动延长。控制器配置检查与原包相同：`open_loop_control=true`、`interpolation_method=splines`、`set_last_command_interface_value_as_state_on_activation=false`。

## 3. 分轮采集与求解

上一轮完成或取消后可修改默认组和文件：

```bash
ros2 param set /sn_calibration_eye_to_hand_capture capture_group validation
ros2 param set /sn_calibration_eye_to_hand_capture viewpoints_file /home/nanjun/sn_ws/eye_to_hand_validation.yaml
ros2 service call /sn_calibration_eye_to_hand/auto_start std_srvs/srv/Trigger '{}'
```

修改相机、板或 TCP 定义需要重启节点、新建会话；运行过程中不能修改当前运动计划。采集节点保存 `automation` 信息与 `auto_runs/<run_id>.jsonl`，机器人记录始终使用实际反馈。

采完在 MATLAB 中运行：

```matlab
addpath('/home/nanjun/sn_ws/src/sn_calibration/matlab');
root = '/home/nanjun/sn_ws/calibration_data_eye_to_hand/实际会话目录';
[intrinsicDir,handeyeDir,exportDir] = sn_calibrate_eye_to_hand(root);
```

内参、角点审核、独立验证、导出和 TF 接入详见 README。输出是固定 `base → camera1_link` 安装关系，不再是 `tool0 → camera1_link`。
