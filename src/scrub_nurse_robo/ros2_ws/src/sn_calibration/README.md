# UR5e + RealSense 眼在手上标定包

固定相机、末端安装棋盘格的 **眼在手外** 场景使用新增的
[`sn_calibration_eye_to_hand`](../sn_calibration_eye_to_hand/README.md) 包。
两者复用采集与数据检查核心，通过冻结的 `calibration_mode` 区分求解模型，
使用独立服务和数据目录。原入口及没有模式字段的历史会话仍按眼在手上处理。

根据工程根目录的 `UR5e_RealSense_MATLAB_标定步骤.md` 实现。ROS 2 Humble 负责采图和保存真实反馈，MATLAB 负责彩色内参与手眼外参求解。该包独立于递送流程，不启动手部/器具检测。默认手动模式只采集反馈；新增自动模式复用 image_capture 的视点 YAML 和轨迹动作接口，显式调用 auto_start 后逐点移动、停稳并采集。

自动移动与采集的启动命令、速度参数、分组视点格式见 [自动标定说明](AUTOMATIC_CALIBRATION.md)。

## 拍完直接标定

已有一批图像和对应实际位姿（例如全部为 handeye 组的 26 张）即可直接运行：

```matlab
addpath('/home/nanjun/sn_ws/src/sn_calibration/matlab');
sn_calibrate_all; % 自动使用工程 calibration_data 下最新的采集会话
```

也可用 `sn_calibrate_all(root)` 指定会话。自动检测完整棋盘格、估计内参、求解手眼外参，并在手眼结果目录的 `ros/` 下导出 `camera_info.yaml` 和 `handeye.yaml`。默认不弹出逐图审核，不要求另外采集内参检查或独立验证组。没有单独内参组时复用已有手眼图像；若已明确采集验证组，仍将其留出、不参与拟合。

`detection/detection.csv` 保存检测失败或尺寸不符等自动跳过原因。原始图像及位姿不改写。结果中的 `fit_consistency` 是拟合数据的固定板一致性；无独立验证数据时 `validation.available=false`。人工审核工具仅在需要检查角点方向时自行使用。


## 一、与现有工程的对应关系

| 接口 | 本包用途 |
|---|---|
| `/camera/camera1/color/image_raw` | 原始彩色帧，保存为无损 PNG |
| `/camera/camera1/color/camera_info` | 冻结分辨率、出厂内参和畸变模型作对照 |
| `/camera/camera1/color/metadata` | 驱动提供时保存原始帧号、曝光/传感器时间等 JSON；不提供时记为缺失 |
| `/camera/camera1/device_info` | 保存设备序列号、固件、USB 信息 |
| `/camera/camera1/get_parameters` | 保存流配置、曝光配置，并监测配置变化 |
| `/dynamic_joint_states` | 读取 `tcp_pose` 的实际位置/四元数及六轴实际速度 |
| 相机内部 `camera1_link → camera1_color_optical_frame` TF | 保存内部几何关系，供结果换算为现有挂载 TF |

当前仓库 UR 驱动的 `hardware_interface.cpp` 将控制器 `actual_TCP_pose` 导出为 `tcp_pose/position.*`、`tcp_pose/orientation.*`。`joint_state_broadcaster` 可通过 `/dynamic_joint_states` 发布它们。**不使用当前工程的 `Robpose`：它来自 MoveIt，而不是控制器原生实际 TCP 记录。** 如果运行中的旧版本驱动未提供这些状态接口，采集会明确等待/报错，不会悄悄用 FK 或目标位姿替代。

坐标统一为列向量、平移单位米：

```text
b = UR 原生 base，不能改写成 world 或 base_link
 g = 示教器当前激活的实际 TCP，逻辑名称默认 ur_active_tcp
 c = camera1_color_optical_frame
 t = 固定棋盘格

T_bg：实际 TCP → UR Base
T_ct：棋盘格 → 彩色光学坐标系
T_gc：彩色光学坐标系 → 实际 TCP（待求）

固定板关系：T_bg(i) × T_gc × T_ct(i) = T_bt
```

**控制器当前 TCP 不一定等于 URDF 的 `tcp`。** 本包将二者分开命名，不把 ROS 里的工具偏置重复乘到 `T_bg` 上。

## 二、先配置，再启动

只构建新包：

```bash
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
colcon build --packages-select sn_calibration --symlink-install
source install/setup.bash

# 创建自己的实验配置，避免修改安装目录中的默认文件
cp src/sn_calibration/config/calibration.yaml calibration_local.yaml
```

编辑 `calibration_local.yaml`，至少填写：

```yaml
board_rows: 7                 # 示例方格行数，按实物修改
board_cols: 10                # 示例方格列数，按实物修改
square_size_m: 0.0            # 必填实测值，例如实际为 25 mm 才填 0.025
board_id: board_01

tcp_config_id: ''             # 填示教器当前激活的 TCP 配置名称/版本
# 必须抄录本次激活 TCP 的真实偏置，下面的零向量只是占位
# 若示教器显示的是欧拉角，先转成旋转向量，不能直接填进来
# [x, y, z, rx, ry, rz]，前三项米，后三项旋转向量弧度
tcp_offset_m_rotvec_rad: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
tcp_definition_confirmed: false # 核对后改 true，才允许手眼/验证采集
```

参数仍需保持在 YAML 的 `sn_calibration_capture: ros__parameters:` 下。板尺寸未知时程序拒绝采集；未确认 TCP 时可采内参，但不能采手眼组。

TCP 定义来自人工抄录，**当前 ROS 驱动没有导出活动 TCP 偏置，本包不能自动核对你是否在示教器中改过 TCP**。采集期间必须固定该配置。若参数要改，重启采集节点并建立新会话。

先用现有机器人启动入口运行驱动，避免运行递送控制：

```bash
# 终端 1；如果驱动已在运行，不要重复启动
source /opt/ros/humble/setup.bash
source /home/nanjun/sn_ws/install/setup.bash
ros2 launch sn_bringup bringup_ur.launch.py \
  package:=sn_description config:=ur5e_1 robot_ip:=169.254.81.250
```

相机尚未启动时：

```bash
# 终端 2：只启动 camera1 彩色流和本包，不启动深度对齐、点云或递送
cd /home/nanjun/sn_ws
source /opt/ros/humble/setup.bash
source install/setup.bash
ros2 launch sn_calibration calibration.launch.py \
  config:=/home/nanjun/sn_ws/calibration_local.yaml \
  start_camera:=true color_profile:=1280x720x30 show_preview:=true
```

已有 camera1 时用 `start_camera:=false`，保持其流配置不变。修改默认相机名时，要同步修改 YAML 话题/光学帧；提供的独立启动入口默认沿用工程的 camera1。

每次启动会在 `output_root` 下建立唯一会话目录；终端打印完整路径。首次成功采集时保存冻结的 `session.json`，之后发现 CameraInfo 或流配置变化会拒绝继续采集。

## 三、采集数据（分组可选）

普通流程直接采一批 handeye 数据即可，下面四组是可选的数据用途。预览快捷键和服务等价。每次只接受一个待处理请求，**服务返回 `Queued` 仅表示请求已入队；以状态里的 `SAVED` 为成功依据**。超时/失败不产生半份样本。

| 分组 | 建议数量 | 快捷键 | 用途 |
|---|---:|---|---|
| intrinsics | 20–30 | i | 内参拟合，覆盖中心、边缘、距离和倾角 |
| intrinsics_check | 至少 3–5 | c | 独立内参检查，不参与拟合 |
| handeye | 20–25 | h | 固定标定板后采集，参与手眼求解 |
| validation | 5–10 | v | 预先留出的独立验证，不参与拟合 |

无窗口时，在第三个终端执行：

```bash
source /opt/ros/humble/setup.bash
source /home/nanjun/sn_ws/install/setup.bash

# 先在另一个终端持续观察状态
ros2 topic echo /sn_calibration/status

# 每次按当前用途执行其中一个，等 SAVED 后再采下一张
ros2 service call /sn_calibration/capture_intrinsics std_srvs/srv/Trigger '{}'
ros2 service call /sn_calibration/capture_intrinsics_check std_srvs/srv/Trigger '{}'
ros2 service call /sn_calibration/capture_handeye std_srvs/srv/Trigger '{}'
ros2 service call /sn_calibration/capture_validation std_srvs/srv/Trigger '{}'

# 取消尚未完成的请求；已保存数据不变
ros2 service call /sn_calibration/cancel_capture std_srvs/srv/Trigger '{}'
```

手眼/验证组的保存条件：

1. 请求之后曝光的新图像，尺寸、光学帧和冻结模型一致，能检测完整棋盘格。
2. 图像曝光前至少 0.7 s 和曝光后 0.15 s 的真实反馈完整，反馈间隔不超过 0.1 s。
3. 检查窗口内六轴实际速度均不超过 0.01 rad/s，TCP 平移漂移不超过 0.5 mm，旋转漂移不超过 0.002 rad。
4. 保存曝光前后实际位姿及整段反馈，不用目标位姿、上一张位姿或固定等待时间替代。

以上停稳阈值可在 YAML 调整。内参组无需机器人反馈，允许移动板。手眼阶段必须固定板，机械臂姿态需绕至少两个不同轴充分旋转。

图像时间是 RealSense 驱动映射的 ROS 时间；机器人记录是 UR 驱动的 ROS 主机时间，不冒充共同硬件时钟。SDK 原始时间/帧号若存在，另外原样保存。停稳采集降低时钟差异影响；这是静态采集流程，不是运动中的硬件同步标定。

## 四、数据文件及完整性检查

```text
calibration_data/<session_id>/
  session.json                       # 冻结设备、图像模型、TCP、棋盘格和采集参数
  samples/<sample_id>/
    image.png                        # 无损原始彩色图
    record.json                      # 同编号的图像信息、实际位姿、时间、停稳证据、校验和
  review/                            # MATLAB 角点审核、排除原因及预览
  results/intrinsics/<run_id>/        # 内参 MAT、JSON、重投影报告
  detection/                          # 自动角点检测缓存和跳过清单
  results/handeye/<run_id>/           # 手眼结果、拟合一致性、可选验证及 ros/ YAML
```

每个样本使用唯一编号，整目录原子提交。不会因删除某张图使位姿列表错位。排除通过审核标志及原因记录，不删除或改写原始图像/记录。

```bash
ros2 run sn_calibration dataset check \
  /home/nanjun/sn_ws/calibration_data/<session_id>
```

该命令检查图像校验和、编号、分辨率、坐标单位和图像/位姿配对，并提示组数与旋转激励情况。它不替代标定精度验证。

## 五、MATLAB 求解

需要 Computer Vision Toolbox、`rigidtform3d` 和 `estimateCameraRobotTransform`。后一函数在 R2025a 引入；R2026b 按官方要求安装 Multi-Sensor Calibration Tools。缺少组件时 MATLAB 会明确报错，本包不自动安装工具箱。

在 MATLAB 中执行一次调用：

```matlab
addpath('/home/nanjun/sn_ws/src/sn_calibration/matlab');
root = '/home/nanjun/sn_ws/calibration_data/<session_id>';
[intrinsicDir,handeyeDir,exportDir] = sn_calibrate_all(root);
```

该入口全程自动检测和求解。若需要人工排查某张图的原点，可单独运行 `sn_review_dataset(root)`：k 接受，f 翻转 180°，x 排除，q 保存退出；已有人工审核结果会被后续自动标定沿用。这是可选工具，不是标定前置步骤。

程序仅使用完整、尺寸一致的棋盘格，保持统一角点轴顺序，自动跳过检测失败项并保存清单。

内参拟合使用零 skew、三个径向畸变系数和两个切向系数，单位米。也可以用 Camera Calibrator 查看原图，但本流程以脚本输出为冻结版本。

手眼脚本对**原始图像角点去畸变一次**，保持主点和图像坐标定义；然后使用无畸变针孔模型调用 `estimateExtrinsics`，避免重复去畸变。求解调用：

```matlab
T_gc = estimateCameraRobotTransform(T_ct, T_bg, "moving-camera");
```

这里 `T_ct`、`T_bg` 实际传入的是 `rigidtform3d` 列表。内参每次拟合生成独立版本号，手眼与该版本绑定，导出时会拒绝混用另一版内参。优先用 handeye 组拟合；只有其他带实际位姿的普通采集组时也可使用。仅用拟合组估计固定板的 Base 参考位姿；存在 validation 组时另外报告：

- 平移偏差 RMS、最大值，单位米（终端另外显示毫米）。
- 旋转角偏差 RMS、最大值，单位度。
- 每样本的去畸变像素域重投影误差。

结果表示**固定板位姿一致性，不代表绝对定位精度**。不会按照验证误差自动删样本或选择参数，也不内置某个通用“合格毫米数”。只要求算法所需的至少三组有效视角/位姿，以及绕两个独立轴的旋转激励；不要求独立验证组。

## 六、导出工程可读文件

`sn_calibrate_all` 已自动导出到 `exportDir`，无需执行额外命令。若要单独重新导出，也可填写已有结果路径：

```bash
ros2 run sn_calibration dataset export \
  /home/nanjun/sn_ws/calibration_data/<session_id> \
  --intrinsics /实际路径/intrinsics.json \
  --handeye /实际路径/handeye.json \
  --output /home/nanjun/sn_ws/calibration_exports/<result_name>
```

输出：

- `camera_info.yaml`：ROS 相机标定文件，畸变顺序为 `[k1,k2,p1,p2,k3]`。MATLAB 像素坐标从 1 开始，导出时主点减 1，转为 ROS/OpenCV 的零起点约定。
- `handeye.yaml`：明确命名的 `T_gc`、米制平移、四元数、会话/设备信息、验证摘要，以及可用时的 `ros_mount`。
- `README.txt`：结果的方向和接入说明。

**不会自动覆盖现有 TF、改写相机出厂参数，或修改递送/深度定位代码。** 新彩色内参不会自动写回 RealSense SDK 的对齐/反投影模型，不能仅加载这个 YAML 就宣称深度链路也完成校准。

当前工程在 `bringup_ur.launch.py` 硬编码了 `tool0 → camera1_link`，而 MATLAB 结果是“光学相机→实际 TCP”。换算关系为：

```text
T_tool0_camera_link = T_tool0_g × T_gc × inverse(T_camera_link_color_optical)
```

`T_tool0_g` 来自你确认的活动 TCP 定义。相机内部 TF 缺失时，仅导出 `T_gc`，不猜测挂载变换。

先用独立的诊断子帧看结果：

```bash
ros2 run sn_calibration publish_result --ros-args \
  -p result_file:=/home/nanjun/sn_ws/calibration_exports/<result_name>/handeye.yaml \
  -p child_frame:=camera1_calibrated_link
```

此时仅出现 `tool0 → camera1_calibrated_link` 轴，不改变原相机链。正式接入前，移除原启动文件中 `static_transform_publisher_1` 对 camera1 的发布，再把上面 `child_frame` 改为 `camera1_link`。同一子帧不能同时保留旧、新两份挂载 TF。这里无需直接把结果发布成 `tcp → camera1_color_optical_frame`，否则会混用 TCP 定义并与 SDK 内部 TF 重复。

本包不重新估计 RealSense 内部深度→彩色外参，也不做深度尺度/精度校准。

## 七、验证范围

离线回归测试命令：

```bash
cd /home/nanjun/sn_ws
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src/sn_calibration \
  /usr/bin/python3 -m pytest -q src/sn_calibration/test
```

测试覆盖实际 TCP 四元数/旋转向量转换、曝光前后停稳窗口、运动/掉反馈拒绝、图像不可错配、文件校验、MATLAB/ROS 像素起点转换及挂载变换方向。合成数据能验证数学与数据流程，不能代替实拍标定。

显式启用隔离的 ROS 集成测试（使用假相机/假反馈，不与默认实机域通信）：

```bash
source /opt/ros/humble/setup.bash
ROS_DOMAIN_ID=207 ROS_LOCALHOST_ONLY=1 \
ROS_LOG_DIR=/tmp/sn_calibration_ros_test SN_CALIBRATION_ROS_TEST=1 \
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src/sn_calibration:$PYTHONPATH \
  /usr/bin/python3 -m pytest -q src/sn_calibration/test
```

MATLAB 中可运行完整求解回归：

```matlab
addpath('/home/nanjun/sn_ws/src/sn_calibration/matlab');
sn_selftest(tempname); % 已知内参/手眼变换生成的合成数据，不连接硬件
```

本次已验证：独立包构建通过，`rosdep check` 依赖通过，Python/ROS 共 33 项测试通过（含自动采集正常、失败及取消流程）；本机 MATLAB R2026b 的合成流程及现有 26 张真实数据自动标定和 MATLAB→ROS 导出均通过。真实精度需要用你采集的棋盘格数据评估。


## 官方参考

- [MATLAB moving-camera 手眼示例](https://www.mathworks.com/help/vision/ug/estimate-pose-of-moving-camera-mounted-on-a-robot.html)
- [estimateCameraRobotTransform：输入和输出变换方向](https://www.mathworks.com/help/vision/ref/estimatecamerarobottransform.html)
- [estimateExtrinsics：去畸变要求](https://www.mathworks.com/help/vision/ref/estimateextrinsics.html)
- [undistortPoints：角点去畸变](https://www.mathworks.com/help/vision/ref/undistortpoints.html)
- [ROS 2 Humble joint_state_broadcaster：完整状态接口](https://control.ros.org/humble/doc/ros2_controllers/joint_state_broadcaster/doc/userdoc.html)
