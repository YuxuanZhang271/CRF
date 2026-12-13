# UR5e + RealSense 眼在手外标定

本包沿用 `sn_calibration` 的 ROS 2 采集、MATLAB 内参/外参求解和 YAML 导出流程，场景改为：**相机固定在机器人外部，棋盘格刚性固定在机器人末端并随其运动**。原眼在手上入口继续保留。

采集、停稳窗口、真实反馈解析、文件原子提交和自动动作取消逻辑共用原包；本包提供独立启动、配置、服务命名空间和数据根目录。两种模式写入会话信息，求解及导出时检查模式，避免把移动相机公式用于固定相机数据。

自动采集说明见 [AUTOMATIC_CALIBRATION.md](AUTOMATIC_CALIBRATION.md)。

## 1. 坐标关系与输出

所有变换采用列向量，`T_ab` 将 b 中坐标转换到 a，平移单位为米：

```text
b = UR 控制器原生 base
g = 示教器当前活动 TCP（不默认等于 URDF 的 tcp）
c = camera1_color_optical_frame
t = 刚性固定在末端的棋盘格

T_bg(i)：活动 TCP → UR Base，由 actual_TCP_pose 提供
T_ct(i)：棋盘格 → 彩色光学坐标系，由图像角点和内参求得
T_bc：彩色光学坐标系 → UR Base，待求固定相机外参
T_gt：棋盘格 → 活动 TCP，未知但在所有样本间应固定

T_bc × T_ct(i) = T_bg(i) × T_gt
```

MATLAB 使用 `estimateCameraRobotTransform(...,"stationary-camera")` 求 `T_bc`。拟合及独立验证检查 `inverse(T_bg(i)) × T_bc × T_ct(i)` 是否为相同的 `T_gt`，而不是要求棋盘格在 Base 中固定。板与 TCP 的偏移不需要预先测量，但采集期间不能松动或重新夹持。

导出的 `ros_mount` 为：

```text
T_base_camera_link = T_bc × inverse(T_camera_link_color_optical)
```

父坐标系是 **`base`**，不是 `tool0`、`base_link` 或 `world`。若需要世界坐标，继续组合工程已有的 `world → base` TF，不能给结果简单改父帧名称。

## 2. 构建与配置

```bash
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
colcon build --symlink-install --packages-select sn_calibration sn_calibration_eye_to_hand
source install/setup.bash
cp src/sn_calibration_eye_to_hand/config/calibration.yaml eye_to_hand_local.yaml
```

修改 `eye_to_hand_local.yaml`，参数保留在以下节点键中：

```yaml
sn_calibration_eye_to_hand_capture:
  ros__parameters:
    calibration_mode: eye_to_hand
    service_namespace: /sn_calibration_eye_to_hand
    output_root: calibration_data_eye_to_hand
    expected_serial: '254622071983'
    board_rows: 9                  # 实际方格行数，不是内角点数
    board_cols: 12                 # 实际方格列数
    square_size_m: 0.0             # 改为实测方格边长，例如 25 mm 才填 0.025
    tcp_config_id: ''              # 填示教器当前实际 TCP 名称/版本
    tcp_offset_m_rotvec_rad: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    tcp_definition_confirmed: false # 抄录并核对 TCP 后改 true
    board_mount_confirmed: false   # 确认板与末端刚性连接、相机固定后改 true
```

TCP 偏置后三项是旋转向量弧度，不是 RPY。默认零向量只是占位，不能凭默认值判断示教器实际 TCP。未填写实测板尺寸不能采集；手眼/验证采集还要求确认活动 TCP 和板安装关系。

camera1 默认使用序列号 `254622071983`。若更换设备，配置的 `expected_serial` 和启动参数 `camera_serial:=_实际序列号` 均要更新。图像分辨率、内参或 TCP 配置改变后重启并建立新会话。

## 3. 启动手动采集

先按现有方式运行 UR 驱动，避免同时运行递送或其他运动程序。驱动需要发布 `/dynamic_joint_states` 中的 `tcp_pose` 和六轴位置/速度；本包不使用 MoveIt 目标位姿代替实际反馈。

```bash
# 如果机器人驱动尚未运行
ros2 launch sn_bringup bringup_ur.launch.py \
  package:=sn_description config:=ur5e_1 robot_ip:=169.254.81.250
```

固定在外部的 camera1 不再满足原启动文件中 `tool0 → camera1_link` 的安装关系。移除或禁用该相机旧的挂载 TF；保留 RealSense 驱动发布的相机内部 TF。采集只查询 `camera1_link → camera1_color_optical_frame`，不要求预先知道相机到 Base 的外参。

```bash
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
source install/setup.bash
ros2 launch sn_calibration_eye_to_hand calibration.launch.py \
  config:=/home/nanjun/sn_ws/eye_to_hand_local.yaml \
  start_camera:=true show_preview:=true
```

已有 camera1 在运行时使用 `start_camera:=false`。启动不发送机械臂运动。

若直接运行可执行程序而不使用 launch，需要把节点名映射成 YAML 的键名，才能加载上述配置：

```bash
ros2 run sn_calibration_eye_to_hand capture --ros-args \
  -r __node:=sn_calibration_eye_to_hand_capture \
  --params-file /home/nanjun/sn_ws/eye_to_hand_local.yaml
```

另一个终端先观察状态：

```bash
ros2 topic echo /sn_calibration_eye_to_hand/status
```

用示教器逐步调整末端，使完整棋盘格仍在相机视野中，停稳后逐张请求：

```bash
ros2 service call /sn_calibration_eye_to_hand/capture_handeye std_srvs/srv/Trigger '{}'

# 可选独立验证数据，不参与拟合
ros2 service call /sn_calibration_eye_to_hand/capture_validation std_srvs/srv/Trigger '{}'

# 可选内参及内参检查组
ros2 service call /sn_calibration_eye_to_hand/capture_intrinsics std_srvs/srv/Trigger '{}'
ros2 service call /sn_calibration_eye_to_hand/capture_intrinsics_check std_srvs/srv/Trigger '{}'

ros2 service call /sn_calibration_eye_to_hand/cancel_capture std_srvs/srv/Trigger '{}'
```

服务成功返回 `Queued` 只表示入队，以状态 `SAVED` 为采集成功依据。预览快捷键仍为 i/c/h/v。默认检查曝光前 0.7 s、曝光后 0.15 s 的实际停稳反馈，并保存原始图像、实际位姿、时间、完整反馈窗口和图像校验和。

建议采集 20–25 个手眼姿态，改变距离、画面位置和绕至少两个独立轴的旋转；可另采 5–10 个验证姿态。棋盘格固定在末端，不能在不同样本间重新夹持。相机也不能移动。平面棋盘格要保持一致的角点原点方向；必要时使用原包的 `sn_review_dataset(root)` 检查。

## 4. 数据检查与 MATLAB 求解

每次启动建立独立目录：

```text
calibration_data_eye_to_hand/<session_id>/
  session.json              # calibration_mode=eye_to_hand、设备和配置
  samples/<sample_id>/
    image.png
    record.json             # 含曝光时刻的实际 T_bg 与停稳证据
  results/intrinsics/...
  results/handeye/.../ros/   # camera_info.yaml、handeye.yaml、README.txt
```

```bash
ros2 run sn_calibration_eye_to_hand dataset check \
  /home/nanjun/sn_ws/calibration_data_eye_to_hand/实际会话目录
```

MATLAB 依赖与原包相同：Computer Vision Toolbox、`rigidtform3d` 和 `estimateCameraRobotTransform`，并按 MATLAB 版本安装所需组件。运行：

```matlab
addpath('/home/nanjun/sn_ws/src/sn_calibration/matlab');
root = '/home/nanjun/sn_ws/calibration_data_eye_to_hand/实际会话目录';
[intrinsicDir,handeyeDir,exportDir] = sn_calibrate_eye_to_hand(root);
```

也可直接运行 `sn_calibrate_eye_to_hand`，默认查找工程 `calibration_data_eye_to_hand` 下最新的眼在手外会话。原通用入口 `sn_calibrate_all(root)` 根据会话模式选择求解，专用入口额外拒绝眼在手上数据。

不强制四组齐全：只有 handeye 组时可复用其图像拟合内参；显式 validation 组保持留出。无验证组时报告拟合一致性，并标明 `validation.available=false`。一致性反映固定安装关系是否自洽，不能当作绝对定位精度。

## 5. 导出与 TF 接入

求解后自动导出，也可单独导出已有结果：

```bash
ros2 run sn_calibration_eye_to_hand dataset export \
  /home/nanjun/sn_ws/calibration_data_eye_to_hand/实际会话目录 \
  --intrinsics /实际路径/intrinsics.json \
  --handeye /实际路径/handeye.json \
  --output /home/nanjun/sn_ws/calibration_exports/eye_to_hand_01
```

`handeye.yaml` 保存明确方向的 `T_bc`、米制平移、四元数、设备与会话信息，以及可用时的 `base → camera1_link` 挂载变换；不会自动修改应用 TF 或 RealSense 出厂数据。`camera_info.yaml` 转换为 ROS 零起点像素，畸变顺序为 `[k1,k2,p1,p2,k3]`。

先发布诊断子帧：

```bash
ros2 run sn_calibration_eye_to_hand publish_result --ros-args \
  -p result_file:=/实际导出目录/handeye.yaml \
  -p child_frame:=camera1_calibrated_link
```

验证完成后，确保旧 `tool0 → camera1_link` 发布器已禁用，再将 `child_frame` 改为 `camera1_link`。同一子帧只保留一个父帧发布者，RealSense 内部 TF 继续由驱动发布。相机移动或重新安装后，应重新采集外参。

## 6. 离线与隔离测试

不运行硬件的 Python 测试：

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src/sn_calibration \
  python3 -m pytest -q src/sn_calibration/test
```

显式启用假相机、假机器人和假动作服务器的隔离 ROS 测试：

```bash
source /opt/ros/humble/setup.bash
ROS_DOMAIN_ID=207 ROS_LOCALHOST_ONLY=1 ROS_LOG_DIR=/tmp/sn_eth_test \
SN_CALIBRATION_ROS_TEST=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
PYTHONPATH=src/sn_calibration:$PYTHONPATH \
  python3 -m pytest -q src/sn_calibration/test
```

MATLAB 合成图像/位姿测试（输出目录须为新的空目录）：

```matlab
addpath('/home/nanjun/sn_ws/src/sn_calibration/matlab');
sn_selftest(tempname, false, 'eye_to_hand'); % 含独立验证组
sn_selftest(tempname, true, 'eye_to_hand');  % 仅 handeye 组
```

本次验证：两个包构建通过；60 项 Python/隔离 ROS 测试通过；MATLAB R2026b 中两种安装模式的已知外参恢复、独立验证、仅手眼组求解及 ROS 导出通过。测试不连接实机，真实精度仍需实拍数据评估。

变换方向依据：[MATLAB estimateCameraRobotTransform](https://www.mathworks.com/help/vision/ref/estimatecamerarobottransform.html)。
