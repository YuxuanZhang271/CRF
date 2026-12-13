"""坐标约定和静止采集检查；与 ROS 无关，便于离线验证。"""
from dataclasses import dataclass

import numpy as np
from scipy.spatial.transform import Rotation

JOINTS = ('shoulder_pan_joint', 'shoulder_lift_joint', 'elbow_joint',
          'wrist_1_joint', 'wrist_2_joint', 'wrist_3_joint')


def transform(matrix):
    """检查列向量齐次变换；拒绝错误单位/方向之外的非法矩阵。"""
    matrix = np.asarray(matrix, dtype=float)
    if (matrix.shape != (4, 4) or not np.isfinite(matrix).all()
            or not np.allclose(matrix[3], [0, 0, 0, 1], atol=1e-8)
            or not np.allclose(matrix[:3, :3].T @ matrix[:3, :3], np.eye(3), atol=1e-6)
            or not np.isclose(np.linalg.det(matrix[:3, :3]), 1., atol=1e-6)):
        raise ValueError('Invalid SE(3) matrix')
    return matrix


def pose6(matrix):
    """UR 六维位姿的后三项是旋转向量，绝不是欧拉角。"""
    matrix = transform(matrix)
    return np.r_[matrix[:3, 3], Rotation.from_matrix(matrix[:3, :3]).as_rotvec()].tolist()


def from_pose6(pose):
    pose = np.asarray(pose, dtype=float)
    if pose.shape != (6,) or not np.isfinite(pose).all():
        raise ValueError('TCP definition must contain six finite values [m, rad rotvec]')
    result = np.eye(4)
    result[:3, :3] = Rotation.from_rotvec(pose[3:]).as_matrix()
    result[:3, 3] = pose[:3]
    return result


@dataclass
class RobotState:
    stamp_ns: int
    received_ns: int
    matrix: np.ndarray
    joints: np.ndarray
    velocities: np.ndarray

    def as_dict(self):
        return dict(ros_stamp_ns=self.stamp_ns, received_monotonic_ns=self.received_ns,
                    T_bg=self.matrix.tolist(), actual_tcp_pose_m_rotvec_rad=pose6(self.matrix),
                    joint_position_rad=self.joints.tolist(), joint_velocity_rad_s=self.velocities.tolist())


def decode_state(msg, prefix, received_ns):
    """直接解码 UR 驱动 actual_TCP_pose 接口，不通过 MoveIt/FK 反算。"""
    if len(msg.joint_names) != len(msg.interface_values):
        raise ValueError('Malformed dynamic_joint_states')
    interfaces = {}
    for name, values in zip(msg.joint_names, msg.interface_values):
        if len(values.interface_names) != len(values.values):
            raise ValueError('Malformed interface values')
        interfaces[name] = dict(zip(values.interface_names, values.values))
    try:
        if interfaces.get(prefix + 'system_interface', {}).get('initialized', 1.) != 1.:
            raise ValueError('UR hardware is not initialized')
        tcp = interfaces[prefix + 'tcp_pose']
        xyz = [tcp['position.' + a] for a in 'xyz']
        quat = np.array([tcp['orientation.' + a] for a in 'xyzw'])
        q = np.array([interfaces[prefix + j]['position'] for j in JOINTS])
        dq = np.array([interfaces[prefix + j]['velocity'] for j in JOINTS])
    except KeyError as error:
        raise ValueError('Missing actual TCP/joint interface: ' + str(error)) from error
    if (not np.isfinite(np.r_[xyz, quat, q, dq]).all()
            or abs(np.linalg.norm(quat) - 1.) > 1e-3):
        raise ValueError('Invalid actual TCP/joint feedback')
    matrix = np.eye(4)
    matrix[:3, :3] = Rotation.from_quat(quat).as_matrix()
    matrix[:3, 3] = xyz
    stamp = msg.header.stamp.sec * 1_000_000_000 + msg.header.stamp.nanosec
    if stamp <= 0:
        raise ValueError('Robot feedback has no timestamp')
    return RobotState(stamp, received_ns, matrix, q, dq)


def stationary_bracket(states, image_ns, settle_sec, after_sec,
                       max_gap_sec, velocity_limit, translation_limit, rotation_limit):
    """曝光前连续停稳，并有曝光后的真实反馈；不能用单个低速度样本冒充停稳。"""
    start = image_ns - round(settle_sec * 1e9)
    end = image_ns + round(after_sec * 1e9)
    left = [i for i, s in enumerate(states) if s.stamp_ns <= start]
    right = [i for i, s in enumerate(states) if s.stamp_ns >= end]
    if not left or not right:
        raise ValueError('Waiting for feedback covering the complete exposure window')
    window = states[left[-1]:right[0] + 1]
    stamps = np.array([s.stamp_ns for s in window], dtype=np.int64)
    if len(window) < 3 or np.any(np.diff(stamps) <= 0) or np.max(np.diff(stamps)) > max_gap_sec * 1e9:
        raise ValueError('Robot feedback is discontinuous')
    if max(np.max(np.abs(s.velocities)) for s in window) > velocity_limit:
        raise ValueError('Robot is moving; waiting for a stationary exposure')
    anchor = window[0].matrix
    for state in window:
        distance = np.linalg.norm(state.matrix[:3, 3] - anchor[:3, 3])
        angle = Rotation.from_matrix(anchor[:3, :3].T @ state.matrix[:3, :3]).magnitude()
        if distance > translation_limit or angle > rotation_limit:
            raise ValueError('TCP drift exceeds stationary tolerance')
    before = [s for s in window if s.stamp_ns <= image_ns][-1]
    after = [s for s in window if s.stamp_ns >= image_ns][0]
    return before, after, window
