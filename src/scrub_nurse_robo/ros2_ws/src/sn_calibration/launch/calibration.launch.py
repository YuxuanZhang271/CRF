"""独立标定采集；automatic 模式支持显式启动逐视点运动和停稳采集。"""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.conditions import IfCondition, UnlessCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    share = get_package_share_directory('sn_calibration')
    args = [
        DeclareLaunchArgument('config', default_value=os.path.join(share, 'config', 'calibration.yaml')),
        DeclareLaunchArgument('automatic', default_value='false', description='Enable automatic viewpoint capture services'),
        DeclareLaunchArgument('auto_config', default_value=os.path.join(share, 'config', 'automatic.yaml')),
        DeclareLaunchArgument('viewpoints_file', default_value=os.path.join(
            get_package_share_directory('image_capture'), 'config', 'viewpoints.yaml')),
        DeclareLaunchArgument('start_camera', default_value='false', description='False when camera1 already runs'),
        DeclareLaunchArgument('camera_serial', default_value='_254622071983'),
        DeclareLaunchArgument('color_profile', default_value='1280x720x30'),
        DeclareLaunchArgument('show_preview', default_value='false'),
    ]
    camera = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(
            get_package_share_directory('realsense2_camera'), 'launch', 'rs_launch.py')),
        condition=IfCondition(LaunchConfiguration('start_camera')),
        launch_arguments={
            'camera_namespace': 'camera', 'camera_name': 'camera1',
            'serial_no': LaunchConfiguration('camera_serial'),
            'rgb_camera.color_profile': LaunchConfiguration('color_profile'),
            'enable_color': 'true', 'enable_depth': 'false',
            'enable_infra1': 'false', 'enable_infra2': 'false',
            'align_depth.enable': 'false', 'pointcloud.enable': 'false',
        }.items())
    capture = Node(package='sn_calibration', executable='capture', name='sn_calibration_capture',
                   condition=UnlessCondition(LaunchConfiguration('automatic')),
                   output='screen', parameters=[LaunchConfiguration('config'), {
                       'show_preview': ParameterValue(LaunchConfiguration('show_preview'), value_type=bool)}])
    automatic = Node(package='sn_calibration', executable='auto_capture', name='sn_calibration_capture',
                     condition=IfCondition(LaunchConfiguration('automatic')), output='screen',
                     parameters=[LaunchConfiguration('config'), LaunchConfiguration('auto_config'), {
                         'viewpoints_file': LaunchConfiguration('viewpoints_file'),
                         'show_preview': ParameterValue(LaunchConfiguration('show_preview'), value_type=bool)}])
    return LaunchDescription(args + [camera, capture, automatic])
