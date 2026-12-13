#!/usr/bin/python3

# This CLIENT executes Robot Movements, by calling the following ROS2 Actions:
#   - /Robmove allows the user to move the robot to a specific End-Effector pose. 
#   - /Move allows the user to execute a specific robot movement: Cartesian-Space, Joint-Space, Single Joint, Rotation... 

# ===== IMPORT REQUIRED COMPONENTS ===== #
# System:
import time
# Required to include ROS2 and its components:
import rclpy
from rclpy.node import Node
from rclpy.action import ActionClient
# Import /Move and /RobMove ROS2 Actions:
from sn_data.action import Move
from sn_data.action import Robmove

from std_msgs.msg import Float64MultiArray
from geometry_msgs.msg import PoseStamped
from sn_data.msg._robpose import Robpose

from sn_data.msg import Action
from sn_data.msg import Joint
from sn_data.msg import Joints
from sn_data.msg import Xyz
from sn_data.msg import Xyzypr
from sn_data.msg import Ypr

from sn_control_interfaces.msg import ReachingCommand

# Global Variable -> RES:
RES = {}
RES["Success"] = False
RES["Message"] = "null"
RES["ExecTime"] = -1.0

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
        
        self.goal_handle = future.result()

        if not self.goal_handle.accepted:
            print('[CLIENT - robot.py]: RobMove ACTION CALL -> GOAL has been REJECTED.')
            return
        
        print('[CLIENT - robot.py]: RobMove ACTION CALL -> GOAL has been ACCEPTED.')

        self._get_result_future = self.goal_handle.get_result_async()
        self._get_result_future.add_done_callback(self.get_result_callback)

    def get_result_callback(self, future):
        
        global RES
        
        RESULT = future.result().result
        RES["Success"] = RESULT.success  
        RES["Message"] = RESULT.message 
        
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
        
        self.goal_handle = future.result()

        if not self.goal_handle.accepted:
            print('[CLIENT - robot.py]: Move ACTION CALL -> GOAL has been REJECTED.')
            return
        
        print('[CLIENT - robot.py]: Move ACTION CALL -> GOAL has been ACCEPTED.')

        self._get_result_future = self.goal_handle.get_result_async()
        self._get_result_future.add_done_callback(self.get_result_callback)

    def get_result_callback(self, future):
        
        global RES
        
        RESULT = future.result().result  
        RES["Message"] = RESULT.result 

        if "FAILED" in RES["Message"]:
            RES["Success"] = False
        else:
            RES["Success"] = True
            
# =============================================================================== #
# ROBOT class, to execute any robot movement:

class RBT(Node):

    def __init__(self):
        super().__init__('sn_robot')
        # Initialise /Move and /RobMove Action Clients:
        self.MoveClient = MoveCLIENT()
        self.RobMoveClient = RobMoveCLIENT()

        self.EXECUTING = ""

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
        
        self.get_logger().info('Node has been initialised.')



    def target_joint_position_callback(self, msg):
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



    def target_pose_callback(self, msg):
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
        self.get_logger().info(f'Received reaching command: {msg}')
        # Here you can add code to process the received reaching command and execute a movement if needed.
        if msg.trigger:            
            '''
                1. Move to pre-pick
            '''
            time.sleep(2)
            print("")
            print("")
            print("")
            self.get_logger().info('----------------------')
            self.get_logger().info('Performing 1st step...')
            # Define -> MOVEMENT TYPE: (PTP, LIN)
            MovType = "PTP"
            # Define -> SPEED:
            Speed = 0.1
            # Define -> POSE:     
            InputPose = Robpose()
            InputPose.x = msg.target_pose.pose.position.x
            InputPose.y = msg.target_pose.pose.position.y
            InputPose.z = msg.target_pose.pose.position.z + 0.1
            InputPose.qx = msg.target_pose.pose.orientation.x
            InputPose.qy = msg.target_pose.pose.orientation.y
            InputPose.qz = msg.target_pose.pose.orientation.z
            InputPose.qw = msg.target_pose.pose.orientation.w
            # Execute:
            RES = self.RobMove_EXECUTE(MovType, Speed, InputPose)
            time.sleep(2)
            self.get_logger().info(f'Reaching command executed! Result -> {RES["Message"]}')
            if RES["Success"]:
                self.get_logger().info('1st step finished, performing 2nd step...')
            else:
                self.get_logger().error(f'1st step failed! Result -> {RES["Message"]}')
                return
            self.get_logger().info('----------------------')
            '''
                2. Approach to pick
            '''
            time.sleep(2)
            print("")
            print("")
            print("")
            self.get_logger().info('----------------------')
            self.get_logger().info('Performing 2nd step...')
            # Define -> MOVEMENT TYPE: (PTP, LIN)
            MovType = "LIN"
            # Define -> SPEED:
            Speed = 0.1
            # Define -> POSE:     
            InputPose = Robpose()
            InputPose.x = msg.target_pose.pose.position.x
            InputPose.y = msg.target_pose.pose.position.y
            InputPose.z = msg.target_pose.pose.position.z - 0.02
            InputPose.qx = msg.target_pose.pose.orientation.x
            InputPose.qy = msg.target_pose.pose.orientation.y
            InputPose.qz = msg.target_pose.pose.orientation.z
            InputPose.qw = msg.target_pose.pose.orientation.w
            # Execute:
            RES = self.RobMove_EXECUTE(MovType, Speed, InputPose)
            time.sleep(2)
            self.get_logger().info(f'Reaching command executed! Result -> {RES["Message"]}')
            if RES["Success"]:
                self.get_logger().info('2nd step finished, performing 3rd step...')
            else:
                self.get_logger().error(f'2nd step failed! Result -> {RES["Message"]}')
                return
            self.get_logger().info('----------------------')
            '''
                3. Lift to pre-pick
            '''
            time.sleep(2)
            print("")
            print("")
            print("")
            self.get_logger().info('----------------------')
            self.get_logger().info("Performing 3rd step...")
            # Define -> MOVEMENT TYPE: (PTP, LIN)
            MovType = "LIN"
            # Define -> SPEED:
            Speed = 0.1
            # Define -> POSE:     
            InputPose = Robpose()
            InputPose.x = msg.target_pose.pose.position.x
            InputPose.y = msg.target_pose.pose.position.y
            InputPose.z = msg.target_pose.pose.position.z + 0.1
            InputPose.qx = msg.target_pose.pose.orientation.x
            InputPose.qy = msg.target_pose.pose.orientation.y
            InputPose.qz = msg.target_pose.pose.orientation.z
            InputPose.qw = msg.target_pose.pose.orientation.w
            # Execute:
            RES = self.RobMove_EXECUTE(MovType, Speed, InputPose)
            time.sleep(2)
            self.get_logger().info(f'Reaching command executed! Result -> {RES["Message"]}')
            if RES["Success"]:
                self.get_logger().info("3rd step finished, performing 4th step...")
            else:
                self.get_logger().error(f'3rd step failed! Result -> {RES["Message"]}')
                return
            self.get_logger().info('----------------------')
            '''
                4. Move to ready-to-place
            '''
            time.sleep(2)
            print("")
            print("")
            print("")
            self.get_logger().info('----------------------')
            self.get_logger().info('Performing 4th step...')
            # Define -> Action type + speed:
            ACTION = Action()
            ACTION.action = "MoveJ"
            ACTION.speed = 0.1
            # Intermediate Position for UR3 Robot:
            INPUT = Joints()
            INPUT.joint1 = -45.0
            INPUT.joint2 = -60.0
            INPUT.joint3 = 60.0
            INPUT.joint4 = -90.0
            INPUT.joint5 = -90.0
            INPUT.joint6 = 0.0
            ACTION.movej = INPUT
            # Execute:
            RES = self.Move_EXECUTE(ACTION)
            time.sleep(2)
            self.get_logger().info(f'Reaching command executed! Result -> {RES["Message"]}')
            if RES["Success"]:
                self.get_logger().info('4th step finished, performing 5th step...')
            else:
                self.get_logger().error(f'4th step failed! Result -> {RES["Message"]}')
                return
            self.get_logger().info('----------------------')




    def Move_EXECUTE(self, ACTION):

        global RES
        self.EXECUTING = "Move"
        
        T_start = time.time()

        # Initialise RES:
        RES["Success"] = False
        RES["Message"] = "null"
        RES["ExecTime"] = -1.0
        
        self.MoveClient.send_goal(ACTION)
        while rclpy.ok():
            rclpy.spin_once(self.MoveClient)

            if (RES["Message"] != "null"):
                break

        print('[CLIENT - robot.py]: Move ACTION EXECUTED -> Result: ' + RES["Message"])
        print("")
        
        T_end = time.time()
        T = round((T_end - T_start), 4)
        RES["ExecTime"] = T

        self.EXECUTING = ""
        return(RES)

    def RobMove_EXECUTE(self, TYPE, SPEED, POSE):

        global RES
        self.EXECUTING = "RobMove"
        
        T_start = time.time()

        # Initialise RES:
        RES["Success"] = False
        RES["Message"] = "null"
        RES["ExecTime"] = -1.0

        self.RobMoveClient.send_goal(TYPE, SPEED, POSE)
        while rclpy.ok():
            rclpy.spin_once(self.RobMoveClient)

            if (RES["Message"] != "null"):
                break

        print('[CLIENT - robot.py]: RobMove ACTION EXECUTED -> Result: ' + RES["Message"])
        print("")
        
        T_end = time.time()
        T = round((T_end - T_start), 4)
        RES["ExecTime"] = T

        self.EXECUTING = ""
        return(RES)
    
    def CANCEL(self):
        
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
        
        print('[CLIENT - robot.py]: MOVEMENT CANCEL REQUEST. Robot stopped.')
        print("")


def main(args=None):
    rclpy.init(args=args)
    client = RBT()
    
    rclpy.spin(client)

    # Destroy the node explicitly
    client.destroy_node()
    rclpy.shutdown()

if __name__ == '__main__':
    main()