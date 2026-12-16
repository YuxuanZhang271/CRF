import os
import sys
import time
import numpy as np
from spatialmath import SE3, SO3
import cv2
import matplotlib.pyplot as plt

from env.ur5_with_camera_env import UR5CameraEnv
from algorithm.board_detect.aruco_detect import ArucoDetector
from algorithm.visual_servo.PBVS import PBVSController, fix_rotation_matrix
# from algorithm.kin.kin import Kin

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
    pbvs_controller = PBVSController(
                        kp = 0.5,
                        max_translation_step = 0.02,  # 2cm
                        max_rotation_step = np.deg2rad(5), # 5度
                        position_error_threshold = 0.001,  # 1mm
                        rotation_error_threshold = np.deg2rad(0.5))  # 0.5度
    # kin = Kin()
    time.sleep(2)

    # 仿真参数
    step_count = 0
    max_steps = 5000

    # 存储误差和运动数据
    errors = []
    increments = []

    # 机械臂到达预定姿态
    print("机械臂到达预定姿态...")
    ready_pose = SE3(0.5, 0.0, 0.4) * SE3.Rx(np.pi + 0.2) * SE3.Rz(0.5)
    target_q = env.robot.inverse_kinematics(ready_pose,[0.27131643, -1.57012501, -1.79788704, -1.34437692, 1.57079633, -1.2994799])
    for i in range(200):
        env.step(action=target_q)
        time.sleep(model.opt.timestep)
        print(f"Step {i}, Robot EE Pose (mujoco) :\n{env.get_ee_pose()}")
        print(f"Step {i}, Robot EE Pose ( kin  ) :\n{env.robot.forward_kinematics(target_q)}")

    # PBVS流程
    while env.mj_viewer.is_running() and step_count < max_steps:
        step_count += 1

        # 1) 获得图像
        rgb, depth = env.render(use_depth=True)
        # draw_camera(rgb, depth, False)  # 绘制图像

        # 2) 检测Aruco位姿
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        T_cam_aruco = aruco_detector.estimate_pose(bgr, debug=False)
        aruco_detector.draw(bgr, None, T_cam_aruco)  # 绘制检测坐标系
        if T_cam_aruco is None:
            env.step()
            continue

        # 3) PBVS
        # 3.1 设置期望目标位姿
        T_desired_cam_aruco = SE3(0.0, 0.0, 0.3) * SE3.Rz(0.0)

        # 3.2 获得当前机器人位姿
        T_base_ee = env.robot.forward_kinematics(env.get_joint_positions())


        # 3.3 手眼标定矩阵
        T_ee_cam = env.get_ee_pose().inv() * env.get_camera_pose() # 相机外参
        T_fix = SE3.Rx(np.pi)  # mujoco中相机的坐标系与常规相机坐标系定义不一致，需调整
        T_ee_cam = T_ee_cam * T_fix

        # 3.4 获得目标位姿
        T_base_target = T_base_ee * T_ee_cam * T_cam_aruco * T_desired_cam_aruco.inv() * T_ee_cam.inv()
        
        # 3.5 PID 
        status, T_base_ee_des = pbvs_controller.step(T_base_ee, T_base_target)
        increments.append((T_base_ee_des.t - T_base_ee.t) * 1000.0)

        # 4）误差计算与收敛验证
        # 计算当前误差
        error_pose = T_base_ee.inv() * T_base_target
        pos_error = np.linalg.norm(error_pose.t)
        rot_error = SO3(fix_rotation_matrix(error_pose.R)).angvec()[0]
        print(f"Step {step_count:3d}: Position Error = {pos_error * 1000.0:.6f} mm, Rotation Error = {rot_error:.6f} rad ({np.rad2deg(rot_error):.2f}°)")
        errors.append(pos_error)

        if status == pbvs_controller.RESULT_FINISHED:
            print("PBVS converged.")
            print(f"     Position error norm = {pos_error * 1000.0:.3f} mm")
            print(f"     Rotation Error = {rot_error:.6f} rad ({np.rad2deg(rot_error):.2f}°)")
            print(f"     time = {step_count * model.opt.timestep:.2f} 秒")
            plot_error_and_increment(errors, increments)
            break
        elif status == pbvs_controller.RESULT_ERROR_INVALID_INPUT:
            print("\nError occurred!")
            break
        
        # 5）机器人运动
        current_q = env.get_joint_positions()
        target_q = env.robot.inverse_kinematics(
            T_base_ee_des,
            reference_joint_pos=current_q
        )

        if target_q is None or np.any(~np.isfinite(target_q)):
            print("IK failed, skip this step.")
            env.step(action=None)
            continue

        # 6) 执行控制
        # data.qpos[:6] = target_q
        env.step(action=target_q)
        # time.sleep(model.opt.timestep)

    # 关闭仿真环境
    env.close()
    cv2.destroyAllWindows()
