#!/usr/bin/env python3
from ament_index_python.packages import get_package_share_directory
import csv
import time
from pathlib import Path

import cv2
import message_filters
import rclpy
import yaml
from builtin_interfaces.msg import Duration
from control_msgs.action import FollowJointTrajectory
from cv_bridge import CvBridge
from rclpy.action import ActionClient
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import Image
from std_srvs.srv import Trigger
from trajectory_msgs.msg import JointTrajectoryPoint


class ImageCaptureNode(Node):
    def __init__(self):
        super().__init__("image_capture")

        # 可通过 ROS 参数覆盖
        self.declare_parameter(
            "color_topic",
            "/camera/camera1/color/image_raw"
        )
        self.declare_parameter(
            "depth_topic",
            "/camera/camera1/aligned_depth_to_color/image_raw"
        )
        self.declare_parameter(
            "trajectory_action",
            "/scaled_joint_trajectory_controller/follow_joint_trajectory"
        )
        self.declare_parameter("viewpoints_file", str(Path(get_package_share_directory("image_capture")) / "config/viewpoints.yaml"))
        self.declare_parameter("output_root", str(Path.home() / "tool_dataset"))
        self.declare_parameter("save_depth", True)
        self.declare_parameter("save_every_n", 20)
        self.declare_parameter("sync_slop", 1.0)

        self.color_topic = self.get_parameter(
            "color_topic"
        ).get_parameter_value().string_value
        self.depth_topic = self.get_parameter(
            "depth_topic"
        ).get_parameter_value().string_value
        self.action_name = self.get_parameter(
            "trajectory_action"
        ).get_parameter_value().string_value
        self.output_root = Path(self.get_parameter(
            "output_root"
        ).get_parameter_value().string_value)
        self.save_depth = self.get_parameter(
            "save_depth"
        ).get_parameter_value().bool_value
        self.save_every_n = self.get_parameter(
            "save_every_n"
        ).get_parameter_value().integer_value
        if self.save_every_n < 1:
            raise ValueError("save_every_n must be at least 1")
        self.sync_slop = self.get_parameter(
            "sync_slop"
        ).get_parameter_value().double_value
        if self.sync_slop <= 0.0:
            raise ValueError("sync_slop must be greater than 0")

        config_path = self.get_parameter(
            "viewpoints_file"
        ).get_parameter_value().string_value

        with open(config_path, "r") as f:
            config = yaml.safe_load(f)

        self.joint_names = config["joint_names"]
        self.viewpoints = config["viewpoints"]

        self.bridge = CvBridge()
        self.recording = False
        self.running = False
        self.current_index = 0
        self.frame_id = 0
        self.current_goal_handle = None
        self.dwell_timer = None

        self.trial_dir = None
        self.color_dir = None
        self.depth_dir = None
        self.csv_file = None
        self.csv_writer = None

        self.received_color_frames = 0

        if self.save_depth:
            # Both images are delivered to rgbd_callback as a time-matched pair,
            # so matching filenames always identify matching RGB and depth frames.
            self.color_sub = message_filters.Subscriber(
                self, Image, self.color_topic, qos_profile=qos_profile_sensor_data
            )
            self.depth_sub = message_filters.Subscriber(
                self, Image, self.depth_topic, qos_profile=qos_profile_sensor_data
            )
            self.rgbd_sync = message_filters.ApproximateTimeSynchronizer(
                [self.color_sub, self.depth_sub], queue_size=20,
                slop=self.sync_slop
            )
            self.rgbd_sync.registerCallback(self.rgbd_callback)
        else:
            self.color_sub = self.create_subscription(
                Image,
                self.color_topic,
                self.color_callback,
                qos_profile_sensor_data,
            )

        self.trajectory_client = ActionClient(
            self,
            FollowJointTrajectory,
            self.action_name,
        )

        self.start_service = self.create_service(
            Trigger,
            "image_capture/start",
            self.start_callback,
        )

        self.stop_service = self.create_service(
            Trigger,
            "image_capture/stop",
            self.stop_callback,
        )

        self.get_logger().info(
            "节点已启动。调用 /image_capture/start 开始采集。"
        )
        if self.save_depth:
            self.get_logger().info(
                f"RGB-D 同步窗口：{self.sync_slop:.3f} 秒。"
            )

    def create_trial_directory(self):
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        self.trial_dir = self.output_root / f"trial_{timestamp}"
        self.color_dir = self.trial_dir / "color"
        self.depth_dir = self.trial_dir / "depth"

        self.color_dir.mkdir(parents=True, exist_ok=True)
        if self.save_depth:
            self.depth_dir.mkdir(parents=True, exist_ok=True)

        self.csv_file = open(
            self.trial_dir / "frames.csv",
            "w",
            newline=""
        )
        self.csv_writer = csv.writer(self.csv_file)
        self.csv_writer.writerow([
            "frame_id",
            "ros_stamp_sec",
            "ros_stamp_nanosec",
            "color_file",
            "depth_file",
            "viewpoint_name",
        ])

    def start_callback(self, request, response):
        del request

        if self.running:
            response.success = False
            response.message = "采集任务已经在运行。"
            return response

        if not self.trajectory_client.wait_for_server(timeout_sec=5.0):
            response.success = False
            response.message = (
                f"未找到轨迹控制 action：{self.action_name}"
            )
            return response

        self.create_trial_directory()
        self.running = True
        self.recording = True
        self.current_index = 0
        self.frame_id = 0
        self.received_color_frames = 0

        self.get_logger().info(
            f"开始采集，输出目录：{self.trial_dir}"
        )
        self.move_to_next_viewpoint()

        response.success = True
        response.message = "已开始采集和机械臂运动。"
        return response

    def stop_callback(self, request, response):
        del request

        self.running = False
        self.recording = False

        if self.dwell_timer is not None:
            self.dwell_timer.cancel()
            self.dwell_timer = None

        if self.current_goal_handle is not None:
            self.current_goal_handle.cancel_goal_async()

        self.close_trial()

        response.success = True
        response.message = "已请求停止采集和当前轨迹。"
        self.get_logger().warn(response.message)
        return response

    def move_to_next_viewpoint(self):
        if not self.running:
            return

        if self.current_index >= len(self.viewpoints):
            self.get_logger().info("所有拍摄位置已完成。")
            self.running = False
            self.recording = False
            self.close_trial()
            return

        view = self.viewpoints[self.current_index]

        goal = FollowJointTrajectory.Goal()
        goal.trajectory.joint_names = self.joint_names

        point = JointTrajectoryPoint()
        point.positions = [float(v) for v in view["joints"]]

        duration = float(view.get("move_seconds", 5.0))
        point.time_from_start = Duration(
            sec=int(duration),
            nanosec=int((duration % 1.0) * 1e9),
        )

        goal.trajectory.points = [point]

        self.get_logger().info(
            f"移动至 {view['name']}；运动期间正在录制。"
        )

        future = self.trajectory_client.send_goal_async(goal)
        future.add_done_callback(self.goal_response_callback)

    def goal_response_callback(self, future):
        if not self.running:
            return

        goal_handle = future.result()
        if not goal_handle.accepted:
            self.get_logger().error("轨迹被控制器拒绝，停止任务。")
            self.running = False
            self.recording = False
            self.close_trial()
            return

        self.current_goal_handle = goal_handle
        result_future = goal_handle.get_result_async()
        result_future.add_done_callback(self.goal_result_callback)

    def goal_result_callback(self, future):
        if not self.running:
            return

        result = future.result().result
        view = self.viewpoints[self.current_index]

        if result.error_code != 0:
            self.get_logger().error(
                f"轨迹执行失败，错误码：{result.error_code}"
            )
            self.running = False
            self.recording = False
            self.close_trial()
            return

        dwell = float(view.get("dwell_seconds", 1.0))
        self.get_logger().info(
            f"已到达 {view['name']}，继续拍摄 {dwell:.1f} 秒。"
        )

        # 到达拍摄点后继续记录，然后移向下一个点
        self.dwell_timer = self.create_timer(
            dwell,
            self.finish_current_viewpoint,
        )

    def finish_current_viewpoint(self):
        if self.dwell_timer is not None:
            self.dwell_timer.cancel()
            self.dwell_timer = None

        if not self.running:
            return

        self.current_index += 1
        self.move_to_next_viewpoint()

    def color_callback(self, msg):
        if not self.recording or self.trial_dir is None:
            return

        self.received_color_frames += 1
        if self.received_color_frames % self.save_every_n != 0:
            return

        try:
            image = self.bridge.imgmsg_to_cv2(
                msg,
                desired_encoding="bgr8"
            )
        except Exception as e:
            self.get_logger().error(f"彩色图转换失败：{e}")
            return

        filename = f"{self.frame_id:06d}.jpg"
        cv2.imwrite(
            str(self.color_dir / filename),
            image,
            [cv2.IMWRITE_JPEG_QUALITY, 95],
        )

        view_name = "unknown"
        if self.current_index < len(self.viewpoints):
            view_name = self.viewpoints[self.current_index]["name"]

        self.csv_writer.writerow([
            self.frame_id,
            msg.header.stamp.sec,
            msg.header.stamp.nanosec,
            f"color/{filename}",
            "",
            view_name,
        ])

        self.frame_id += 1

        if self.frame_id % 30 == 0:
            self.csv_file.flush()
            self.get_logger().info(
                f"已保存 {self.frame_id} 张 RGB 图片。"
            )

    def rgbd_callback(self, color_msg, depth_msg):
        """Save one timestamp-matched RGB-D pair with one shared frame ID."""
        if not self.recording or self.trial_dir is None:
            return

        self.received_color_frames += 1
        if self.received_color_frames % self.save_every_n != 0:
            return

        try:
            color = self.bridge.imgmsg_to_cv2(
                color_msg,
                desired_encoding="bgr8"
            )
            depth = self.bridge.imgmsg_to_cv2(
                depth_msg,
                desired_encoding="passthrough"
            )
        except Exception as e:
            self.get_logger().error(f"RGB-D 图转换失败：{e}")
            return

        filename = f"{self.frame_id:06d}"
        color_file = f"color/{filename}.jpg"
        depth_file = f"depth/{filename}.png"
        cv2.imwrite(
            str(self.color_dir / f"{filename}.jpg"),
            color,
            [cv2.IMWRITE_JPEG_QUALITY, 95],
        )
        # RealSense depth remains a uint16 PNG; it must not be converted to 8 bit.
        cv2.imwrite(str(self.depth_dir / f"{filename}.png"), depth)

        view_name = "unknown"
        if self.current_index < len(self.viewpoints):
            view_name = self.viewpoints[self.current_index]["name"]

        self.csv_writer.writerow([
            self.frame_id,
            color_msg.header.stamp.sec,
            color_msg.header.stamp.nanosec,
            color_file,
            depth_file,
            view_name,
        ])
        self.frame_id += 1

        if self.frame_id % 30 == 0:
            self.csv_file.flush()
            self.get_logger().info(
                f"已保存 {self.frame_id} 组同步 RGB-D 图像。"
            )

    def close_trial(self):
        if self.csv_file is not None:
            self.csv_file.flush()
            self.csv_file.close()
            self.csv_file = None
            self.csv_writer = None

        if self.trial_dir is not None:
            self.get_logger().info(
                f"采集完成，图片数：{self.frame_id}，位置：{self.trial_dir}"
            )
            self.trial_dir = None


def main():
    rclpy.init()
    node = ImageCaptureNode()

    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.stop_callback(None, Trigger.Response())
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
