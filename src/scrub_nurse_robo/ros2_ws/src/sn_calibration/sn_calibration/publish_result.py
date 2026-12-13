"""显式发布已导出的挂载结果；默认使用新的诊断子帧，不覆盖原相机 TF。"""
from pathlib import Path

import rclpy
from rclpy.node import Node
from geometry_msgs.msg import TransformStamped
from scipy.spatial.transform import Rotation
from tf2_ros import StaticTransformBroadcaster
import yaml

from .geometry import transform
from .results import calibration_mode


class ResultPublisher(Node):
    def __init__(self):
        super().__init__('sn_calibration_result')
        self.declare_parameter('result_file', '')
        self.declare_parameter('child_frame', 'camera1_calibrated_link')
        path = Path(self.get_parameter('result_file').value).expanduser()
        result = yaml.safe_load(path.read_text(encoding='utf-8'))
        if result.get('units') != 'm' or result.get('schema_version') != 1:
            raise ValueError('Unsupported result schema/units')
        mode = calibration_mode(result)
        mount = result.get('ros_mount')
        if not mount:
            key = 'T_bc' if mode == 'eye_to_hand' else 'T_gc'
            raise ValueError('Dataset has no camera_link->optical internal TF; only ' + key + ' was exported')
        matrix = transform(mount['matrix'])
        child = self.get_parameter('child_frame').value
        if not child or child == mount['parent_frame']:
            raise ValueError('Invalid child_frame')
        msg = TransformStamped()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.header.frame_id, msg.child_frame_id = mount['parent_frame'], child
        msg.transform.translation.x, msg.transform.translation.y, msg.transform.translation.z = map(float, matrix[:3, 3])
        q = Rotation.from_matrix(matrix[:3, :3]).as_quat()
        msg.transform.rotation.x, msg.transform.rotation.y, msg.transform.rotation.z, msg.transform.rotation.w = map(float, q)
        self.broadcaster = StaticTransformBroadcaster(self)
        self.broadcaster.sendTransform(msg)
        self.get_logger().info('Publishing ' + msg.header.frame_id + ' -> ' + child)


def main(args=None):
    rclpy.init(args=args)
    node = None
    try:
        node = ResultPublisher()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()
