import numpy as np
from typing import Tuple, Optional
from spatialmath import SE3, SO3, UnitQuaternion


def fix_rotation_matrix(R: np.ndarray) -> np.ndarray:
    """
    修正旋转矩阵使其满足SO(3)约束
    
    Args:
        R: 3x3 旋转矩阵(可能因浮点误差不正交)
        
    Returns:
        修正后的正交旋转矩阵(det=+1)
    """
    # 使用SVD分解进行正交化
    U, _, Vh = np.linalg.svd(R)
    R_fixed = U @ Vh
    
    # 确保行列式为+1(修正反射)
    if np.linalg.det(R_fixed) < 0:
        U[:, -1] *= -1
        R_fixed = U @ Vh
    
    return R_fixed


class PBVSController:
    """
    基于位置的视觉伺服控制器
    """

    # 定义状态常量
    RESULT_WORKING = 0
    RESULT_FINISHED = 1
    RESULT_ERROR_INVALID_INPUT = -1

    def __init__(
        self,
        kp: float = 0.1,  # 比例增益
        max_translation_step: float = 0.05,  # 单步最大平移量 (米)
        max_rotation_step: float = 0.1,      # 单步最大旋转角 (弧度)
        workspace_min: np.ndarray = np.array([0.01, -1.0, -1.0]), # 工作空间下限 [x, y, z]
        workspace_max: np.ndarray = np.array([1.0, 1.0, 1.0]),    # 工作空间上限 [x, y, z]
        position_error_threshold: float = 0.001, # 位置收敛阈值 (米)
        rotation_error_threshold: float = 0.01,  # 旋转收敛阈值 (弧度)
    ):
        self.kp = float(kp)
        self.max_translation_step = float(max_translation_step)
        self.max_rotation_step = float(max_rotation_step)
        self.workspace_min = np.array(workspace_min)
        self.workspace_max = np.array(workspace_max)
        self.position_error_threshold = float(position_error_threshold)
        self.rotation_error_threshold = float(rotation_error_threshold)
        self.counter = 0
        

    def _interp(self, current: SE3, target: SE3, s_position: float, s_orientation: float) -> SE3:
        """
        在当前姿态和目标姿态之间进行插值。
        平移使用线性插值，旋转使用SO3插值。
        """
        # 1. 平移插值
        out_translation = (1 - s_position) * current.t + s_position * target.t

        # 2. 旋转插值
        R_current = SO3(fix_rotation_matrix(current.R))
        R_target = SO3(fix_rotation_matrix(target.R))
        out_R = R_current.interp(R_target, s_orientation)

        # 3. 组合结果
        return SE3.Rt(out_R, out_translation, False)

    def _interp1(self, end: SE3, s_position: float, s_orientation: float) -> SE3:
        """
        从单位姿态 (Identity) 插值到结束姿态。
        """
        start = SE3() # 默认为单位矩阵 (Identity)
        return self._interp(start, end, s_position, s_orientation)

    def _pid_controller(self, current_pose: SE3, desired_pose: SE3) -> SE3:
        """
        计算位姿增量
        """
        # 计算当前坐标系下的误差姿态 T_err = T_curr^-1 * T_des
        error_pose = current_pose.inv() * desired_pose
        error_pose.R = fix_rotation_matrix(error_pose.R)

        
        # 平移误差模长
        position_error_magnitude = np.linalg.norm(error_pose.t)
        # 旋转误差模长：安全地计算角度差
        rotation_error_magnitude = SO3(error_pose.R).angvec()[0]

        # 4. 计算增益和限幅
        kp_position = self.kp
        kp_orientation = self.kp

        # 避免除以零的微小量
        EPS = 1e-9
        if position_error_magnitude > EPS:
            if position_error_magnitude * self.kp > self.max_translation_step:
                kp_position = self.max_translation_step / position_error_magnitude
        else:
            kp_position = 0.0

        if rotation_error_magnitude > EPS:
            if rotation_error_magnitude * self.kp > self.max_rotation_step:
                # print(f"[PIDController] 旋转步长超过最大限制，已缩小增益")
                kp_orientation = self.max_rotation_step / rotation_error_magnitude
        else:
            kp_orientation = 0.0

        # 5. 计算增量姿态
        pose_incr = self._interp1(error_pose, kp_position, kp_orientation)

        return pose_incr


    def step(self, current_pose: SE3, target_pose: SE3) -> Tuple[int, SE3]:
        """
        执行一步视觉伺服控制循环

        Args:
            current_pose: 当前机器人末端位姿 (SE3)
            target_pose: 期望的目标位姿 (SE3)

        Returns:
            Tuple[int, SE3]: (状态码, 计算出的下一时刻位姿)
            状态码: 0 (WORKING), 1 (FINISHED), -1 (ERROR)
        """
        self.counter += 1

        # 1. 检查非法输入 (NaN 或 Inf)
        if not np.all(np.isfinite(current_pose.A)) or not np.all(np.isfinite(target_pose.A)):
            print("[PIDController] 非法输入：存在 NaN 或 Inf，跳过本次计算。")
            return self.RESULT_ERROR_INVALID_INPUT, current_pose

        # 2. PID控制计算增量
        pose_incr = self._pid_controller(current_pose, target_pose)

        # 3. 计算输出姿态
        new_pose = current_pose * pose_incr

        # 4. 工作空间限制
        clamped_translation = np.clip(new_pose.t, self.workspace_min, self.workspace_max)
        new_pose = SE3.Rt(new_pose.R, clamped_translation, False)

        # 5. 根据误差判断是否收敛
        error_pose_final = current_pose.inv() * target_pose
        position_error_magnitude = np.linalg.norm(error_pose_final.t)
        rotation_error_magnitude = SO3(fix_rotation_matrix(error_pose_final.R)).angvec()[0]

        if (position_error_magnitude < self.position_error_threshold and
            rotation_error_magnitude < self.rotation_error_threshold):
            print(f"PositionBasedVisualServoController finished. counter: {self.counter}")
            return self.RESULT_FINISHED, current_pose

        return self.RESULT_WORKING, new_pose


if __name__ == "__main__":
    # 初始化控制器参数
    controller = PBVSController(
        kp=0.05,
        max_translation_step=0.02,  # 2cm
        max_rotation_step=np.deg2rad(5), # 5度
        position_error_threshold=0.001,  # 1mm
        rotation_error_threshold=np.deg2rad(0.5)  # 0.5度
    )

    # 定义起始姿态 (假设在原点，无旋转)
    current_pose = SE3()

    # 定义目标姿态 (平移 [0.1, 0.2, 0.3], 绕 Z 轴旋转 30 度)
    target_pose = SE3(0.1, 0.2, 0.3) * SE3.Rz(10, unit='deg')

    print(f"Initial Pose:\n{current_pose}")
    print(f"Target Pose:\n{target_pose}")
    print("-" * 50)

    # 模拟控制循环
    for i in range(200):
        status, new_pose = controller.step(current_pose, target_pose)

        if status == controller.RESULT_FINISHED:
            print("\nConverged!")
            break
        elif status == controller.RESULT_ERROR_INVALID_INPUT:
            print("\nError occurred!")
            break

        # 更新当前姿态
        current_pose = new_pose
        
        # 计算当前误差
        error_pose = current_pose.inv() * target_pose
        pos_error = np.linalg.norm(error_pose.t)
        rot_error = SO3(error_pose.R).angvec()[0]
        
        print(f"Step {i+1:3d}: Position Error = {pos_error:.6f} m, Rotation Error = {rot_error:.6f} rad ({np.rad2deg(rot_error):.2f}°)")

    print("-" * 50)
    print(f"Final Pose:\n{current_pose}")
    
    # 计算最终误差
    final_error_pose = current_pose.inv() * target_pose
    final_pos_error = np.linalg.norm(final_error_pose.t)
    final_rot_error = SO3(final_error_pose.R).angvec()[0]
    
    print("\n" + "=" * 50)
    print("Final Error Summary:")
    print(f"Position error: {final_pos_error:.6f} m (threshold: {controller.position_error_threshold} m)")
    print(f"Rotation error: {final_rot_error:.6f} rad ({np.rad2deg(final_rot_error):.2f}°) (threshold: {controller.rotation_error_threshold:.6f} rad)")
    print("=" * 50)
