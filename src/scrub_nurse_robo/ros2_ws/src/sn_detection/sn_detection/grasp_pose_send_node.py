#!/usr/bin/env python3
import rclpy
from rclpy.node import Node
from sn_control_interfaces.msg import ReachingCommand
from geometry_msgs.msg import PoseStamped

from tf2_ros import TransformException
from tf2_ros.buffer import Buffer
from tf2_ros.transform_listener import TransformListener
from geometry_msgs.msg import TransformStamped

import numpy as np
import tf_transformations

class GraspPoseSendNode(Node):

    def __init__(self):
        super().__init__("grasp_pose_send_node")

        self.reaching_command_publisher_ = self.create_publisher(
            ReachingCommand,
            'reaching_command',
            10)
        
        self.instrument_posestamped_subscriber_ = self.create_subscription(
            PoseStamped,
            'target_grasp_pose',
            self.instrument_posestamped_callback,
            10
        )

        self.tf_buffer_ = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer_, self)

    def instrument_posestamped_callback(self, msg):
        self.get_logger().info('instrument grasp pose received')
        matrix_2 = self.pose_stamped_to_4x4(msg)

        try:
            # target_frame = "camera1_color_optical_frame"   # Frame you want to transform TO
            # source_frame = "world"                         # Frame you want to transform FROM
            timeout = rclpy.duration.Duration(seconds=0.1)  # Timeout for lookup

            # Lookup the latest transform between source and target frames
            transform: TransformStamped = self.tf_buffer_.lookup_transform(
                "world",
                "camera1_color_optical_frame",
                rclpy.time.Time(),  # Use latest available transform
                timeout
            )
            print(transform.transform.translation.y)
            # Extract and print transform data (translation + rotation)
            self.get_logger().info(
                f"  Translation (x,y,z): "
                f"{transform.transform.translation.x:.2f}, "
                f"{transform.transform.translation.y:.2f}, "
                f"{transform.transform.translation.z:.2f}\n"
                f"  Rotation (x,y,z,w): "
                f"{transform.transform.rotation.x:.2f}, "
                f"{transform.transform.rotation.y:.2f}, "
                f"{transform.transform.rotation.z:.2f}, "
                f"{transform.transform.rotation.w:.2f}"
            )
            matrix_1 = self.transform_stamped_to_4x4(transform)
            print(np.round(matrix_1, decimals=3))

            matrix_total = matrix_1 @ matrix_2
            print(np.round(matrix_2, decimals=3))
            print(np.round(matrix_total, decimals=3))

            reaching_command = ReachingCommand()
            reaching_command.target_pose = self.matrix_4x4_to_pose_stamped(matrix_total, 'world', self.get_clock().now())
            reaching_command.trigger = True
            self.reaching_command_publisher_.publish(reaching_command)

        except Exception as e:
            # Handle common TF errors (e.g., frame not found, transform unavailable)
            self.get_logger().warn(f"Could not get transform: {str(e)}")

    def transform_stamped_to_4x4(self, transform: TransformStamped) -> np.ndarray:
        """
        Convert a ROS2 TransformStamped message to a 4x4 NumPy homogeneous matrix.
        The matrix format is:
        [ R11 R12 R13 Tx ]
        [ R21 R22 R23 Ty ]
        [ R31 R32 R33 Tz ]
        [  0   0   0   1 ]
        where R = rotation matrix, T = translation vector
        """
        # 1. Extract quaternion (x, y, z, w) from the transform
        q = [
            transform.transform.rotation.x,
            transform.transform.rotation.y,
            transform.transform.rotation.z,
            transform.transform.rotation.w
        ]
        # 2. Convert quaternion to 4x4 rotation matrix (identity + rotation)
        rot_matrix = tf_transformations.quaternion_matrix(q)
        # 3. Extract translation (x, y, z) and update the rotation matrix
        t = [
            transform.transform.translation.x,
            transform.transform.translation.y,
            transform.transform.translation.z
        ]
        print(t)
        print(transform.transform.translation.y)
        rot_matrix[:3, 3] = t  # Set translation in the last column of the matrix
        # Convert to NumPy array (float64 for precision)
        homogeneous_matrix = np.array(rot_matrix, dtype=np.float64)
        return homogeneous_matrix

    def pose_stamped_to_4x4(self, pose_stamped: PoseStamped) -> np.ndarray:
        """
        Convert ROS2 geometry_msgs/PoseStamped to a 4x4 NumPy homogeneous matrix.
        Matrix format (standard for robotics):
        [ R11 R12 R13 Tx ]  # R = rotation matrix, T = translation (position)
        [ R21 R22 R23 Ty ]
        [ R31 R32 R33 Tz ]
        [  0   0   0   1 ]
        """
        # 1. Extract position (translation) from PoseStamped
        position = pose_stamped.pose.position
        tx, ty, tz = position.x, position.y, position.z
        # 2. Extract quaternion (x,y,z,w) from PoseStamped (ROS2 standard order)
        quaternion = pose_stamped.pose.orientation
        qx, qy, qz, qw = quaternion.x, quaternion.y, quaternion.z, quaternion.w
        # 3. Convert quaternion to 4x4 rotation matrix (starts with identity)
        rot_matrix = tf_transformations.quaternion_matrix([qx, qy, qz, qw])
        # 4. Insert translation into the rotation matrix (last column, rows 0-2)
        rot_matrix[:3, 3] = [tx, ty, tz]
        # 5. Convert to NumPy array (float64 for precision in robotics)
        homogeneous_matrix = np.array(rot_matrix, dtype=np.float64)
        return homogeneous_matrix

    def matrix_4x4_to_pose_stamped(self, matrix: np.ndarray, frame_id: str, timestamp) -> PoseStamped:
        """
        Convert a 4x4 NumPy homogeneous matrix to ROS2 PoseStamped message.
        Args:
            matrix: 4x4 NumPy array (homogeneous transform: [R | T; 0 0 0 1])
            frame_id: ROS2 frame ID for the pose (e.g., "base_link")
            timestamp: ROS2 Time object (e.g., node.get_clock().now())
        Returns:
            PoseStamped message with position (from T) and orientation (from R → quaternion)
        """
        # Validate input matrix (must be 4x4)
        if matrix.shape != (4, 4):
            raise ValueError(f"Matrix must be 4x4 (got {matrix.shape})")
        # 1. Extract translation (Tx, Ty, Tz) from the last column of the matrix
        translation = matrix[:3, 3]  # Shape: (3,) → [x, y, z]
        # 2. Extract 3x3 rotation matrix from the top-left of the 4x4 matrix
        rotation_matrix = matrix[:3, :3]  # Shape: (3,3)
        # 3. Convert rotation matrix to quaternion (x, y, z, w) (ROS2 standard order)
        quaternion = tf_transformations.quaternion_from_matrix(matrix)
        # 4. Build PoseStamped message
        pose_stamped = PoseStamped()        
        # Set header (frame ID + timestamp)
        pose_stamped.header.frame_id = frame_id
        pose_stamped.header.stamp = timestamp.to_msg()  # Convert Time object to ROS2 Time message
        # Set position (from translation)
        pose_stamped.pose.position.x = translation[0]
        pose_stamped.pose.position.y = translation[1]
        pose_stamped.pose.position.z = translation[2]
        # Set orientation (from quaternion: x,y,z,w)
        pose_stamped.pose.orientation.x = quaternion[0]
        pose_stamped.pose.orientation.y = quaternion[1]
        pose_stamped.pose.orientation.z = quaternion[2]
        pose_stamped.pose.orientation.w = quaternion[3]
        return pose_stamped

def main(args=None):
    rclpy.init(args=args)
    node = GraspPoseSendNode()
    rclpy.spin(node)
    rclpy.shutdown()

if __name__ == "__main__":
    main()