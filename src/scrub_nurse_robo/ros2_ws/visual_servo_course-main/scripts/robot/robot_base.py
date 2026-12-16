import abc
import numpy as np
from typing import Optional, List, Dict, Tuple, Union
import roboticstoolbox as rtb
from spatialmath import SE3

# 类型别名
JointPos = Union[List[float], np.ndarray]   # 关节位置(弧度)
JointVel = Union[List[float], np.ndarray]   # 关节速度
JointTorq = Union[List[float], np.ndarray]  # 关节力矩
JointLimit = Tuple[float, float]
Pose = SE3
JointTrajectory = List[JointPos]
PoseTrajectory = List[Pose]


class RobotBase(abc.ABC):
    """机器人抽象基类，定义工业机器人/协作机器人的核心接口"""

    def __init__(self, model_name: str = "unknown_robot", degree_of_freedom:int = 6):
        """
        初始化机器人基类
        :param model_name: 机器人型号名称(如"UR5e"、"KUKA_iiwa_14")
        """
        self._model_name = model_name  # 机器人型号
        self._degree_of_freedom = degree_of_freedom # 自由度
        self._q:JointPos = None
        self._dq:JointVel = None
        self._pose:Pose = None
        self._joint_limits: List[JointLimit] = None


    @abc.abstractmethod
    def forward_kinematics(self,joint_pos: JointPos) -> Pose:
        """正运动学，给定关节位置，返回末端执行器的位姿"""
        pass

    @abc.abstractmethod
    def inverse_kinematics(self,target_pose: Pose,
        reference_joint_pos: Optional[JointPos] = None) -> Optional[JointPos]:
        """逆运动学，给定目标位姿，返回关节位置"""
        pass

    @abc.abstractmethod
    def move_joint_space(
        self,
        current_joint_pos: JointPos,
        target_joint_pos: JointPos,
        velocity: Optional[float] = None,
        acceleration: Optional[float] = None
    ) -> Optional[JointTrajectory]:
        """
        关节空间运动：控制关节到达目标位置
        :param target_joint_pos: 当前机器人关节位置
        :param target_joint_pos: 目标机器人关节位置
        :param velocity: 关节运动速度(弧度/秒，默认用机器人最大速度)
        :param acceleration: 关节加速度(弧度/秒²，默认用机器人最大加速度)
        """
        pass

    @abc.abstractmethod
    def move_to_pose(
        self,
        target_pose: Pose,
        reference_joint_pos: Optional[JointPos] = None,
    ) -> Optional[PoseTrajectory]:
        """
        任务空间运动：控制末端执行器到达目标位姿
        :param target_pose: 目标位姿
        :param reference_joint_pos: 参考关节位置
        """
        pass

    def get_dof(self) -> int:
        """获取机器人自由度(DOF)"""
        return self._degree_of_freedom

    def get_model_name(self) -> str:
        """获取机器人型号名称"""
        return self._model_name
