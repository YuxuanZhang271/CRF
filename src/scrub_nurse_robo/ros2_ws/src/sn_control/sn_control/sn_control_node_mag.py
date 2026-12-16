#!/usr/bin/python3

# This CLIENT executes Robot Movements, by calling the following ROS2 Actions:
#   - /Robmove allows the user to move the robot to a specific End-Effector pose. 
#   - /Move allows the user to execute a specific robot movement: Cartesian-Space, Joint-Space, Single Joint, Rotation... 

# ===== IMPORT REQUIRED COMPONENTS ===== #
# System:
import time
import math
from copy import deepcopy
# Required to include ROS2 and its components:
import rclpy
import json

from rclpy.node import Node
from rclpy.action import ActionClient
from rclpy.clock import Clock, ClockType
from rclpy.qos import DurabilityPolicy, QoSProfile
from rclpy.time import Time
from rcl_interfaces.msg import ParameterDescriptor
from action_msgs.msg import GoalStatus
from tf2_geometry_msgs import do_transform_pose_stamped
from tf2_ros import TransformException
# Import /Move and /RobMove ROS2 Actions:
from sn_data.action import Move
from sn_data.action import Robmove

from std_msgs.msg import Float64MultiArray, String
from geometry_msgs.msg import PoseStamped
from sn_data.msg._robpose import Robpose
from wheeltec_mic_msg.msg import VoiceOriginWords

from sn_data.msg import Action
from sn_data.msg import Joint
from sn_data.msg import Joints
from sn_data.msg import Xyz
from sn_data.msg import Xyzypr
from sn_data.msg import Ypr

from sn_control_interfaces.msg import ReachingCommand
from sn_control_interfaces.msg import PlacingCommand
from sn_control_interfaces.msg import ArmCommand, ArmCommandEvent
from sn_control_interfaces.action import DetectGraspTarget

from std_srvs.srv import Trigger
from ur_dashboard_msgs import action
from sensor_msgs.msg import JointState
from sn_control.grasp_motion import GraspMotion
from sn_control.stop import CommandIngress
from sn_control.course_hand_tracking import CourseHandTracker  # 按课程 PBVS 位姿增量、逆运动学和关节位置目标递送

# Global Variable -> RES:
RES = {}
RES["Success"] = False
RES["Message"] = "null"
RES["ExecTime"] = -1.0

#joint1: [-]
SAFE_RETRACTED_JOINTS={
    'joint2': -90.0,
    'joint3': 110.0,
    'joint4': -94.0,
    'joint5': -90.0,
    'joint6': 0.0,
}

# =============================================================================== #
# /RobMove ACTION CLIENT:

class RobMoveCLIENT(Node):

    def __init__(self):

        super().__init__('sn_RobMove_Client')
        self._action_client = ActionClient(self, Robmove, 'Robmove')

        print("[CLIENT - robot.py]: Initialising ROS2 /RobMove Action Client!")
        print("[CLIENT - robot.py]: Waiting for /Robmove ROS2 ActionServer to be available...")
        self._action_client.wait_for_server()
        print("[CLIENT - robot.py]: /Robmove ACTION SERVER detected, ready!")
        print("")

    def send_goal(self, TYPE, SPEED, TARGET_POSE):
        
        goal_msg = Robmove.Goal()
        goal_msg.type = TYPE
        goal_msg.speed = SPEED
        goal_msg.x = TARGET_POSE.x
        goal_msg.y = TARGET_POSE.y
        goal_msg.z = TARGET_POSE.z
        goal_msg.qx = TARGET_POSE.qx
        goal_msg.qy = TARGET_POSE.qy
        goal_msg.qz = TARGET_POSE.qz
        goal_msg.qw = TARGET_POSE.qw
        
        self._send_goal_future = self._action_client.send_goal_async(goal_msg)
        self._send_goal_future.add_done_callback(self.goal_response_callback)

    def goal_response_callback(self, future):
        try:
            self.goal_handle = future.result()
        except Exception as error:
            RES.update(Success=False, Unknown=True, Message=f"RobMove goal response: {error}")
            return

        if not self.goal_handle.accepted:
            RES.update(Success=False, Message="RobMove goal rejected")
            print('[CLIENT - robot.py]: RobMove ACTION CALL -> GOAL has been REJECTED.')
            return
        
        print('[CLIENT - robot.py]: RobMove ACTION CALL -> GOAL has been ACCEPTED.')

        self._get_result_future = self.goal_handle.get_result_async()
        self._get_result_future.add_done_callback(self.get_result_callback)

    def get_result_callback(self, future):
        
        global RES
        
        try:
            response = future.result()
        except Exception as error:
            RES.update(Success=False, Unknown=True, Message=f"RobMove result: {error}")
            return
        RES["Success"] = response.status == GoalStatus.STATUS_SUCCEEDED and response.result.success
        RES["Canceled"] = response.status == GoalStatus.STATUS_CANCELED
        RES["Message"] = response.result.message or "RobMove returned no result message"
        
# =============================================================================== #
# /Move ACTION CLIENT:

class MoveCLIENT(Node):

    def __init__(self):

        super().__init__('sn_Move_Client')
        self._action_client = ActionClient(self, Move, 'Move')

        print("[CLIENT - robot.py]: Initialising ROS2 /Move Action Client!")
        print("[CLIENT - robot.py]: Waiting for /Move ROS2 ActionServer to be available...")
        self._action_client.wait_for_server()
        print("[CLIENT - robot.py]: /Move ACTION SERVER detected, ready!")
        print("")

    def send_goal(self, ACTION):

        goal_msg = Move.Goal()
        goal_msg.action = ACTION.action
        goal_msg.speed = ACTION.speed
        goal_msg.movej = ACTION.movej
        goal_msg.mover = ACTION.mover
        goal_msg.movel = ACTION.movel
        goal_msg.moverot = ACTION.moverot
        goal_msg.moverp = ACTION.moverp
        goal_msg.moveg = ACTION.moveg
        
        self._send_goal_future = self._action_client.send_goal_async(goal_msg)
        self._send_goal_future.add_done_callback(self.goal_response_callback)

    def goal_response_callback(self, future):
        try:
            self.goal_handle = future.result()
        except Exception as error:
            RES.update(Success=False, Unknown=True, Message=f"Move goal response: {error}")
            return

        if not self.goal_handle.accepted:
            RES.update(Success=False, Message="Move goal rejected")
            print('[CLIENT - robot.py]: Move ACTION CALL -> GOAL has been REJECTED.')
            return
        
        print('[CLIENT - robot.py]: Move ACTION CALL -> GOAL has been ACCEPTED.')

        self._get_result_future = self.goal_handle.get_result_async()
        self._get_result_future.add_done_callback(self.get_result_callback)

    def get_result_callback(self, future):
        
        global RES
        
        try:
            response = future.result()
        except Exception as error:
            RES.update(Success=False, Unknown=True, Message=f"Move result: {error}")
            return
        RES["Message"] = response.result.result or "Move returned no result message"
        RES["Success"] = (
            response.status == GoalStatus.STATUS_SUCCEEDED and RES["Message"].endswith(":SUCCESS")
        )
        RES["Canceled"] = response.status == GoalStatus.STATUS_CANCELED

# =============================================================================== #
# GRIPPER SERVICE CLIENT:

class GripperCLIENT(Node):

    def __init__(self):
        super().__init__('sn_Gripper_Client')

        self.grasp_client = self.create_client(Trigger, '/gripper/grasp')
        self.release_client = self.create_client(Trigger, '/gripper/release')
        self.reset_client = self.create_client(Trigger, '/gripper/reset')
        self.magnet_client=self.create_client(Trigger, '/gripper/magnet')
        self.gripper_servo_client=self.create_client(Trigger, '/gripper/gripper_servo')

    def call(self, client, service_name, timeout_sec):
        if not client.wait_for_service(timeout_sec=5.0):
            return {
                "Success": False,
                "Message": f"{service_name} service unavailable",
            }

        with self.ingress.lock:
            if self.ingress.blocked.is_set():
                return {"Success": False, "Message": "Stop requested"}
            future = client.call_async(Trigger.Request())
        deadline = time.monotonic() + timeout_sec

        while rclpy.ok() and not future.done():
            rclpy.spin_once(self, timeout_sec=0.1)

            if time.monotonic() >= deadline:
                future.cancel()
                return {
                    "Success": False,
                    "Message": f"{service_name} service timeout",
                }

        if not future.done():
            return {
                "Success": False,
                "Message": "ROS shutdown",
            }

        try:
            response = future.result()
        except Exception as error:
            return {
                "Success": False,
                "Message": str(error),
            }

        if response is None:
            return {
                "Success": False,
                "Message": f"{service_name} returned no response",
            }

        return {
            "Success": response.success,
            "Message": response.message,
        }

    def grasp(self):
        return self.call(
            self.grasp_client,
            '/gripper/grasp',
            timeout_sec=10.0,
        )

    def release(self):
        return self.call(
            self.release_client,
            '/gripper/release',
            timeout_sec=10.0,
        )

    def reset(self):
        return self.call(
            self.reset_client,
            '/gripper/reset',
            timeout_sec=10.0,
        )

    def magnet(self):
        return self.call(
            self.magnet_client,
            '/gripper/magnet',
            timeout_sec=10.0,
        )

    def gripper_servo(self):
        return self.call(
            self.gripper_servo_client,
            '/gripper/gripper_servo',
            timeout_sec=10.0,
        )

class GraspClient(Node):
    def __init__(self):
        super().__init__('grasp_Client')
        self.client = ActionClient(
            self,
            DetectGraspTarget,
            '/detect_grasp_target',
        )

    def call(self, target, timeout_sec=10.0, *, return_pose=False):
        if not target:
            return {
                "Success": False,
                "Message": "Grasp target is empty",
            }

        if not self.client.wait_for_server(timeout_sec=3.0):
            return {
                "Success": False,
                "Message": (
                    "/detect_grasp_target action server unavailable"
                ),
            }

        if self.stopping():
            return {"Success": False, "Message": "Stop requested"}
        goal = DetectGraspTarget.Goal()
        goal.target = target
        goal.return_pose = return_pose
        deadline = time.monotonic() + timeout_sec
        send_future = self.client.send_goal_async(
            goal,
            feedback_callback=self.feedback_callback,
        )

        while rclpy.ok() and not send_future.done():
            rclpy.spin_once(self, timeout_sec=0.1)
            if time.monotonic() >= deadline:
                return {
                    "Success": False,
                    "Message": "Detection goal response timeout",
                }

        if not send_future.done():
            return {
                "Success": False,
                "Message": "ROS shutdown",
            }

        try:
            goal_handle = send_future.result()
        except Exception as error:
            return {
                "Success": False,
                "Message": str(error),
            }

        if goal_handle is None or not goal_handle.accepted:
            return {
                "Success": False,
                "Message": "Detection goal rejected",
            }

        result_future = goal_handle.get_result_async()
        while rclpy.ok() and not result_future.done():
            if self.stopping():
                goal_handle.cancel_goal_async()
                return {"Success": False, "Message": "Stop requested"}
            rclpy.spin_once(self, timeout_sec=0.1)
            if time.monotonic() >= deadline:
                goal_handle.cancel_goal_async()
                return {
                    "Success": False,
                    "Message": "Grasp detection action timeout",
                }

        if not result_future.done():
            return {
                "Success": False,
                "Message": "ROS shutdown",
            }

        try:
            wrapped_result = result_future.result()
            result = wrapped_result.result
        except Exception as error:
            return {
                "Success": False,
                "Message": str(error),
            }

        if result is None:
            return {
                "Success": False,
                "Message": "Detection action returned no result",
            }

        return {
            "Success": wrapped_result.status == GoalStatus.STATUS_SUCCEEDED and result.success,
            "Message": result.message,
            "Pose": result.target_pose,
        }

    def feedback_callback(self, feedback_msg):
        self.get_logger().info(
            f'Detection stage: {feedback_msg.feedback.stage}'
        )

class PlacingClient(Node):

    def __init__(self):
        super().__init__('placing_client')

        self.client = self.create_client(
            Trigger,
            '/trigger_placing_command'
        )

    def call(self, timeout_sec=3.0):
        """
        调用 /trigger_placing_command。

        Returns:
            {
                "Success": bool,
                "Message": str
            }
        """

        if not self.client.wait_for_service(
            timeout_sec=timeout_sec
        ):
            return {
                "Success": False,
                "Message": (
                    "/trigger_placing_command "
                    "service unavailable"
                ),
            }

        request = Trigger.Request()
        future = self.client.call_async(request)
        deadline = time.monotonic() + timeout_sec

        while rclpy.ok() and not future.done():
            rclpy.spin_once(
                self,
                timeout_sec=0.1
            )

            if time.monotonic() >= deadline:
                future.cancel()
                return {
                    "Success": False,
                    "Message": (
                        "/trigger_placing_command "
                        "service timeout"
                    ),
                }

        if not future.done():
            return {
                "Success": False,
                "Message": "ROS shutdown",
            }

        try:
            response = future.result()
        except Exception as error:
            return {
                "Success": False,
                "Message": str(error),
            }
        if response is None:
            return {
                "Success": False,
                "Message": (
                    "/trigger_placing_command "
                    "returned no response"
                ),
            }
        return {
            "Success": response.success,
            "Message": response.message,
        }

# =============================================================================== #
# ROBOT class, to execute any robot movement:

class RBT(Node):

    def __init__(self):
        super().__init__('sn_robot')

        self.operation_mode = self.declare_parameter(
            'operation_mode', 'release', descriptor=ParameterDescriptor(read_only=True),
        ).value
        if self.operation_mode not in ('test', 'release'):
            raise ValueError('operation_mode must be test or release')

        #
        self.supported_actions={
            "move_to_startup_pose",
            "grasp",
            "deliver",
            "grasp_and_deliver",
        }
        self.supported_targets={
            "clip",
            "curved_grasper",
            "forceps",
            "gauze",
            "laparoscopic_scissors",
            "mayo_scissors",
            "needle_holder",
            "straight_grasper",
        }
        self.declare_parameter('use_fixed_grasp_depth', False)  # true：各器具固定 world Z；false：使用深度相机解算的 world Z
        # 各工具固定世界坐标 Z（米）：在这里分别填入标定值。
        fixed_world_z_defaults = {
            "clip": 0.822,
            "curved_grasper": 0.822,
            "forceps": 0.822,
            "gauze": 0.823,
            "laparoscopic_scissors": 0.822,
            "mayo_scissors": 0.816,
            "needle_holder": 0.820,
            "straight_grasper": 0.822,
        }
        self.fixed_world_z_parameters = {
            target: f"{target}_fixed_world_z"
            for target in fixed_world_z_defaults
        }
        for target, default_z in fixed_world_z_defaults.items():
            self.declare_parameter(self.fixed_world_z_parameters[target], default_z)

        self.magnet_targets = {
            "mayo_scissors",
            "needle_holder",
        }
        self.gripper_servo_targets = {
            "curved_grasper",
            "laparoscopic_scissors",
            "straight_grasper",
        }

        self.active_grasp_target = None

        # Initialise /Move and /RobMove Action Clients:
        self.MoveClient = MoveCLIENT()
        self.RobMoveClient = RobMoveCLIENT()
        self.GripperClient = GripperCLIENT()
        self.GraspClient= GraspClient()
        self.PlacingClient = PlacingClient()
        self.EXECUTING = ""

        self.current_joint_positions={}
        self.joint_state_subscription=self.create_subscription(JointState,'/joint_states',self.joint_state_callback,10)

        self.pending_delivery_angle=None
        self.workflow_busy=False

        self.arm_command_subscription=self.create_subscription(
            VoiceOriginWords,
            'arm_command',
            self.arm_command_callback,
            10
        )

        # Initialize ROS2 subscribers
        self.subscription_target_joint_position_ = self.create_subscription(
            Float64MultiArray,
            'target_joint_position',
            self.target_joint_position_callback,
            10
        )

        self.subscription_target_pose_ = self.create_subscription(
            PoseStamped,
            'target_pose',
            self.target_pose_callback,
            10
        )

        self.subscription_reaching_command_ = self.create_subscription(
            ReachingCommand,
            'reaching_command',
            self.reaching_command_callback,
            10
        )

        self.subscription_placing_command_ = self.create_subscription(
            PlacingCommand,
            'placing_command',
            self.placing_command_callback,
            10
        )

        #tool states recorded
        self.tool_records={}

        self.last_delivered_tool=None

        self.current_workflow_tool=None

        self.declare_parameter("release_after_delivery",False)  # 是否在到位且视觉确认接手后自动释放；false 时到位后保持夹持
        # Kept for older launch files; tracking delivery uses camera1 dwell now.
        self.declare_parameter("return_wait_sec",2.0)  # 声明可由 ROS 参数覆盖的配置
        self.return_wait_sec=float(self.get_parameter("return_wait_sec").value)  # 保存return_wait_sec，通过将结果转换为浮点数得到当前值
        self.delivery_requested = False  # 清除递送启动请求标记，避免后续误认为仍在等待自身命令
        self.delivery_tracker = CourseHandTracker(self, self.delivery_finished)
        
        self.grasp_motion = GraspMotion(self, self.delivery_tracker, self.grasp_motion_finished)

        self.held_tool = None
        self.held_world_rotation = None
        self.arm_task = None
        self.arm_task_unknown = False
        self.pending_arm_grasp_pose = None
        self.arm_grasp_tf_deadline = None
        event_qos = QoSProfile(depth=16, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.arm_task_events = self.create_publisher(ArmCommandEvent, 'arm_task/event', event_qos)
        self.motion_uncertain = False
        self.interrupted_id = None
        self.ingress = CommandIngress(self)
        self.GripperClient.ingress = self.ingress
        self.GraspClient.stopping = self.stopping
        self.grasp_started = self.create_publisher(String, '/arm_task/grasp_started', event_qos)
        self.arm_task_timer = self.create_timer(
            0.05, self.poll_arm_task, clock=Clock(clock_type=ClockType.STEADY_TIME)
        )

        self.get_logger().info(f'Node has been initialised. Operation mode: {self.operation_mode}')

    def stopping(self):
        return self.ingress.blocked.is_set()

    def interrupt_workflow(self):
        self.pending_delivery_angle = self.pending_arm_grasp_pose = None
        self.active_grasp_target = None
        self.delivery_requested = False
        if self.grasp_motion.active:
            self.grasp_motion.stop("Stop requested")
        if self.delivery_tracker.active:
            self.delivery_tracker.stop("CANCELED", "Stop requested")
        if not (self.grasp_motion.active or self.delivery_tracker.active or self.EXECUTING):
            self.clear_workflow("CANCELED", "STOP", "收到停止指令")

    def get_or_create_tool_record(self,tool_name):
        if tool_name not in self.tool_records:
            self.tool_records[tool_name]={
                "origin_pose":None,
                "delivery_pose":None,
                "waiting_for_return":False
            }

        return self.tool_records[tool_name]

    def parse_semantic_command(self,text):
        try:
            command=json.loads(text)

        except (json.JSONDecodeError,TypeError) as error:
            self.get_logger().error(
                f"Invalid command JSON: {error}"
            )
            return None

        if not isinstance(command, dict):
            self.get_logger().error(
                "Command Json must be an object"
            )
            return None

        if set(command.keys()) != {
            "action",
            "target",
        }:
            self.get_logger().error(
                "Command must contain exactly "
                "'action' and 'target'"
            )
            return None

        action=command["action"]
        target=command["target"]

        if action not in self.supported_actions:
            self.get_logger().error(
                f"Unsupported action: {action}"
            )
            return None

        target_action={
            "grasp",
            "grasp_and_deliver",
        }

        if action in target_action:
            if (not isinstance(target,str) or target not in self.supported_targets):
                self.get_logger().error(
                    f"Unsupported grasp target: {target}"
                )
                return None

        elif target is not None:
            self.get_logger().error(
                f"Action {action} must use target=null"
            )
            return None

        return {
            "action":action,
            "target":target,
        }
    
    def move_to_startup_pose(self):

        self.get_logger().info('Moving to startup pose...')

        action = Action()
        action.action = "MoveJ"
        action.speed = 0.25

        joints = Joints()
        # joints.joint1 = -180.0
        # joints.joint2 = -60.0
        # joints.joint3 = 60.0
        # joints.joint4 = -90.0
        # joints.joint5 = -90.0
        # joints.joint6 = 0.0
        
        #change the initial position
        joints.joint1 = -180.0
        joints.joint2 = -95.0
        joints.joint3 = 96.0
        joints.joint4 = -95.0
        joints.joint5 = -90.0
        joints.joint6 = 0.0

        action.movej = joints
        result = self.Move_EXECUTE(action)

        if result["Success"]:
            self.get_logger().info(
                "Robot reached the startup pose successfully"
            )
        else:
            self.get_logger().error(
                "Failed to reach startup pose: "
                f'{result["Message"]}'
            )

        return result

    def move_to_safe_retracted_pose(self,target_joint1_degree,target_joint6_degree):

        action=Action()
        action.action="MoveJ"
        action.speed=0.15

        joints=Joints()
        joints.joint1 = target_joint1_degree
        joints.joint2 = SAFE_RETRACTED_JOINTS['joint2']
        joints.joint3 = SAFE_RETRACTED_JOINTS['joint3']
        joints.joint4 = SAFE_RETRACTED_JOINTS['joint4']
        joints.joint5 = SAFE_RETRACTED_JOINTS['joint5']
        joints.joint6 = target_joint6_degree

        action.movej = joints
        self.get_logger().info(
            'Moving robot to safe retracted pose...'
        )
        result = self.Move_EXECUTE(action)
        if not result['Success']:
                self.get_logger().error(
                    'Failed to reach safe retracted pose: '
                    f'{result["Message"]}'
                )

        return result

    def target_joint_position_callback(self, msg):
        if self.stopping():
            return
        if self.workflow_busy or self.delivery_tracker.active:
            self.get_logger().warning('Another workflow owns robot movement')
            return
        self.get_logger().info(f'Received target joint positions: {msg.data}')
        # Here you can add code to process the received joint positions and execute a movement if needed.
        # Define -> Action type + speed:
        ACTION = Action()
        ACTION.action = "MoveJ"
        ACTION.speed = 0.1
        # Intermediate Position for UR3 Robot:
        INPUT = Joints()
        INPUT.joint1 = msg.data[0]
        INPUT.joint2 = msg.data[1]
        INPUT.joint3 = msg.data[2]
        INPUT.joint4 = msg.data[3]
        INPUT.joint5 = msg.data[4]
        INPUT.joint6 = msg.data[5]
        ACTION.movej = INPUT
        # Execute:
        RES = self.Move_EXECUTE(ACTION)
        self.get_logger().info(f'Callback movement executed! Result -> {RES["Message"]}')

    def target_pose_callback(self, msg):  # 定义 target_pose_callback 的处理入口
        if self.stopping():
            return
        if self.workflow_busy or self.delivery_tracker.active:
            self.get_logger().warning('Another workflow owns robot movement')
            return
        self.get_logger().info(f'Received target pose: {msg.pose}')
        # Here you can add code to process the received pose and execute a movement if needed.
        # Define -> MOVEMENT TYPE: (PTP, LIN)
        MovType = "LIN"
        # Define -> SPEED:
        Speed = 0.1
        # Define -> POSE:     
        InputPose = Robpose()
        InputPose.x = msg.pose.position.x
        InputPose.y = msg.pose.position.y
        InputPose.z = msg.pose.position.z
        InputPose.qx = msg.pose.orientation.x
        InputPose.qy = msg.pose.orientation.y
        InputPose.qz = msg.pose.orientation.z
        InputPose.qw = msg.pose.orientation.w
        # Execute:
        RES = self.RobMove_EXECUTE(MovType, Speed, InputPose)
        self.get_logger().info(f'Callback movement executed! Result -> {RES["Message"]}')

    def reaching_command_callback(self, msg):
        if self.stopping():
            return
        if not msg.trigger or self.active_grasp_target is None:
            return
        if self.arm_task is not None:
            return  # Network grasp uses the pose returned by its own detection goal.
        if self.grasp_motion.active or self.delivery_tracker.active:
            self.get_logger().warning('Ignoring reaching command while another movement owns the robot')
            return

        self.start_grasp_motion(msg.target_pose)

    def start_grasp_motion(self, target_pose):
        if self.stopping():
            return
        self.workflow_busy = True
        self.pick_target = self.active_grasp_target
        self.active_grasp_target = None  # Consume exactly one detection for this request.
        pose = deepcopy(target_pose)
        depth_parameter = self.fixed_world_z_parameters.get(self.pick_target)
        if self.get_parameter('use_fixed_grasp_depth').value and depth_parameter is not None:
            pose.pose.position.z = float(self.get_parameter(depth_parameter).value)
        pick_offset = .1 if self.pick_target in self.gripper_servo_targets else .035
        pose.pose.position.z += pick_offset
        # Keep the original 50 mm pre-pick plane for ordinary/magnet tools.
        # Servo tools pick higher, so their clearance plane must also be higher.
        if not self.grasp_motion.start(pose, .015, self.prepare_grasp):
            self.clear_workflow("FAILED", "GRASP_START_FAILED", "抓取规划未能启动")

    def prepare_grasp(self):
        result = self.GripperClient.reset()
        if result['Success']:
            self.held_tool = None
            self.held_world_rotation = None
        if result['Success'] and self.pick_target in self.magnet_targets:
            # Confirm magnet activation before the blended motion, so the arm
            # can pass the clearance waypoint without stopping for a service.
            result = self.GripperClient.magnet()
        return result

    def grasp_motion_finished(self, success, reason):
        if self.stopping():
            self.clear_workflow("CANCELED", "STOP", "抓取中断")
            return
        if not success:
            self.get_logger().error('Grasp motion failed: ' + reason)
            if reason in ("Stop requested", "Robot cancellation requested"):
                self.clear_workflow("CANCELED", "CANCELED", reason)
            else:
                self.clear_workflow("FAILED", "GRASP_FAILED", reason)
            return

        self.get_logger().info(reason)
        if self.grasp_motion.phase == 'lift':
            self.held_world_rotation = self.grasp_motion.startup_rotation
            if self.pending_delivery_angle is not None:
                if not self.execute_delivery(self.pending_delivery_angle):
                    self.clear_workflow()
            else:
                self.complete_grasp()
            return

        if self.pick_target in self.gripper_servo_targets:
            result = self.GripperClient.gripper_servo()
        elif self.pick_target not in self.magnet_targets:
            result = self.GripperClient.grasp()
        else:
            result = {'Success': True}
        if not result['Success']:
            self.get_logger().error('Gripper failed: ' + result['Message'])
            self.clear_workflow("FAILED", "GRIPPER_FAILED", result['Message'])
            return

        self.held_tool = self.pick_target
        self.held_world_rotation = None
        if self.stopping():
            self.clear_workflow("CANCELED", "STOP", "已中断，松爪结果见 STOP 回包")
            return
        if not self.grasp_motion.start_lift():
            self.clear_workflow("FAILED", "LIFT_FAILED", "夹持后未能启动竖直抬升")

    def complete_grasp(self):
        self.get_logger().info('Standalone grasp workflow completed')
        self.clear_workflow(
            "SUCCEEDED", "OK", "抓取流程完成，执行器已确认",
            {"target": self.pick_target, "gripConfirmation": "ACTUATOR_ACK"},
        )

    def placing_command_callback(self, msg):  # 校验工作流占用并启动或取消递送状态机
        if self.stopping():
            return
        if not msg.trigger:  # 明确的 false 启动标记用于请求取消当前递送
            if self.delivery_tracker.active:  # 递送仍占用工作流时，禁止重复启动或由其他回调插入运动
                self.delivery_tracker.stop('CANCELED', 'Placing trigger cleared')  # 收到 trigger=false 时取消当前递送，而不直接释放工作流
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        if self.delivery_tracker.active:  # 递送仍占用工作流时，禁止重复启动或由其他回调插入运动
            self.get_logger().warning(  # 不能用“已激活”掩盖上一次停止尚未确认的原因
                f'Tracking request rejected: state={self.delivery_tracker.state}; '
                + self.delivery_tracker.stop_details(time.monotonic()))  # 返回当前状态与具体阻塞项，不强行清空工作流
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        if self.workflow_busy and not self.delivery_requested:  # 忙碌且不是等待当前工作流自身递送时，拒绝外部启动
            self.get_logger().warning('Another workflow owns the robot')  # 输出当前数据或阶段异常的告警
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        self.workflow_busy = True  # 占用机械臂工作流，阻止其他任务并行启动
        self.delivery_requested = False  # 清除递送启动请求标记，避免后续误认为仍在等待自身命令
        if self.held_tool is not None and self.held_world_rotation is None:
            self.clear_workflow("FAILED", "LIFT_FAILED", "尚未确认抬升和末端回正")
            return
        if not self.delivery_tracker.request_start(msg.target_pose, world_rotation=self.held_world_rotation):  # 无有效首帧时占用工作流静止等手，其他就绪检查失败才清理
            self.get_logger().error('Cannot start course PBVS delivery: check joint feedback, /compute_ik and position action readiness')  # 仅检查课程实机适配所需的反馈、逆解与位置执行接口
            self.clear_workflow()  # 启动无效或当前流程结束，清理抓取和递送状态


    def Move_EXECUTE(self, ACTION):
        return self.run_motion("Move", self.MoveClient, ACTION)

    def RobMove_EXECUTE(self, TYPE, SPEED, POSE):
        return self.run_motion("RobMove", self.RobMoveClient, TYPE, SPEED, POSE)

    def run_motion(self, name, client, *args):
        started = time.monotonic()
        try:
            # Serialize only the asynchronous submit with STOP, never the result wait.
            with self.ingress.lock:
                if self.stopping() or self.motion_uncertain:
                    return dict(Success=False, Canceled=True, Message="Motion inhibited")
                client.goal_handle = None
                self.EXECUTING = name
                RES.update(Success=False, Message="null", Unknown=False, Canceled=False)
                client.send_goal(*args)
            self.wait_for_motion_result(client)
        except Exception as error:
            self.motion_uncertain = True
            RES.update(Success=False, Unknown=True, Message=str(error))
        finally:
            self.EXECUTING = ""
        RES["ExecTime"] = round(time.monotonic() - started, 4)
        return RES.copy()

    def wait_for_motion_result(self, client):
        retry = 0.
        while rclpy.ok() and RES["Message"] == "null":
            rclpy.spin_once(client, timeout_sec=0.02)
            if self.stopping() and client.goal_handle is not None and time.monotonic() >= retry:
                # Also cancel a goal whose acceptance arrived after STOP.
                retry = time.monotonic() + .2
                try:
                    client.goal_handle.cancel_goal_async()
                except Exception as error:
                    self.get_logger().warning(f"Cancel failed: {error}")
            if (self.arm_task is not None or self.stopping()) and RES["Message"] == "null" and not client._action_client.server_is_ready():
                RES.update(Success=False, Unknown=True, Message="运动 Action 服务连接丢失")
        if RES.get("Unknown"):
            self.motion_uncertain = True
        if self.stopping():
            RES.update(Success=False, Canceled=True, Message="Stop requested")

    def CANCEL(self):  # 将异步运动交给各自的状态机取消
        if self.grasp_motion.active:
            self.grasp_motion.stop('Robot cancellation requested')
            return

        if self.delivery_tracker.active:  # 递送仍占用工作流时，禁止重复启动或由其他回调插入运动
            self.delivery_tracker.stop('CANCELED', 'Robot cancellation requested')  # 把原有取消入口交给递送状态机统一处理
            return  # 结束本次回调或阶段处理，等待新的消息或下一控制周期
        
        print('[CLIENT - robot.py]: MOVEMENT CANCEL REQUEST. Stopping robot...')
        
        try:
            if self.EXECUTING == "Move":
                self.MoveClient.goal_handle.cancel_goal_async()
            elif self.EXECUTING =="RobMove":
                self.RobMoveClient.goal_handle.cancel_goal_async()
            else:
                None
        except AttributeError:
            pass
        
        print('[CLIENT - robot.py]: Cancellation requested. Awaiting confirmation.')
        print("")

    def joint_state_callback(self, msg):
        self.current_joint_positions = dict(zip(msg.name, msg.position))


    def get_current_degrees(self,joint_name):
        joint_name=joint_name.lower()
        if joint_name not in (
            self.current_joint_positions
        ):
            self.get_logger().error(
                f'Joint {joint_name} not found in current joint positions'
            )
            return None

        joint1_radians = self.current_joint_positions[joint_name]
        joint1_degrees = math.degrees(joint1_radians)
        return joint1_degrees    

    def start_grasp(self,target,deliver_after_grasp=False,delivery_angle=None):
        if self.workflow_busy:
            self.get_logger().warning(self.workflow_busy_message())  # 抓取入口同样显示实际占用原因
            return False

        self.workflow_busy=True
        self.active_grasp_target=target
        self.grasp_started.publish(String(data=self.arm_task.request_id if self.arm_task else ''))

        if deliver_after_grasp:
            self.pending_delivery_angle=float(delivery_angle)
        else:
            self.pending_delivery_angle=None

        startup_result=self.move_to_startup_pose()
        if not startup_result["Success"]:
            self.finish_motion_failure(startup_result, "STARTUP_POSE_FAILED")
            return False

        grasp_result=self.GraspClient.call(target, return_pose=self.arm_task is not None)
        if not grasp_result["Success"]:
            self.get_logger().error(
                "Failed to trigger grasp detection. "
                f'Result -> {grasp_result["Message"]}'
            )
            self.clear_workflow("FAILED", "DETECTION_FAILED", grasp_result["Message"])
            return False

        self.get_logger().info(
            f"Grasp detection completed for {target}"
        )
        if self.stopping():
            self.interrupt_workflow()
            return False
        if self.arm_task is not None:
            self.pending_arm_grasp_pose = grasp_result["Pose"]
            self.arm_grasp_tf_deadline = time.monotonic() + 1.0
        return True

    def execute_delivery(self, voice_angle):
        self.get_logger().info(f'收到语音指令，机械臂执行递送 angle: {voice_angle}')
        if self.delivery_tracker.cfg['use_start_pose'] or self.held_tool is not None:
            self.get_logger().info('Delivery preparation uses delivery_start_pose_deg and the continuous tracking controller')  # 固定 start_pose 模式不先阻塞执行旧的转腕/收臂动作
            return self.request_tracking_delivery()  # 手已可见则直接追踪，否则途中找手并平滑交接
        
        #move to safe retracted pose

        #here for test, remember to calculate the actual joint1 angle based on the voice_angle and the current joint1 angle
        current_joint1_degree=self.get_current_degrees('shoulder_pan_joint')
        current_joint6_degree=self.get_current_degrees('wrist_3_joint')
        if current_joint1_degree is None:
            self.get_logger().error(
                'Failed to get current joint1 position. '
                'Cannot move to safe retracted pose.'
            )
            return False

        angle_offset = 30
        target_angle = (float(voice_angle) - angle_offset + 180.0) % 360.0 - 180.0

        if target_angle >90 or target_angle <-90:
            self.get_logger().error(
                "rotation limit exceeded, please check the voice_angle"
            )
            return False
        
        preparation_result=self.move_to_safe_retracted_pose(current_joint1_degree,target_angle)
        if not preparation_result['Success']:
            self.get_logger().error(
                'Failed to move to safe retracted pose. '
                f'Result -> {preparation_result["Message"]}'
            )
            return False
        
        return self.request_tracking_delivery()  # 关闭新准备阶段时，仍保留原语音方位收臂准备

    def request_tracking_delivery(self):
        """共用异步递送触发入口，不在这里执行会阻塞视觉交接的运动。"""
        if self.stopping():
            return False
        self.delivery_requested = True  # 标记正在等待本次工作流自己的递送启动命令
        placing_result = self.PlacingClient.call()  # 保存启动递送服务返回结果，通过call得到当前值
        if not placing_result["Success"]:  # 当不满足Success时执行下方分支
                self.delivery_requested = False  # 清除递送启动请求标记，避免后续误认为仍在等待自身命令
                self.get_logger().error(  # 输出导致本次操作失败的错误信息
                    'Placing trigger failed. '  # 使用f"Placing trigger failed. Result -> {placing_result['Message']}"参与当前参数或条件的计算
                    f'Result -> {placing_result["Message"]}'  # 使用Message参与当前参数或条件的计算
                )  # 结束参数填写，完成输出导致本次操作失败的错误信息
                return False  # 拒绝本次启动或指示当前检查未通过

        self.get_logger().info(  # 输出流程状态日志
            'Placing trigger succeeded. '  # 使用f"Placing trigger succeeded. Result -> {placing_result['Message']}"参与当前参数或条件的计算
            f'Result -> {placing_result["Message"]}'  # 使用Message参与当前参数或条件的计算
        )  # 结束参数填写，完成输出流程状态日志
        return True  # 确认会话已开始或当前检查通过

    def publish_arm_task_event(self, request, state, code, message, result=None):
        self.arm_task_events.publish(ArmCommandEvent(
            request_id=request.request_id, state=state, code=code,
            message=message, result_json=json.dumps(result or {}, ensure_ascii=False),
        ))

    def arm_task_callback(self, request):
        if self.stopping():
            self.publish_arm_task_event(request, "CANCELED", "STOP", "停止中")
            return
        if self.workflow_busy or self.arm_task is not None or self.grasp_motion.active or self.delivery_tracker.active:
            self.publish_arm_task_event(request, "REJECTED", "BUSY", "机械臂正在执行其他任务")
            return
        grasp = request.action in {"grasp", "grasp_or_reuse"}
        if not grasp and request.action not in {"move_to_startup_pose", "deliver"}:
            self.publish_arm_task_event(request, "REJECTED", "UNSUPPORTED_ACTION", "本机不支持该动作")
            return
        if (grasp or (request.action == "deliver" and request.target)) and request.target not in self.supported_targets:
            self.publish_arm_task_event(request, "REJECTED", "UNSUPPORTED_TARGET", "工具标识无效")
            return
        if request.action == "move_to_startup_pose" and request.target:
            self.publish_arm_task_event(request, "REJECTED", "INVALID_PARAMS", "该动作要求 target=null")
            return
        if request.action == "deliver":
            # A combined request must still match when delivery actually starts,
            # even in test mode. Plain delivery uses whatever the arm holds.
            if self.held_tool is None and (request.target or self.operation_mode == 'release'):
                self.publish_arm_task_event(request, "REJECTED", "PRECONDITION_FAILED", "本机没有已知的持械记录")
                return
            if request.target and request.target != self.held_tool:
                self.publish_arm_task_event(request, "REJECTED", "PRECONDITION_FAILED",
                                            "当前持械与递送目标不符", {"heldTarget": self.held_tool})
                return
        reuse = request.action == "grasp_or_reuse" and self.held_tool == request.target
        if (reuse or request.action == "deliver") and self.held_tool is not None and self.held_world_rotation is None:
            self.publish_arm_task_event(request, "REJECTED", "NOT_READY", "尚未确认抬升和末端回正")
            return
        if grasp and self.held_tool is not None and not reuse:
            message = "当前持械与目标不符" if self.held_tool != request.target else "本机已有持械记录"
            self.publish_arm_task_event(request, "REJECTED", "PRECONDITION_FAILED", message,
                                        {"heldTarget": self.held_tool})
            return
        if self.motion_uncertain or not self.delivery_tracker.actual_stopped(time.monotonic()):
            self.publish_arm_task_event(request, "REJECTED", "NOT_READY", "本机关节反馈未确认停稳")
            return
        if time.time_ns() // 1_000_000 >= request.expires_at_ms:
            self.publish_arm_task_event(request, "REJECTED", "EXPIRED", "指令已过期")
            return

        self.arm_task = request
        try:
            if request.action == "deliver":
                self.workflow_busy = True
                if not self.delivery_tracker.request_start(
                        release_tool=self.held_tool is not None, world_rotation=self.held_world_rotation):
                    self.clear_workflow("REJECTED", "NOT_READY", "本机视觉递送未就绪")
                    return
            self.publish_arm_task_event(request, "ACCEPTED", "OK", "已受理")
            if reuse:
                self.clear_workflow("SUCCEEDED", "OK", "已持有目标器械，跳过抓取",
                                    {"target": self.held_tool, "gripConfirmation": "HELD_RECORD"})
            elif grasp:
                self.start_grasp(request.target)
            elif request.action == "move_to_startup_pose":
                self.workflow_busy = True
                result = self.move_to_startup_pose()
                if result["Success"]:
                    self.clear_workflow("SUCCEEDED", "OK", "已到达启动姿态", {"preset": "startup_pose"})
                else:
                    self.finish_motion_failure(result, "MOTION_FAILED")
        except Exception as error:
            self.get_logger().error(f"Arm task failed unexpectedly: {error}")
            self.mark_arm_task_unknown(str(error))

    def poll_arm_task(self):
        if self.stopping():
            self.ingress.poll()
            return
        if self.arm_task is None:
            return
        if self.grasp_motion.state == "FAULT" or self.delivery_tracker.state == "FAULT":
            self.mark_arm_task_unknown("控制层暂未确认机械臂或夹爪停止状态")
        pose = self.pending_arm_grasp_pose
        if pose is None:
            return
        if not pose.header.frame_id:
            self.clear_workflow("FAILED", "DETECTION_FAILED", "检测结果缺少抓取坐标系")
            return
        try:
            transform = self.delivery_tracker.tf_buffer.lookup_transform(
                "world", pose.header.frame_id, Time.from_msg(pose.header.stamp)
            )
        except TransformException:
            if time.monotonic() >= self.arm_grasp_tf_deadline:
                self.clear_workflow("FAILED", "TF_UNAVAILABLE", "抓取位姿的 TF 未就绪")
            return
        self.pending_arm_grasp_pose = None
        try:
            world_pose = do_transform_pose_stamped(pose, transform)
        except ValueError as error:
            self.clear_workflow("FAILED", "INVALID_GRASP_POSE", str(error))
            return
        self.start_grasp_motion(world_pose)

    def delivery_finished(self):
        outcome, message = self.delivery_tracker.stop_outcome
        if outcome == "SUCCEEDED":
            self.held_tool = None
            self.held_world_rotation = None
            self.clear_workflow("SUCCEEDED", "OK", message, {"outcome": "RELEASED"})
        elif outcome == "ARRIVED":
            result = "ARRIVED_HOLDING" if self.delivery_tracker.release_tool else "ARRIVED_NO_RELEASE"
            self.clear_workflow("SUCCEEDED", "OK", message, {"outcome": result})
        elif outcome == "CANCELED":
            self.clear_workflow("CANCELED", "CANCELED", message)
        else:
            self.clear_workflow("FAILED", "DELIVERY_FAILED", message)

    def finish_motion_failure(self, result, code):
        if result.get("Unknown") and self.arm_task is not None:
            self.mark_arm_task_unknown(result["Message"])
        elif result.get("Canceled"):
            self.clear_workflow("CANCELED", "CANCELED", result["Message"])
        else:
            self.clear_workflow("FAILED", code, result["Message"])

    def mark_arm_task_unknown(self, message):
        if self.arm_task is not None and not self.arm_task_unknown:
            self.workflow_busy = True
            self.arm_task_unknown = True
            self.publish_arm_task_event(self.arm_task, "UNKNOWN", "OUTCOME_UNKNOWN", message)

    def clear_workflow(self, state="FAILED", code="CONTROL_FAILED", message="控制流程结束", result=None):
        task = self.arm_task
        if task is not None and self.stopping():
            self.interrupted_id = task.request_id
            state, code, message, result = "CANCELED", "STOP", "已中断，停稳结果见 STOP 回包", None
        self.arm_task = None
        self.arm_task_unknown = False
        self.pending_arm_grasp_pose = None
        self.arm_grasp_tf_deadline = None
        self.active_grasp_target = None  # 清除本次抓取目标记录
        self.pending_delivery_angle = None  # 清除抓取后待递送的角度
        self.workflow_busy = False  # 确认当前流程结束后解除工作流占用
        self.delivery_requested = False  # 清除递送启动请求标记，避免后续误认为仍在等待自身命令
        if task is not None:
            self.publish_arm_task_event(task, state, code, message, result)

    def workflow_busy_message(self):
        """显示真正占用机械臂的阶段，不用通用 busy 文本掩盖递送故障。"""
        grasp = getattr(self, 'grasp_motion', None)
        if grasp is not None and grasp.active:
            return f'Robot workflow busy: grasp motion state={grasp.state}'
        tracker = self.delivery_tracker
        if tracker.active:
            return f'Robot workflow busy: delivery state={tracker.state}; ' + tracker.stop_details(time.monotonic())  # 输出未完成目标和实际停稳证据
        return (f'Robot workflow busy: delivery state={tracker.state}, '
                f'delivery_requested={self.delivery_requested}, grasp_target={self.active_grasp_target}')  # 还在抓取或等待递送启动消息


    def arm_command_callback(self, msg):
        if getattr(self, "ingress", None) and self.stopping():
            return
        command=self.parse_semantic_command(msg.voice_words)
        if command is None:
            self.get_logger().warn("command is None, please check the command type...")
            return 

        self.get_logger().info(
            f"Parsed command: {command}"
)
        action=command["action"]
        target=command["target"]

        voice_angle = msg.voice_origin_angle

        if action == 'move_to_startup_pose':
            if self.workflow_busy:
                self.get_logger().warning(self.workflow_busy_message())  # 区分正在递送、停止确认和其他业务
                return
            self.get_logger().info('收到语音指令，机械臂移动到初始姿态')
            self.move_to_startup_pose()
            return

        if action == 'grasp':
            self.get_logger().info('收到语音指令，机械臂执行抓取')
            self.start_grasp(target=target,deliver_after_grasp=False)

            return
        if action == 'deliver':
            if self.workflow_busy:
                self.get_logger().warning(self.workflow_busy_message())  # 保持拒绝重复运动，同时给出真正阻塞原因
                return

            self.workflow_busy=True
            delivery_triggered=self.execute_delivery(voice_angle)
            if not delivery_triggered:
                self.clear_workflow()

            return
        if action == "grasp_and_deliver":
            self.start_grasp(
                target=target,
                deliver_after_grasp=True,
                delivery_angle=voice_angle,
            )
            return
        

def main(args=None):
    rclpy.init(args=args)
    client = RBT()
    
    client.ingress.thread.start()
    # Blocking service/action clients use the global executor in spin_once.
    executor = rclpy.executors.SingleThreadedExecutor()
    try:
        rclpy.spin(client, executor=executor)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        client.ingress.close()
        executor.shutdown()
        client.destroy_node()
        rclpy.try_shutdown()

if __name__ == '__main__':
    main()
