import os
from launch import LaunchDescription
from launch_ros.actions import Node
from launch.actions import (DeclareLaunchArgument, GroupAction,
                            IncludeLaunchDescription, SetEnvironmentVariable)
from launch.launch_description_sources import PythonLaunchDescriptionSource
from ament_index_python.packages import get_package_share_directory
from launch.substitutions import LaunchConfiguration

def generate_launch_description():
    mic_dir = get_package_share_directory('wheeltec_mic_ros2')
    mic_launch_dir = os.path.join(mic_dir, 'launch')
    mic_include_dir = os.path.join(mic_launch_dir, 'include')
    command_config = os.path.join(mic_dir, 'config', 'param.yaml')
    audio_path = os.path.join(mic_dir,'feedback_voice')
    resource_param = {"audio_path": audio_path}
    print(audio_path)

    # 添加 use_mode 参数声明
    mode_arg = DeclareLaunchArgument(
        'use_mode',
        default_value='NEW_M2',
        description='选择使用的麦克风模块类型: M2, NEW_M2, M07'
    )
    use_mode_ = LaunchConfiguration('use_mode')

    call_recognition = Node(
        package="wheeltec_mic_ros2",
        executable="call_recognition",
        #output='screen',
        parameters=[command_config]
    )
    command_recognition = Node(
        package="wheeltec_mic_ros2",
        executable="command_recognition",
        output='screen',
        parameters=[resource_param,
            command_config,
            {"device_type": use_mode_}]                     
    )

    ld = LaunchDescription()

    ld.add_action(mode_arg)
    ld.add_action(call_recognition)
    ld.add_action(command_recognition)
     
    return ld
