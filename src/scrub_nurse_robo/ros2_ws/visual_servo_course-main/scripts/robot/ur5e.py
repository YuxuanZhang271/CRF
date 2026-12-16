import numpy as np
from typing import Optional, List, Tuple
import roboticstoolbox as rtb
from spatialmath import SE3
from .robot_base import RobotBase, JointPos, Pose, JointTrajectory, PoseTrajectory, JointLimit



class UR5eRobot(RobotBase):
    """UR5e机器人实现类, 基于 Robotics Toolbox 实现"""
    def __init__(self):
        super().__init__(model_name="UR5e_MDH", degree_of_freedom=6)

        self.DEFAULT_JOINT_VEL_LIMIT = 1.0  # rad/s
        self.DEFAULT_JOINT_ACC_LIMIT = 2.5  # rad/s^2 
        self.TRAJECTORY_FREQUENCY = 50.0    # 采用频率
        
        limit_rad = 2 * np.pi
        # 理论模型
        L1 = rtb.RevoluteMDH(a=0.0,      alpha=0.0,        d=0.1625, qlim=[-limit_rad, limit_rad])
        L2 = rtb.RevoluteMDH(a=0.0,      alpha=np.pi/2,    d=0.0,    qlim=[-limit_rad, limit_rad])
        L3 = rtb.RevoluteMDH(a=-0.425,   alpha=0.0,        d=0.0,    qlim=[-limit_rad, limit_rad])
        L4 = rtb.RevoluteMDH(a=-0.3922,  alpha=0.0,        d=0.1333, qlim=[-limit_rad, limit_rad])
        L5 = rtb.RevoluteMDH(a=0.0,      alpha=np.pi/2,    d=0.0997, qlim=[-limit_rad, limit_rad])
        L6 = rtb.RevoluteMDH(a=0.0,      alpha=-np.pi/2,   d=0.0996, qlim=[-limit_rad, limit_rad])

        # mujoco 模型
        L1 = rtb.RevoluteMDH(a=0.0,      alpha=0.0,        d=0.163,  qlim=[-limit_rad, limit_rad])
        L2 = rtb.RevoluteMDH(a=0.0,      alpha=np.pi/2,    d=0.0,    qlim=[-limit_rad, limit_rad])
        L3 = rtb.RevoluteMDH(a=-0.425,   alpha=0.0,        d=0.0,    qlim=[-limit_rad, limit_rad])
        L4 = rtb.RevoluteMDH(a=-0.382,   alpha=0.0,        d=0.134,  qlim=[-limit_rad, limit_rad])
        L5 = rtb.RevoluteMDH(a=0.0,      alpha=np.pi/2,    d=0.1,    qlim=[-limit_rad, limit_rad])
        L6 = rtb.RevoluteMDH(a=0.0,      alpha=-np.pi/2,   d=0.1,    qlim=[-limit_rad, limit_rad])


        self.robot_model = rtb.DHRobot(
            [L1, L2, L3, L4, L5, L6], 
            name="UR5e_MDH"
        )

        self._q = np.zeros(self.get_dof())
        self._dq = np.zeros(self.get_dof())
        self._pose = self.forward_kinematics(self._q)
        self._joint_limits = [(q_min, q_max) for q_min, q_max in self.robot_model.qlim.T]

    def forward_kinematics(self, joint_pos: JointPos) -> Pose:
        """使用 RTB 计算正运动学"""
        q = np.array(joint_pos)
        pose = self.robot_model.fkine(q)
        return pose

    def inverse_kinematics(self, target_pose: Pose, 
                           reference_joint_pos: Optional[JointPos] = None) -> Optional[JointPos]:
        """使用 RTB 数值解法计算逆运动学"""

        # 如果提供了参考位置则使用，否则使用机器人当前记录的位置
        q0 = np.array(reference_joint_pos) if reference_joint_pos is not None else self._q
        
        # 使用 Levenberg-Marquardt (LM) 数值算法求解 IK
        sol = self.robot_model.ikine_LM(target_pose, q0=q0)
        
        if sol.success:
            return sol.q
        else:
            return None
    
    def move_joint_space(
            self,
            current_joint_pos: JointPos,
            target_joint_pos: JointPos,
            velocity: Optional[float] = None,
            acceleration: Optional[float] = None
        ) -> Optional[JointTrajectory]:
            """
            关节空间运动规划器：使用梯形速度规划器 (LSPB) 规划同步轨迹。
            手动实现 LSPB 插值以确保严格遵守速度和加速度限制。
            """
            # 1. 数据准备与校验
            q_start = np.array(current_joint_pos, dtype=float)
            q_end = np.array(target_joint_pos, dtype=float)
            dof = self.get_dof()

            if q_start.shape != (dof,) or q_end.shape != (dof,):
                print(f"Error: Joint dimension mismatch.")
                return None
            
            if np.allclose(q_start, q_end, atol=1e-5):
                return [q_start, q_end]

            # 获取速度和加速度限制标量
            v_limit = max(velocity if velocity is not None else self.DEFAULT_JOINT_VEL_LIMIT, 1e-4)
            a_limit = max(acceleration if acceleration is not None else self.DEFAULT_JOINT_ACC_LIMIT, 1e-4)

            # 2. 计算同步所需的最短总时间 T_total
            # 这个时间保证了最慢的关节也能在 v_limit 和 a_limit 内完成运动
            max_duration = 0.0
            threshold_dist = v_limit**2 / a_limit

            for i in range(dof):
                dist = abs(q_end[i] - q_start[i])
                if dist < 1e-6: continue

                if dist > threshold_dist:
                    # 梯形分布 (Trapezoidal)
                    duration_i = dist / v_limit + v_limit / a_limit
                else:
                    # 三角形分布 (Triangular)
                    duration_i = 2 * np.sqrt(dist / a_limit)
                
                if duration_i > max_duration:
                    max_duration = duration_i

            # 确保最小持续时间，避免步数过少
            T_total = max(max_duration, 2.0 / self.TRAJECTORY_FREQUENCY)

            # 3. 手动生成 LSPB 轨迹
            # 计算总步数和时间向量
            steps = int(np.ceil(T_total * self.TRAJECTORY_FREQUENCY))
            t_vec = np.linspace(0, T_total, steps)

            # 初始化轨迹数组 [steps x dof]
            full_trajectory_np = np.zeros((steps, dof))

            for i in range(dof):
                dist = q_end[i] - q_start[i]
                dist_abs = abs(dist)
                sign = np.sign(dist)
                
                if dist_abs < 1e-6:
                    full_trajectory_np[:, i] = q_start[i]
                    continue

                # 为了同步，强制所有关节使用总时间 T_total，并固定使用最大加速度 a_limit。
                # 我们需要计算在此约束下，该关节所需的峰值速度 v_peak_i。
                # 基于 LSPB 时间公式 T = D/v + v/a，解关于 v 的二次方程：v^2 - (Ta)v + Da = 0
                # 取较小的根作为峰值速度，以确保它是满足条件的最小必要速度。
                
                # 判别式 delta = (Ta)^2 - 4Da
                delta = (T_total * a_limit)**2 - 4 * dist_abs * a_limit
                # 由于 T_total 是基于最慢关节计算的，理论上 delta >= 0。取 abs 防止微小数值误差。
                v_peak_i = (T_total * a_limit - np.sqrt(abs(delta))) / 2.0
                
                # 计算该关节的加速时间
                t_acc_i = v_peak_i / a_limit
                # 计算加速阶段走过的距离
                dist_acc_i = 0.5 * a_limit * t_acc_i**2

                # 在每个时间步计算位置
                for j in range(steps):
                    t = t_vec[j]
                    if t <= t_acc_i:
                        # 加速段: q = q0 + sign * 0.5 * a * t^2
                        q_t = q_start[i] + sign * 0.5 * a_limit * t**2
                    elif t <= T_total - t_acc_i:
                        # 匀速段: q = q0 + sign * d_acc + sign * v * (t - t_acc)
                        q_t = q_start[i] + sign * (dist_acc_i + v_peak_i * (t - t_acc_i))
                    else:
                        # 减速段: q = qf - sign * 0.5 * a * (T - t)^2
                        t_rem = T_total - t
                        q_t = q_end[i] - sign * 0.5 * a_limit * t_rem**2
                    
                    full_trajectory_np[j, i] = q_t

            # 强置最后一个点为目标点，消除累积误差
            full_trajectory_np[-1, :] = q_end

            # 4. 返回结果
            return list(full_trajectory_np)

    def move_to_pose(
        self,
        target_pose: Pose,
        current_joint_pos: Optional[JointPos] = None,
    ) -> Optional[PoseTrajectory]:
        """
        规划一条从当前位置到目标位姿的点到点 (PTP) 轨迹。
        """

        q_start = np.array(current_joint_pos)
        q_end = self.inverse_kinematics(target_pose, reference_joint_pos=q_start)

        if q_end is None:
            print(f"Error: [move_to_pose] IK solver failed to find a solution for the target pose.")
            return None

        joint_trajectory = self.move_joint_space(
            current_joint_pos=q_start,
            target_joint_pos=q_end
        )

        if joint_trajectory is None:
            print("Error: [move_to_pose] Joint space trajectory planning failed.")
            return None

        # 遍历生成的每一个关节配置点，通过正运动学 (FK) 计算出对应的末端位姿。
        pose_trajectory: PoseTrajectory = []
        for q in joint_trajectory:
            pose = self.forward_kinematics(q)
            pose_trajectory.append(pose)
        
        return pose_trajectory
