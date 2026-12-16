import os
import sys
import time
import numpy as np
from spatialmath import SE3, SO3
import cv2
import matplotlib.pyplot as plt

from env.ur5_with_camera_env import UR5CameraEnv
from algorithm.board_detect.aruco_detect import ArucoDetector
from algorithm.visual_servo.IBVS import IBVSController


from utils import print_env_info, plot_error_and_increment, draw_camera


if __name__ == "__main__":
    # 加载XML路径
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    xml_path = os.path.abspath(os.path.join(scripts_dir, "../resources/robot/universal_robots_ur5e/scene_ur5e_with_camera.xml"))
    if not os.path.exists(xml_path):
        print(f"XML未找到: {xml_path}")
        sys.exit(1)

    # 环境初始化
    print(f"加载模型: {xml_path}")
    env = UR5CameraEnv(xml_filename=xml_path, render_width=720, render_height=720)
    env.reset()
    model, data = env.get_mujoco_model(), env.get_mujoco_data()
    print_env_info(env)

    # 算法初始化
    aruco_detector = ArucoDetector(env.render_width, env.render_height)
    aruco_detector.set_camera_params(env.camera_matrix)
    ibvs_controller = IBVSController(desired_corners = aruco_detector.get_desired_corners(),
                                     camera_matrix = env.camera_matrix,
                                     lambda_= 50,
                                     dt = model.opt.timestep,
                                     error_tolerance = 1.0)
    time.sleep(2)

    # 仿真参数
    step_count = 0
    max_steps = 5000

    # 存储误差和机械臂运动数据
    errors = []
    increments = []

    # 机械臂到达预定姿态
    print("机械臂到达预定姿态...")
    ready_pose = SE3(0.5, 0.0, 0.4) * SE3.Rx(np.pi + 0.2) * SE3.Ry(0.0) * SE3.Rz(0.5)

    target_q = env.robot.inverse_kinematics(ready_pose,[0.27131643, -1.57012501, -1.79788704, -1.34437692, 1.57079633, -1.2994799])
    for i in range(200):
        env.step(action=target_q)
        time.sleep(model.opt.timestep)
        print(f"Step {i}, Robot EE Pose (mujoco) :\n{env.get_ee_pose()}")
        print(f"Step {i}, Robot EE Pose ( kin  ) :\n{env.robot.forward_kinematics(target_q)}")


    # IBVS流程
    while env.mj_viewer.is_running() and step_count < max_steps:
        step_count += 1

        # 1) 获得图像
        rgb, depth = env.render(use_depth=True)
        # draw_camera(rgb, depth, False)  # 绘制图像

        # 2) 检测Aruco角点
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        aruco_corners = aruco_detector.detect(bgr)
        aruco_detector.draw(bgr, aruco_corners)  # 绘制检测角点
        if aruco_corners is None:
            env.step()
            continue

        # 3) IBVS 计算相机位姿增量
        corners_int = aruco_corners.astype(np.int32)
        corners_depth = depth[corners_int[:, 1], corners_int[:, 0]]
        # print("Extracted corners_depth:", corners_depth)
        T_cam_inc_mujoco, error = ibvs_controller.step(
            current_corners = aruco_corners,
            depths = corners_depth,  # 支持深度估计
            use_damped_ls = False,
            damping = 0.1
        )

        # 4）误差计算与收敛验证
        err_norm = np.linalg.norm(error)
        errors.append(err_norm)
        print(f"[{step_count:05d}] err_norm = {err_norm:.3f} px")
        if err_norm < ibvs_controller.error_tolerance:
            print("IBVS converged.")
            print(f"     error norm = {err_norm:.3f} px")
            print(f"     time = {step_count * model.opt.timestep:.2f} 秒")
            plot_error_and_increment(errors, increments)
            break
        
        # 5）机器人运动
        # 5.1 获得手眼标定矩阵
        T_ee_cam = env.get_ee_pose().inv() * env.get_camera_pose() # 相机外参
        T_fix = SE3.Rx(np.pi)  # mujoco中相机的坐标系与常规相机坐标系定义不一致，需调整
        T_ee_cam = T_ee_cam * T_fix

        # 5.2 获得机器人当前位姿
        # 注明：不应该从仿真环境中获得，因为真实的机器人DH我们不知道，所以应该用FK计算
        T_base_ee = env.robot.forward_kinematics(env.get_joint_positions())
        # T_base_ee = env.robot.forward_kinematics(env.get_joint_positions())
        # print(f"T_base_ee(  FK  ) = {T_base_ee}")
        # print(f"T_base_ee(mujoco) = {env.get_ee_pose()}")

        # 5.3 获得期望的末端位姿
        # 期望末端位姿：T_base_ee_des = T_base_ee * T_ee_cam * T_cam_inc * T_ee_cam.inv()
        T_ee_inc = T_ee_cam * T_cam_inc_mujoco * T_ee_cam.inv()
        T_base_ee_des = T_base_ee * T_ee_inc
        print(f"T_ee_inc = {T_ee_inc}")
        increments.append(T_ee_inc.t * 1000.0)  # m -> mm

        # 5.4 逆运动学
        current_q = env.get_joint_positions()

        target_q = env.robot.inverse_kinematics(
            T_base_ee_des,
            reference_joint_pos=current_q
        )

        if target_q is None or np.any(~np.isfinite(target_q)):
            print("IK failed, skip this step.")
            env.step(action=None)
            continue

        # 5.5 关节限幅
        max_dq = np.deg2rad(5.0)
        dq = target_q - current_q
        dq = np.clip(dq, -max_dq, max_dq)
        target_q = current_q + dq

        # 6) 执行控制
        # data.qpos[:6] = target_q
        env.step(action=target_q)
        # time.sleep(model.opt.timestep)

    # 关闭仿真环境
    env.close()
    cv2.destroyAllWindows()
