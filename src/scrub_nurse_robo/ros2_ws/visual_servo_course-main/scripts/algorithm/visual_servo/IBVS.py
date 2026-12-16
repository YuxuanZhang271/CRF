import numpy as np
from typing import Tuple, Union
from numpy.linalg import pinv
from spatialmath import SE3, SO3


class IBVSController:
    """
    IBVS 控制器

    功能：
    - 输入：当前 4 个角点像素坐标、深度估计
    - 输出：末端执行器的位姿增量 (SE3)

    假设：
    - 视觉特征是 4 个点（例如 ArUco 四个角点），顺序为：
        0: 左上 (TL)
        1: 右上 (TR)
        2: 右下 (BR)
        3: 左下 (BL)
    - 相机是 eye-in-hand，相机刚体固定在末端工具坐标系上
    """

    def __init__(
        self,
        desired_corners: np.ndarray,
        camera_matrix: np.ndarray,
        lambda_: float = 0.01,
        dt: float = 0.1,
        error_tolerance: float = 1.0,
    ):
        """
        :param desired_corners: 4x2 期望像素坐标 [ [u0,v0], ... , [u3,v3] ]
        :param camera_matrix:   3x3 内参矩阵 K
        :param lambda_:         IBVS 控制增益
        :param dt:              控制周期，用于将速度积分为位姿增量
        :param error_tolerance: 收敛误差阈值，单位为像素
        """
        desired_corners = np.asarray(desired_corners, dtype=float)
        # 使用像素坐标特征 s = [u0, v0, ..., u3, v3]
        self.s_des = desired_corners.reshape(-1)  # 8 维向量

        assert camera_matrix.shape == (3, 3), "camera_matrix must be (3,3)"
        self.K = camera_matrix.astype(float)
        self.fx = self.K[0, 0]
        self.fy = self.K[1, 1]
        self.cx = self.K[0, 2]
        self.cy = self.K[1, 2]

        self.lambda_ = float(lambda_)
        self.dt = float(dt)
        self.error_tolerance = float(error_tolerance)

    def _compute_image_jacobian(self, u: float, v: float, Z: float) -> np.ndarray:
        """
        对单个点 (u, v, Z) 计算 2x6 的图像雅可比矩阵 L_pixel

        采用标准 IBVS 点特征模型：
          像素特征 s = [u, v]
          v_cam = [vx, vy, vz, wx, wy, wz]
          s_dot = L_pixel * v_cam
        """
        if Z <= 0:
            raise ValueError("Depth Z must be positive")

        # 归一化坐标（相机坐标归一化平面）
        x = (u - self.cx) / self.fx
        y = (v - self.cy) / self.fy

        # 先在归一化平面上构建 L_xy
        L_s = np.zeros((2, 6))
        # 对应 x 方向
        L_s[0, 0] = -1.0 / Z
        L_s[0, 1] = 0.0
        L_s[0, 2] = x / Z
        L_s[0, 3] = x * y
        L_s[0, 4] = -(1 + x**2)
        L_s[0, 5] = y

        # 对应 y 方向
        L_s[1, 0] = 0.0
        L_s[1, 1] = -1.0 / Z
        L_s[1, 2] = y / Z
        L_s[1, 3] = 1 + y**2
        L_s[1, 4] = -x * y
        L_s[1, 5] = -x

        # 换成像素坐标的雅可比：u = fx * x + cx, v = fy * y + cy
        L_pixel = np.zeros((2, 6))
        L_pixel[0, :] = self.fx * L_s[0, :]
        L_pixel[1, :] = self.fy * L_s[1, :]

        return L_pixel

    def step(
        self,
        current_corners: np.ndarray,
        depths: Union[np.ndarray, float],
        use_damped_ls: bool = False,
        damping: float = 0.0,
    ) -> Tuple[SE3, np.ndarray]:
        """
        IBVS 迭代一步

        :param current_corners: 当前 4x2 像素坐标 [[u0,v0],...[u3,v3]]
        :param depths:          每个角点的深度 Z（标量或长度为 4 的数组）
        :param use_damped_ls:   是否使用阻尼最小二乘
        :param damping:         阻尼系数
        :return:
            delta_pose: SE3 相机在相机坐标系下的位姿增量
            error:      8 维图像误差向量 (s_cur - s_des)
        """
        current_corners = np.asarray(current_corners, dtype=float)
        assert current_corners.shape == (4, 2) or current_corners.shape == (1, 2), "current_corners must be (4,2)"

        # 深度处理
        if np.isscalar(depths):
            Zs = np.full(4, float(depths))
        else:
            Zs = np.asarray(depths, dtype=float)

        # --- 1) 构造特征向量 & 误差（像素空间）---
        s_cur = current_corners.reshape(-1)   # 8 维
        e = s_cur - self.s_des                # 8 维图像误差

        # --- 2) 构建整个 8x6 图像雅可比 L_s ---
        L_s = np.zeros((8, 6))
        for i in range(4):
            u, v = current_corners[i]
            Z = Zs[i]
            if Z <= 0:
                raise ValueError(f"Invalid depth at corner {i}: {Z}")
            L_s[2 * i : 2 * i + 2, :] = self._compute_image_jacobian(u, v, Z)

        # --- 3) 求 L_s 的伪逆，得到相机速度 v_cam (6,) ---
        if use_damped_ls and damping > 0.0:
            # 阻尼最小二乘: L⁺ = Lᵀ (L_s Lᵀ + λ_d^2 I)^-1
            J = L_s
            JJt = J @ J.T
            I = np.eye(JJt.shape[0])
            # print(f"JJt: {JJt}")
            # print(f"damping: {(damping**2) * I}")
            L_pinv = J.T @ np.linalg.inv(JJt + (damping**2) * I)
        else:
            # 普通伪逆
            L_pinv = pinv(L_s)

        # print(f"L_pinv: {L_pinv}")

        v_cam = -self.lambda_ * (L_pinv @ e)  # shape (6,)

        # --- 4) 将相机速度积分成相机坐标系下的位姿增量 T_inc_cam ---
        v_trans = v_cam[0:3]
        v_rot   = v_cam[3:6]

        d_trans = v_trans * self.dt
        d_omega = v_rot * self.dt
        angle   = np.linalg.norm(d_omega)

        if angle > 1e-9:
            axis = d_omega / angle
            R_inc = SO3.AngleAxis(angle, axis).R
        else:
            R_inc = np.eye(3)


        T_inc_cam = SE3.Rt(R_inc, d_trans, False)

        return T_inc_cam, e

    def step_simple(
        self,
        current_corners: np.ndarray,
        depths: Union[np.ndarray, float],
    ) -> Tuple[SE3, np.ndarray]:
        """
        简化的图像视觉伺服（只控制 x 和 y 维度）

        :param current_corners: 当前 1x2 像素坐标 [u, v]
        :param depths:          单个角点的深度 Z（标量或长度为 1 的数组）
        :return:
            delta_pose: SE3 末端在相机坐标系下的小位姿增量
            error:      2 维图像误差向量 (s_cur - s_des)
        """
        current_corners = np.asarray(current_corners, dtype=float)
        assert current_corners.shape == (2,), "current_corners must be (2,)"

        # 深度处理
        if np.isscalar(depths):
            Z = float(depths)
        else:
            Z = float(depths[0])  # 如果传入的 depths 是数组，取第一个值

        # --- 1) 构造特征向量 & 误差（像素空间）---
        s_cur = current_corners.reshape(-1)   # 2 维
        e = s_cur - self.s_des                # 2 维图像误差

        # --- 2) 构建整个 2x2 图像雅可比 L_s ---
        L_s = np.zeros((2, 2))
        u, v = current_corners
        if Z <= 0:
            raise ValueError(f"Invalid depth at corner: {Z}")
        jacobian = self._compute_image_jacobian(u, v, Z)
        L_s = jacobian[:2, :2]

        # --- 3) 求 L_s 的伪逆，得到相机速度 v_cam (2,) ---
        L_pinv = pinv(L_s)  # 计算雅可比矩阵的伪逆

        v_cam = -self.lambda_ * (L_pinv @ e)  # shape (2,)

        # --- 4) 将相机速度积分成相机坐标系下的位姿增量 T_inc_cam ---
        v_trans = v_cam[:2]
        d_trans = np.append(v_trans, 0) * self.dt

        T_inc_cam = SE3.Rt(np.eye(3), d_trans, False)

        return T_inc_cam, e



def main():
    # --------------------------
    # 1) 相机内参
    # --------------------------
    fx, fy = 800.0, 800.0
    cx, cy = 320.0, 240.0
    K = np.array([
        [fx, 0,  cx],
        [0,  fy, cy],
        [0,  0,  1]
    ])

    # --------------------------
    # 2) 期望角点：图像中心附近的正方形
    #    顺序 TL, TR, BR, BL
    # --------------------------
    desired_corners = np.array([
        [280.0, 200.0],  # TL
        [360.0, 200.0],  # TR
        [360.0, 280.0],  # BR
        [280.0, 280.0],  # BL
    ])

    # --------------------------
    # 3) 初始角点：加偏移（模拟目标在图像里偏了）
    # --------------------------
    offset = np.array([60.0, -40.0])  # u方向右移+60, v方向上移-40
    current_corners = desired_corners + offset

    # --------------------------
    # 4) 深度估计（简单起见四个点一样）
    # --------------------------
    Z = 1.0  # 1m

    # --------------------------
    # 5) 初始化控制器
    # --------------------------
    ctrl = IBVSController(
        desired_corners=desired_corners,
        camera_matrix=K,
        lambda_=0.8,          # 增益可以大一点让收敛明显
        dt=0.05,
        error_tolerance=1.0
    )

    # --------------------------
    # 6) 闭环迭代仿真
    # --------------------------
    max_iters = 200
    history = []

    for it in range(max_iters):
        # 控制一步
        T_inc_cam, e = ctrl.step(current_corners, Z, use_damped_ls=False)

        err_norm = np.linalg.norm(e)
        history.append(err_norm)

        print(f"iter {it:03d}: error norm = {err_norm:.4f} pixels")

        # 收敛判断
        if err_norm < ctrl.error_tolerance:
            print("Converged!")
            break

        # --------------------------
        # 7) 用 IBVS 一阶模型更新像素点（前向仿真）
        #    s_{k+1} = s_k + L_s v_cam dt
        # --------------------------
        # 重建 L_s
        L_s = np.zeros((8, 6))
        for i in range(4):
            u, v = current_corners[i]
            L_s[2*i:2*i+2, :] = ctrl._compute_image_jacobian(u, v, Z)

        # 从你的控制律反推出 v_cam：
        # v_cam = -(1/lambda) * L_pinv * e
        # 但 step() 里已经算好了 v_cam 并用于积分，
        # 我们这里用同样方式再算一次（避免改你原函数返回值）
        L_pinv = np.linalg.pinv(L_s)
        v_cam = -ctrl.lambda_ * (L_pinv @ e)

        s_cur = current_corners.reshape(-1)
        s_next = s_cur + (L_s @ v_cam) * ctrl.dt

        current_corners = s_next.reshape(4, 2)

    # --------------------------
    # 8) 检查误差是否总体下降
    # --------------------------
    if len(history) > 5:
        print("\nFirst 5 errors:", history[:5])
        print("Last 5 errors :", history[-5:])

        decreasing = all(history[i+1] <= history[i] + 1e-6 for i in range(len(history)-1))
        print("Monotonic decreasing:", decreasing)

    print("\nFinal corners:")
    print(current_corners)
    print("\nDesired corners:")
    print(desired_corners)


if __name__ == "__main__":
    main()
