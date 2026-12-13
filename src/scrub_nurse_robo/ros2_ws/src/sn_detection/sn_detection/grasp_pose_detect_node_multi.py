import os
from pathlib import Path
import rclpy
from rclpy.node import Node
from sensor_msgs.msg import Image, CameraInfo
from geometry_msgs.msg import PoseStamped
from cv_bridge import CvBridge
import message_filters
import cv2
import numpy as np
import threading
import sys
import select
import termios
import tty
import math
import sys

from ultralytics import YOLO
from shapely.geometry import Polygon, Point, LineString
import pyrealsense2 as rs
from scipy.spatial.transform import Rotation as R


class GraspingNode(Node):
    def __init__(self, model_path):
        super().__init__('grasp_pose_detect')

        self.get_logger().info(f'Loading YOLO model from: {model_path}...')
        self.model = YOLO(model_path)
        self.bridge = CvBridge()

        # ROS subscriber
        # Subscription to Color and Depth images
        self.color_sub = message_filters.Subscriber(self, Image, '/camera/camera1/color/image_raw')
        self.depth_sub = message_filters.Subscriber(self, Image, '/camera/camera1/aligned_depth_to_color/image_raw')  # 多器具路径也使用与手部一致的对齐深度

        # Intrinsics subscription
        # We need this to convert 2D pixels to 3D points
        self.info_sub = self.create_subscription(CameraInfo, '/camera/camera1/color/camera_info', self.info_callback,
                                                 10)

        # Synchronizer
        # ApproximateTimeSynchronizer is used to ensure we process color and depth frames that correspond to the same time
        self.ts = message_filters.ApproximateTimeSynchronizer(
            [self.color_sub, self.depth_sub], 10, 0.1, allow_headerless=True
        )
        self.ts.registerCallback(self.image_callback)

        self.pose_pub = self.create_publisher(PoseStamped, '/target_grasp_pose', 10)

        self.latest_color_img = None
        self.latest_depth_img = None
        self.intrinsics = None
        self.trigger_publish = False

        # Visualization variables
        self.annotated_frame = None
        self.display_timer = 0  # To hold the visualization on screen for a moment

        # Keyboard listener thread
        self.input_thread = threading.Thread(target=self.keyboard_listener, daemon=True)
        self.input_thread.start()

        self.get_logger().info('Grasping Node Initialized. Press "s" to detect and publish.')

    def info_callback(self, msg):
        if self.intrinsics:
            return
        self.intrinsics = rs.intrinsics()
        self.intrinsics.width = msg.width
        self.intrinsics.height = msg.height
        self.intrinsics.ppx = msg.k[2]
        self.intrinsics.ppy = msg.k[5]
        self.intrinsics.fx = msg.k[0]
        self.intrinsics.fy = msg.k[4]
        if msg.distortion_model == 'plumb_bob':
            self.intrinsics.model = rs.distortion.brown_conrady
        else:
            self.intrinsics.model = rs.distortion.none
        self.intrinsics.coeffs = list(msg.d)
        self.get_logger().info('Camera Intrinsics Received.')

    def image_callback(self, color_msg, depth_msg):
        try:
            self.latest_color_img = self.bridge.imgmsg_to_cv2(color_msg, "bgr8")
            self.latest_depth_img = self.bridge.imgmsg_to_cv2(depth_msg, "passthrough")
        except Exception as e:
            self.get_logger().error(f'Error converting images: {e}')
            return

        # Check Trigger
        if self.trigger_publish:
            if self.latest_color_img is not None and self.latest_depth_img is not None:
                # Run processing (inference + calculation)
                self.process_and_publish()
                self.trigger_publish = False

                # Set a timer to keep the annotated frame on screen for a bit (e.g., 50 frames)
                self.display_timer = 50
            else:
                self.get_logger().warn('Waiting for images...')
                self.trigger_publish = False

        # Create a copy to draw on, so we don't modify the original for inference next time
        display_img = self.latest_color_img.copy()

        # If we recently detected something, show the annotated frame instead of raw live feed
        if self.display_timer > 0 and self.annotated_frame is not None:
            display_img = self.annotated_frame
            self.display_timer -= 1
            # Add text to indicate "Result View"
            cv2.putText(display_img, "DETECTION RESULT", (20, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
        else:
            # Add text to indicate "Live View"
            cv2.putText(display_img, "LIVE FEED (Press 's' to detect)", (20, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)

        cv2.imshow("Camera Stream", display_img)
        cv2.waitKey(1)

    # === MODIFIED START ===
    def process_and_publish(self):
        self.get_logger().info('Processing image...')

        if self.intrinsics is None:
            self.get_logger().warn('Waiting for Camera Intrinsics... Cannot compute 3D pose yet.')
            return

        # Inference
        results = self.model(self.latest_color_img, verbose=False)
        if not results or len(results[0].obb) == 0:
            self.get_logger().warn('No objects detected.')
            return

        # Logic: Align BBoxes to find ALL candidates
        candidates = self.find_all_grasp_candidates(results)

        if not candidates:
            self.get_logger().warn('Objects detected but no valid Handle-Body pair found.')
            return

        # Create Visualization for Display - Copy the image once to draw ALL targets on it
        vis_img = self.latest_color_img.copy()

        # Iterate through all detected instrument pairs
        for i, aligned_box in enumerate(candidates):
            # Calculate Grasping Point
            u_grasp, v_grasp, x_dir_vec_normal, y_dir_vec_normal, z_dir_vec_normal = self.calculate_intersection_point(
                aligned_box)

            # Get Depth
            depth_val = self.get_depth_at(u_grasp, v_grasp)
            if depth_val <= 0:
                self.get_logger().warn(f'Invalid depth at ({u_grasp}, {v_grasp}) for Target {i}. Skipping.')
                continue

            # Convert to 3D (Pixel -> Camera Cartesian)
            point_3d = rs.rs2_deproject_pixel_to_point(
                self.intrinsics,
                [float(u_grasp), float(v_grasp)],
                depth_val
            )
            x, y, z = point_3d[0], point_3d[1], point_3d[2]

            # Publish pose (Note: currently publishes all valid poses sequentially)
            self.publish_pose(x, y, z, x_dir_vec_normal, y_dir_vec_normal, z_dir_vec_normal, u_grasp, v_grasp)

            # Draw Visualization on the shared vis_img
            self.draw_visualization(vis_img, aligned_box, u_grasp, v_grasp, x, y, z, target_id=i)

        # Update the class variable to be shown in the main loop
        self.annotated_frame = vis_img

    def draw_visualization(self, vis_img, aligned_box, u, v, x, y, z, target_id):
        # Removed "vis_img = img.copy()" so we can draw multiple targets on the same image
        body, handle = aligned_box

        # Draw Body Polygon (Green)
        body_pts = np.array(body['poly'], dtype=np.int32).reshape((-1, 1, 2))
        cv2.polylines(vis_img, [body_pts], isClosed=True, color=(0, 255, 0), thickness=2)

        # Draw Handle Polygon (Yellow)
        handle_pts = np.array(handle['poly'], dtype=np.int32).reshape((-1, 1, 2))
        cv2.polylines(vis_img, [handle_pts], isClosed=True, color=(0, 255, 255), thickness=2)

        # Draw Grasp Point (Red Circle)
        cv2.circle(vis_img, (u, v), radius=5, color=(0, 0, 255), thickness=-1)

        # Draw Coordinates and ID Text
        label = f"X:{x:.3f} Y:{y:.3f} Z:{z:.3f}"
        cv2.putText(vis_img, label, (u + 10, v), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        # Added target_id to the visual label to help with future voice selection
        cv2.putText(vis_img, f"Target {target_id}", (u + 10, v - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)

    def find_all_grasp_candidates(self, results):
        r = results[0]
        names = r.names
        whole_body_list = []
        handle_list = []
        candidates = []  # Changed: use a list to store all valid pairs

        xyxyxyxy = r.obb.xyxyxyxy.cpu().tolist()
        xywhr = r.obb.xywhr.cpu().tolist()
        cls_ids = r.obb.cls.cpu().tolist()

        for i, cid in enumerate(cls_ids):
            class_name = names[int(cid)]
            if 'handle' in class_name:
                handle_list.append({'poly': xyxyxyxy[i], 'center': xywhr[i], 'cls': cid})
            else:
                whole_body_list.append({'poly': xyxyxyxy[i], 'center': xywhr[i], 'cls': cid})

        for handle in handle_list:
            h_center_pt = Point(handle['center'][0], handle['center'][1])
            for body in whole_body_list:
                b_poly_coords = body['poly']
                b_polygon = Polygon(b_poly_coords)
                if b_polygon.contains(h_center_pt):
                    candidates.append((body, handle))  # Changed: append to list instead of return
                    break  # Break inner loop, move to next handle
        return candidates  # Changed: return the list of all candidates

    # === MODIFIED END ===

    def calculate_intersection_point(self, aligned_box):
        body, handle = aligned_box
        body_center = (body['center'][0], body['center'][1])
        handle_center = (handle['center'][0], handle['center'][1])

        midline = LineString([handle_center, body_center])
        handle_poly_coords = handle['poly']
        handle_polygon = Polygon(handle_poly_coords)

        intersection = handle_polygon.intersection(midline)
        u, v = handle_center[0], handle_center[1]

        if not intersection.is_empty:
            coords = list(intersection.coords)
            if len(coords) > 0:
                best_dist = -1
                for pt in coords:
                    dist = math.hypot(pt[0] - handle_center[0], pt[1] - handle_center[1])
                    if dist > best_dist:
                        best_dist = dist
                        u, v = pt[0], pt[1]

        # angle = body['center'][4]
        # All below defined in 3d
        body_center_vec = np.array([body_center[0], body_center[1], 0])
        handle_center_vec = np.array([handle_center[0], handle_center[1], 0])
        x_dir_vec = handle_center_vec - body_center_vec
        x_dir_vec_normal = x_dir_vec / np.linalg.norm(x_dir_vec)
        matrix_rot = np.array([[0, -1, 0],
                               [1, 0, 0],
                               [0, 0, 0]])
        y_dir_vec_normal = matrix_rot @ x_dir_vec_normal
        z_dir_vec_normal = np.cross(x_dir_vec_normal, y_dir_vec_normal)
        return int(u), int(v), x_dir_vec_normal, y_dir_vec_normal, z_dir_vec_normal

    def get_depth_at(self, u, v):
        try:
            d_raw = self.latest_depth_img[v, u]
            if d_raw == 0:
                h, w = self.latest_depth_img.shape
                v_min, v_max = max(0, v - 2), min(h, v + 3)
                u_min, u_max = max(0, u - 2), min(w, u + 3)
                region = self.latest_depth_img[v_min:v_max, u_min:u_max]
                if np.any(region > 0):
                    d_raw = np.mean(region[region > 0])
                else:
                    return 0.0
            return float(d_raw) * 0.001
        except Exception as e:
            self.get_logger().error(f"Depth error: {e}")
            return 0.0

    def publish_pose(self, x, y, z, x_dir_vec_normal, y_dir_vec_normal, z_dir_vec_normal, u_pixel, v_pixel):
        # ... (Modified to publish 3D Cartesian coordinates) ...
        msg = PoseStamped()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.header.frame_id = "camera1_color_optical_frame"

        msg.pose.position.x = float(x)
        msg.pose.position.y = float(y)
        msg.pose.position.z = float(z)
        print("x_dir_vec_normal")
        print(x_dir_vec_normal)
        print("y_dir_vec_normal")
        print(y_dir_vec_normal)
        print("z_dir_vec_normal")
        print(z_dir_vec_normal)
        # rotation_matrix_transpose = np.array([[x_dir_vec_normal, y_dir_vec_normal, z_dir_vec_normal]])
        # rotation_matrix = rotation_matrix_transpose.T
        rotation_matrix = np.array([
            [x_dir_vec_normal[0], y_dir_vec_normal[0], z_dir_vec_normal[0]],
            [x_dir_vec_normal[1], y_dir_vec_normal[1], z_dir_vec_normal[1]],
            [x_dir_vec_normal[2], y_dir_vec_normal[2], z_dir_vec_normal[2]]
        ])
        r = R.from_matrix(rotation_matrix)

        q = r.as_quat()
        print("q")
        print(q)
        msg.pose.orientation.x = q[0]
        msg.pose.orientation.y = q[1]
        msg.pose.orientation.z = q[2]
        msg.pose.orientation.w = q[3]

        self.pose_pub.publish(msg)

        self.get_logger().info('------------------------------------------------')
        self.get_logger().info(f'Published Target (Camera Frame):')
        self.get_logger().info(f'  Pixel Ref: ({u_pixel}, {v_pixel})')
        self.get_logger().info(f'  X: {x:.4f} m')
        self.get_logger().info(f'  Y: {y:.4f} m')
        self.get_logger().info(f'  Z: {z:.4f} m')
        # self.get_logger().info(f'  Angle: {angle:.2f} rad')
        self.get_logger().info('------------------------------------------------')

    def rot_to_quat(self, m):
        """
        Converts 3x3 rotation matrix to quaternion (w, x, y, z)
        """
        # Sum of diagonal elements
        trace = np.trace(m)

        if trace > 0:
            s = 0.5 / np.sqrt(trace + 1.0)
            w = 0.25 / s
            x = (m[2, 1] - m[1, 2]) * s
            y = (m[0, 2] - m[2, 0]) * s
            z = (m[1, 0] - m[0, 1]) * s
        else:
            # If trace is negative, find the largest diagonal element
            if (m[0, 0] > m[1, 1]) and (m[0, 0] > m[2, 2]):
                s = 2.0 * np.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2])
                w = (m[2, 1] - m[1, 2]) / s
                x = 0.25 * s
                y = (m[0, 1] + m[1, 0]) / s
                z = (m[0, 2] + m[2, 0]) / s
            elif m[1, 1] > m[2, 2]:
                s = 2.0 * np.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2])
                w = (m[0, 2] - m[2, 0]) / s
                x = (m[0, 1] + m[1, 0]) / s
                y = 0.25 * s
                z = (m[1, 2] + m[2, 1]) / s
            else:
                s = 2.0 * np.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1])
                w = (m[1, 0] - m[0, 1]) / s
                x = (m[0, 2] + m[2, 0]) / s
                y = (m[1, 2] + m[2, 1]) / s
                z = 0.25 * s

        return np.array([w, x, y, z])

    def euler_to_quaternion(self, roll, pitch, yaw):
        qx = np.sin(roll / 2) * np.cos(pitch / 2) * np.cos(yaw / 2) - np.cos(roll / 2) * np.sin(pitch / 2) * np.sin(
            yaw / 2)
        qy = np.cos(roll / 2) * np.sin(pitch / 2) * np.cos(yaw / 2) + np.sin(roll / 2) * np.cos(pitch / 2) * np.sin(
            yaw / 2)
        qz = np.cos(roll / 2) * np.cos(pitch / 2) * np.sin(yaw / 2) - np.sin(roll / 2) * np.sin(pitch / 2) * np.cos(
            yaw / 2)
        qw = np.cos(roll / 2) * np.cos(pitch / 2) * np.cos(yaw / 2) + np.sin(roll / 2) * np.sin(pitch / 2) * np.sin(
            yaw / 2)
        return [qx, qy, qz, qw]

    def keyboard_listener(self):
        def is_data():
            return select.select([sys.stdin], [], [], 0) == ([sys.stdin], [], [])

        old_settings = termios.tcgetattr(sys.stdin)
        try:
            tty.setcbreak(sys.stdin.fileno())
            while True:
                if is_data():
                    c = sys.stdin.read(1)
                    if c == 's' or c == 'S':
                        print("\n[KEYBOARD] 'S' pressed! Triggering detection...")
                        self.trigger_publish = True
                    elif c == '\x03':  # Ctrl+C
                        break
        finally:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)


def main(args=None):
    rclpy.init(args=args)
    default_model_path = os.environ.get("SN_MULTI_MODEL_PATH", str(Path.home() / "sn/vision_checkpoints/VATS/v8/weights/best.pt"))

    if len(sys.argv) > 1:
        if sys.argv[1].endswith('.pt'):
            model_path = sys.argv[1]
        else:
            model_path = default_model_path
    else:
        model_path = default_model_path

    print(f"Starting Grasping Node with model: {model_path}")
    node = GraspingNode(model_path)

    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()
        cv2.destroyAllWindows()


if __name__ == '__main__':
    main()
