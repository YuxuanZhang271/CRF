import numpy as np
import cv2
import matplotlib.pyplot as plt

def print_env_info(env):
    """打印仿真信息"""
    cam_pose = env.get_camera_pose()

    # 仿真参数
    print("="*70)
    print("仿真参数")
    print("-"*70)
    print(f"  重力加速度 (g): ({env.mj_model.opt.gravity[0]:.1f}, {env.mj_model.opt.gravity[1]:.1f}, {env.mj_model.opt.gravity[2]:.1f}) m/s²")
    print(f"  机器人自由度 (DOF): {env.mj_model.njnt}")
    print(f"  相机分辨率: {env.render_width} x {env.render_height}")
    print(f"  相机视场角 (fovy): {env.fovy:.1f} °")
    print(f"  仿真步长: {env.mj_model.opt.timestep} 秒")

    # 相机信息
    print("\n" + "-"*70)
    print("相机信息")
    print("-"*70)
    cam_xyz = cam_pose.t.ravel()
    cam_rpy = np.degrees(cam_pose.rpy()).ravel()
    print("  内参矩阵:")
    print(f"    {env.camera_matrix.round(2)[0]}")
    print(f"    {env.camera_matrix.round(2)[1]}")
    print(f"    {env.camera_matrix.round(2)[2]}")
    print(f"  位置 (x, y, z): ({cam_xyz[0]:.3f}, {cam_xyz[1]:.3f}, {cam_xyz[2]:.3f}) m")
    print(f"  姿态 (r, p, y): ({cam_rpy[0]:.1f}, {cam_rpy[1]:.1f}, {cam_rpy[2]:.1f}) °")
    print("-"*70)
    print("="*70 + "\n")

def draw_camera(rgb, depth, is_save):
    if rgb is not None and depth is not None:
        h, w = rgb.shape[:2]
        combined_img = np.zeros((h, 2*w, 3), dtype=np.uint8)
        combined_img[:, :w, :] = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        depth = cv2.resize(depth, (w, h))
        depth_norm = (depth - depth.min()) / (depth.max() - depth.min() + 1e-6)
        combined_img[:, w:, :] = cv2.applyColorMap(depth_norm.astype(np.uint8), cv2.COLORMAP_JET)

        cv2.imshow("UR5e RGB + Depth", combined_img)
        cv2.waitKey(1)

    elif rgb is not None and depth is  None:

        cv2.imshow("UR5e RGB", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
        cv2.waitKey(1)

    if rgb is not None and is_save:
        cv2.imwrite("rgb.png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
        print("保存图片成功")

def plot_error_and_increment(errors, increments):
    """绘制误差曲线和增量曲线"""

    plt.figure(figsize=(14, 6))
    
    # 误差曲线
    plt.subplot(1, 2, 1)
    plt.plot(errors, color='red', lw=2)  # 使用较粗的红色线条
    plt.title('Error Norm over Time', fontsize=16)
    plt.xlabel('Time step', fontsize=12)
    plt.ylabel('Error Norm (px or mm)', fontsize=12)
    plt.grid(True)
    plt.tight_layout(pad=3.0)

    # 增量曲线
    plt.subplot(1, 2, 2)
    increments = np.array(increments)
    plt.plot(increments[:, 0], label='X Increment', color='r', lw=2)
    plt.plot(increments[:, 1], label='Y Increment', color='g', lw=2)
    plt.plot(increments[:, 2], label='Z Increment', color='b', lw=2)
    
    plt.title('XYZ Increment over Time', fontsize=16)
    plt.xlabel('Time step', fontsize=12)
    plt.ylabel('Increment (mm)', fontsize=12)
    plt.grid(True)
    plt.legend(loc='upper right', fontsize=12)
    plt.tight_layout(pad=3.0)

    plt.show()
