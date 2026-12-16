# full_system 卡顿现场检查（2026-11-13）

## 结论

本次没有发现 CPU、内存或显存耗尽。结合“RViz 正常，但鼠标及各处键盘输入延迟”的实际现象，优先怀疑 **USB 3 相机与 Logitech 无线键鼠接收器相邻造成的输入链路干扰**。这是有现场证据支持的判断，仍需移动接收器或换有线键鼠做对照确认；不能仅凭协议错误日志认定射频干扰已经被证实。

## 实际运行与数据

执行两轮限时 `full_system` 启动。为避免自动夹爪复位及语音触发，均设置 `start_arduino:=false start_mic:=false start_llm:=false`；没有发送机械臂运动、追踪或夹爪动作命令。测试结束后，本次启动的 ROS、相机和 RViz 进程均已退出。

第一轮 RViz 被测试环境继承的 VS Code Snap 库路径干扰，出现 `libpthread.so.0 ... GLIBC_PRIVATE` 并退出；因此该轮不用于评价 RViz 负载。清理**本次子进程环境**后第二轮 RViz 正常启动，使用 OpenGL 4.6，测量结果如下：

| 项目 | 开启两个检测预览 | 关闭两个检测预览 |
|---|---:|---:|
| 全机 CPU 平均占用 | 7.38% | 7.16% |
| 全机 CPU 采样峰值 | 14.1% | 8.9% |
| 内存最大用量 | 14.53 GiB | 14.22 GiB |
| Swap 使用量 | 0 | 0 |
| RViz CPU 平均占用，单核口径 | 43.97% | 45.04% |
| 手部检测 CPU 平均占用，单核口径 | 53.25% | 38.79% |
| Xorg CPU 平均占用，单核口径 | 6.95% | 2.93% |

主机有 32 个逻辑 CPU、约 62 GiB 内存、RTX 4090。表中进程 CPU 与全机 CPU 口径不同，例如 RViz 45% 只代表约 0.45 个逻辑核。关闭预览能降低绘制负担，但这轮数据不支持“算力被占满导致整个桌面失去响应”的结论。

手部模型平均推理 13.8 ms、最大 32.4 ms；检测节点实际收到彩色图约 4.5–23 Hz、深度图约 17.5–28 Hz，仍有输入波动。当前为彩色 1280×720×30、深度 640×480×30，点云和整图深度对齐均关闭，彩色自动曝光优先级为 false。本次没有识别到有效右手，部分掌心配准没有执行，因此没有验证“手实际参与追踪时”的负载。

## 键鼠与相机连接证据

当前 USB 拓扑：

```text
主机 xHCI，物理端口 9 → Asmedia ASM107x Hub
  USB 3 分支 2-9，5000M
    ├─ 2-9.2：RealSense D435
    └─ 2-9.4：RealSense D435（camera1）
  USB 2 分支 1-9，480M
    └─ 1-9.3：Logitech USB Receiver
         ├─ Logitech Wireless Keyboard PID:4023
         └─ Logitech Wireless Mouse
```

USB 2 与 USB 3 显示在不同总线上，但此处是同一 Asmedia Hub 的两个分支。相机仅启动 camera1，第二台相机在物理上连接着。

内核反复记录：

```text
logitech-hidpp-device ... hidpp_root_get_protocol_version:
received protocol error 0x08
```

20:28–20:41 的日志中共 57 条。逐分钟计数在 20:28–20:32、20:36–20:39 出现，与最近的 full_system 运行时段相符；20:33–20:35 没有此错误记录。这个时间相关性支持优先检查输入链路，但不是射频干扰的独立测量。

USB 3 设备、接口或线缆可能干扰 2.4 GHz 无线接收器，造成鼠标与键盘输入异常。Logitech 官方建议将接收器远离 USB 3 设备，并用延长线靠近键鼠。[Logitech 官方说明](https://support.logi.com/hc/en-in/articles/360023414273-Wireless-product-not-working-properly-when-also-using-a-USB-3-0-device)、[USB-IF／Intel 白皮书](https://www.usb.org/sites/default/files/327216.pdf)。

## 优先处理顺序

1. 将 Logitech 接收器从相机所在 Hub 拔出，插到主机独立 USB 2.0 口；用 USB 延长线把接收器放到键鼠附近，远离相机线缆、USB 3 接口和 Hub。
2. 保持原相机分辨率运行对照，观察鼠标移动与键盘输入是否恢复；也可直接用有线键鼠对照。这比先降低视觉分辨率更能验证原因。
3. 相机优先直连主机 USB 3 接口，避免与键鼠接收器挤在同一 Hub。保留 `pointcloud:=false align_depth:=false`，需要进一步减轻显示负担时使用 `show_preview:=false`。

```bash
# 对照测试时查看键鼠及 USB 错误
journalctl -kf | grep --line-buffered -Ei 'hidpp|logitech|usb.*(disconnect|reset|error)'

# 检查移动接收器后的 USB 拓扑
lsusb -t
```

## 另一个独立的启动错误

当前源码和安装副本 `sn_control_node_mag.py` 第 647 行均为：

```python
joints.joint3 = 96.0s
```

`96.0s` 是非法 Python 数值，应为 `96.0`。两轮测试中控制节点都因 `SyntaxError: invalid decimal literal` 退出，尚未进入 PBVS 或执行运动。这与键鼠延迟是两个问题；本次仅诊断，没有修改该关节值或其他运动代码。

最近相机运行日志还记录过 `Depth stream start failure`，输入频率波动需要与键鼠干扰分开处理。20:38:10 和 20:38:22 的内核日志记录了两台相机的断开、随后重新枚举；本次测试脚本没有主动重置或断开 USB，不能仅据此判定线缆故障。

## 原始记录

- 第二轮统计：[summary.json](/tmp/sn_full_system_diag_20261113_clean/summary.json)
- 第二轮控制台：[launch_console.log](/tmp/sn_full_system_diag_20261113_clean/launch_console.log)
- 相机参数：[camera_parameters.json](/tmp/sn_full_system_diag_20261113_clean/camera_parameters.json)
- 内核日志：[kernel_since_20261113_2020.log](/tmp/sn_full_system_diag_20261113_clean/kernel_since_20261113_2020.log)
- 两轮采样目录：`/tmp/sn_full_system_diag_20261113`、`/tmp/sn_full_system_diag_20261113_clean`。临时目录可能在重启或系统清理后消失。
