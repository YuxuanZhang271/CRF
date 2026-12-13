"""等价移植 visual_servo_course-main 的 PBVS 与关节位置 LSPB 辅助函数。"""

import numpy as np  # 齐次位姿和课程中的矩阵运算
from scipy.spatial.transform import Rotation  # 对应课程 spatialmath 的 SO(3) 插值


def fix_rotation_matrix(matrix):
    """对应课程 PBVS.py 的 SVD 正交化，保证输出旋转行列式为正一。"""
    u, _, vh = np.linalg.svd(matrix)  # 与课程相同的最近正交矩阵
    rotation = u @ vh  # 先求正交解
    if np.linalg.det(rotation) < 0:
        u[:, -1] *= -1  # 修正反射，保留合法旋转
        rotation = u @ vh
    return rotation


def vertical_down_rotation(current_rotation):
    """将 TCP 的 +Z 轴最短转向参考系 -Z；仅用于项目的可选朝向目标。"""
    current = np.asarray(current_rotation, dtype=float)  # 输入参考系下的实测 TCP 旋转
    down = np.array([0., 0., -1.])  # 参考系 +Z 垂直向上时，-Z 即朝向地面
    axis = np.cross(current[:, 2], down)  # 世界坐标中的最短倾转轴
    sine = np.linalg.norm(axis)  # 两个方向夹角的正弦
    cosine = np.clip(np.dot(current[:, 2], down), -1., 1.)  # 防止浮点误差越界
    if sine > 1e-9:
        rotvec = axis / sine * np.arctan2(sine, cosine)  # 只消除倾斜，不额外指定绕竖直轴的角度
    elif cosine < 0.:
        rotvec = current[:, 0] * np.pi  # 完全朝上时，绕当前 TCP X 轴翻转，避免叉积为零
    else:
        return current.copy()  # 已经朝下，保持原有水平朝向
    return Rotation.from_rotvec(rotvec).as_matrix() @ current  # 左乘参考系中的倾转旋转


class PBVSController:
    """按课程 PBVS.py：局部位姿误差、比例插值、分别限步和工作区裁剪。"""

    WORKING = RESULT_WORKING = 0  # 继续视觉反馈迭代
    FINISHED = RESULT_FINISHED = 1  # 当前测量已满足课程收敛条件
    INVALID = RESULT_ERROR_INVALID_INPUT = -1  # 无效输入不生成运动位姿

    def __init__(self, kp=.5, max_translation_step=.02,
                 max_rotation_step=np.deg2rad(5), workspace_min=None,
                 workspace_max=None, position_error_threshold=.001,
                 rotation_error_threshold=np.deg2rad(.5)):
        self.kp = float(kp)  # 每次迭代的比例系数，不是每秒速度增益
        self.max_translation_step = float(max_translation_step)  # 米每步，与课程主程序一致
        self.max_rotation_step = float(max_rotation_step)  # 弧度每步
        self.workspace_min = np.asarray(workspace_min if workspace_min is not None else [-np.inf]*3, dtype=float)  # 真实工作区由调用方给出
        self.workspace_max = np.asarray(workspace_max if workspace_max is not None else [np.inf]*3, dtype=float)
        self.position_error_threshold = float(position_error_threshold)  # 平移收敛阈值，单位米
        self.rotation_error_threshold = float(rotation_error_threshold)  # 旋转收敛阈值，单位弧度
        self.counter = 0  # 保留课程迭代计数
        values = (self.kp, self.max_translation_step, self.max_rotation_step,
                  self.position_error_threshold, self.rotation_error_threshold)
        if not all(np.isfinite(value) for value in values) or min(values) < 0:
            raise ValueError('PBVS scalar parameters must be finite and nonnegative')
        if (self.workspace_min.shape != (3,) or self.workspace_max.shape != (3,)
                or np.isnan(self.workspace_min).any() or np.isnan(self.workspace_max).any()
                or np.any(self.workspace_min > self.workspace_max)):
            raise ValueError('PBVS workspace must contain ordered XYZ bounds')

    def step(self, current_pose, target_pose):
        """返回课程状态码及下一位姿；核心计算对应原 PBVS.py:81–159。"""
        self.counter += 1  # 每次收到测量都执行一次课程迭代
        current = np.asarray(current_pose, dtype=float)  # 实测末端齐次位姿
        target = np.asarray(target_pose, dtype=float)  # 当前检测计算出的目标齐次位姿
        if (current.shape != (4, 4) or target.shape != (4, 4)
                or not np.isfinite(current).all() or not np.isfinite(target).all()
                or not np.allclose(current[3], [0., 0., 0., 1.])
                or not np.allclose(target[3], [0., 0., 0., 1.])):
            return self.INVALID, current.copy()  # 无效输入保持当前位姿
        try:
            error = np.linalg.inv(current) @ target  # 课程 T_error = T_current^-1 * T_target
        except np.linalg.LinAlgError:
            return self.INVALID, current.copy()  # 退化位姿不能用于控制
        error_rotation = fix_rotation_matrix(error[:3, :3])  # 与课程一致，修正误差旋转
        rotation_vector = Rotation.from_matrix(error_rotation).as_rotvec()  # 对应 SO3.angvec
        position_error = np.linalg.norm(error[:3, 3])  # 局部平移误差模长
        rotation_error = np.linalg.norm(rotation_vector)  # 最短旋转误差角
        position_gain = min(self.kp, self.max_translation_step / position_error) if position_error > 1e-9 else 0.  # 课程独立平移限步
        rotation_gain = min(self.kp, self.max_rotation_step / rotation_error) if rotation_error > 1e-9 else 0.  # 课程独立旋转限步
        increment = np.eye(4)  # 从单位位姿向误差位姿插值
        increment[:3, 3] = position_gain * error[:3, 3]  # 与课程线性平移插值相同
        increment[:3, :3] = Rotation.from_rotvec(rotation_gain * rotation_vector).as_matrix()  # 单位旋转到误差旋转的 SO(3) 插值
        next_pose = current @ increment  # 课程右乘局部增量，不直接相加世界坐标旋转
        next_pose[:3, 3] = np.clip(next_pose[:3, 3], self.workspace_min, self.workspace_max)  # 按真实世界工作区裁剪
        if (position_error < self.position_error_threshold
                and rotation_error < self.rotation_error_threshold):
            return self.FINISHED, current.copy()  # 与课程一样，根据本次实测误差判断收敛
        return self.WORKING, next_pose


def joint_trajectory(qstart, qend, velocity=1., acceleration=2.5, frequency=50.):
    """移植 robot/ur5e.py:67–168 的同步 LSPB，仅作为实机关节位置执行适配。"""
    start, end = np.asarray(qstart, dtype=float), np.asarray(qend, dtype=float)  # 输入六个实测/目标关节角
    if start.shape != (6,) or end.shape != (6,) or not np.isfinite([start, end]).all():
        raise ValueError('Joint trajectory requires six finite start/end angles')
    if not all(np.isfinite(value) for value in (velocity, acceleration, frequency)) or frequency <= 0:
        raise ValueError('Joint trajectory timing parameters must be finite, with positive frequency')
    v_limit, a_limit = max(float(velocity), 1e-4), max(float(acceleration), 1e-4)  # 保留课程限制下限
    if np.allclose(start, end, atol=1e-5):
        return np.array([0., 2./frequency]), np.stack((start, end))  # 课程两点返回补上真实执行所需时间
    max_duration = 0.  # 按最慢关节同步所有轴
    threshold = v_limit**2 / a_limit  # 三角形/梯形速度曲线分界
    for distance in np.abs(end-start):
        if distance < 1e-6:
            continue  # 保留课程对静止关节的处理
        duration = distance/v_limit + v_limit/a_limit if distance > threshold else 2*np.sqrt(distance/a_limit)
        max_duration = max(max_duration, duration)  # 课程同步最短时间
    total = max(max_duration, 2./frequency)  # 与课程一致，至少两个采样周期
    times = np.linspace(0., total, int(np.ceil(total*frequency)))  # 保留课程的 linspace 采样方式
    positions = np.zeros((len(times), 6))  # 所有关节共用相同时间向量
    for axis, distance in enumerate(end-start):
        magnitude, sign = abs(distance), np.sign(distance)  # 正反向关节使用同一曲线
        if magnitude < 1e-6:
            positions[:, axis] = start[axis]  # 静止轴保持当前位置
            continue
        discriminant = (total*a_limit)**2 - 4*magnitude*a_limit  # 课程峰值速度的二次方程
        peak = (total*a_limit - np.sqrt(abs(discriminant))) / 2.  # 取较小根以满足同步时间
        accelerating = peak/a_limit  # 加速段时长
        accelerating_distance = .5*a_limit*accelerating**2  # 加速段位移
        for index, time_value in enumerate(times):
            if time_value <= accelerating:
                value = start[axis] + sign*.5*a_limit*time_value**2  # 加速段
            elif time_value <= total-accelerating:
                value = start[axis] + sign*(accelerating_distance + peak*(time_value-accelerating))  # 匀速段
            else:
                value = end[axis] - sign*.5*a_limit*(total-time_value)**2  # 减速段
            positions[index, axis] = value
    positions[-1] = end  # 与课程一致，最后一点精确等于目标
    return times, positions
