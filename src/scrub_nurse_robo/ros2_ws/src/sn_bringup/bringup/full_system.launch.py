import os 
from ament_index_python.packages import get_package_share_directory

from launch.conditions import IfCondition
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    ExecuteProcess,
    GroupAction,
    IncludeLaunchDescription,
    LogInfo,
    TimerAction,
)

from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue  # 显式转换布尔启动参数

def generate_launch_description():

    robot_ip_arg=DeclareLaunchArgument(
        "robot_ip",
        default_value="169.254.81.250",
        description="IP address of the UR5e robot",
        )


    camera1_serial_arg = DeclareLaunchArgument(
        "camera1_serial",
        default_value="_254622071983",
        description="Instrument detection camera serial number",
    )

    camera2_serial_arg = DeclareLaunchArgument(
        "camera2_serial",
        default_value="_254622071753",
        description="Hand pose detection camera serial number",
    )

    start_camera2_arg = DeclareLaunchArgument(  # 工具与手部默认共用 camera1，无需启动第二台相机
        'start_camera2', default_value='false', description='Start optional camera2 for diagnostics only',  # 仅供独立画面对照，不改变检测输入
    )  # 保留第二相机作为显式调试选项

    vision_args = [  # 相机与两个检测器使用同一组启动选项
        DeclareLaunchArgument('align_depth', default_value='false', description='Align full depth image; false uses calibrated sparse keypoint projection'),  # 默认兼容已对齐模式
        DeclareLaunchArgument('depth_profile', default_value='640x480x30', description='Native depth stream profile'),  # 根据实测降低深度输入负载
        DeclareLaunchArgument('color_profile', default_value='1280x720x30', description='Color stream profile; higher resolution does not imply wider field of view'),  # 提高彩色采集分辨率；本机两种十六比九模式的实际视角相同
        DeclareLaunchArgument('pointcloud', default_value='false', description='Enable camera point cloud'),  # 默认不生成额外点云
        DeclareLaunchArgument('show_preview', default_value='true', description='Enable detector preview windows'),  # 保留当前预览偏好，可显式关闭以减轻负载
    ]

    start_arduino_arg = DeclareLaunchArgument(
        "start_arduino",
        default_value="true",
        description="Whether to start the Arduino communication node",
    )

    mqtt_args = [
        DeclareLaunchArgument('start_mqtt', default_value='true', description='Start the MQTT command bridge'),
        DeclareLaunchArgument('mqtt_host', default_value='127.0.0.1', description='MQTT broker hostname or IP'),
        DeclareLaunchArgument('mqtt_port', default_value='1883', description='MQTT broker port'),
        DeclareLaunchArgument('mqtt_version', default_value='5.0', description='MQTT version, 5.0 or 3.1.1'),
        DeclareLaunchArgument('mqtt_tls', default_value='false', description='Use TLS for the MQTT connection'),
        DeclareLaunchArgument('mqtt_ca_file', default_value='', description='Broker certificate authority file'),
    ]

    start_mic_arg = DeclareLaunchArgument(  # Bash 测试追踪时无需麦克风串口
        'start_mic', default_value='true', description='Start microphone hardware and voice control',
    )

    robot_ip=LaunchConfiguration("robot_ip")
    camera1_serial = LaunchConfiguration("camera1_serial")
    camera2_serial = LaunchConfiguration("camera2_serial")


    sn_bringup_share=get_package_share_directory("sn_bringup")
    realsense_share = get_package_share_directory("realsense2_camera")
    mic_share=get_package_share_directory("wheeltec_mic_aiui")

    robot_launch_file=os.path.join(sn_bringup_share, "bringup", "bringup_ur.launch.py")
    realsense_launch_file = os.path.join(realsense_share, "launch", "rs_launch.py",)
    

    mic_init_launch_file=os.path.join(mic_share,"launch","aiui_chat.launch.py")

    # workspace
    workspace_path = os.environ.get(
        "SN_WORKSPACE_DIR",
        os.path.abspath(os.path.join(sn_bringup_share, "../../../..")),
    )

    source_delivery_config = os.path.join(workspace_path, 'src', 'sn_control', 'config', 'delivery_tracking.yaml')  # 开发时直接读取正在编辑的配置
    installed_delivery_config = os.path.join(get_package_share_directory('sn_control'), 'config', 'delivery_tracking.yaml')  # 无源码部署仍使用安装配置
    delivery_config_arg = DeclareLaunchArgument(  # 可显式指定任意递送配置文件
        'delivery_config',
        default_value=source_delivery_config if os.path.isfile(source_delivery_config) else installed_delivery_config,
        description='Delivery parameters; prefer workspace source YAML when available',
    )
    operation_mode_arg = DeclareLaunchArgument(
        'operation_mode', default_value='release', choices=['test', 'release'],
        description='Allow a delivery test without a tool record in test mode',
    )

    detector_script = os.path.join(
        workspace_path,
        "run_grasp_pose_detect_node_with_conda.sh",
    )


    # robot=IncludeLaunchDescription(
    #     PythonLaunchDescriptionSource(robot_launch_file),
    #     launch_arguments={"package": "sn_description",
    #                       "config":"ur5e_1",
    #                       "robot_ip": robot_ip,
    #                       }.items(),
    # )

    robot = ExecuteProcess(
        cmd=[
            "ros2",
            "launch",
            "sn_bringup",
            "bringup_ur.launch.py",
            "package:=sn_description",
            "config:=ur5e_1",
            ["robot_ip:=", robot_ip],
        ],
        output="screen",
    )   



    camera1 = GroupAction(
        scoped=True,
        actions=[
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(realsense_launch_file),
                launch_arguments={
                    "align_depth.enable": LaunchConfiguration("align_depth"),
                    "depth_module.depth_profile": LaunchConfiguration("depth_profile"),
                    "rgb_camera.color_profile": LaunchConfiguration("color_profile"),
                    "pointcloud.enable": LaunchConfiguration("pointcloud"),
                    "camera_namespace": "camera",
                    "camera_name": "camera1",
                    "serial_no": camera1_serial,
                }.items(),
            )
        ],
    )

    camera2 = GroupAction(
        condition=IfCondition(LaunchConfiguration('start_camera2')),  # 默认关闭第二相机，避免额外 USB 与图像处理负担
        scoped=True,
        actions=[
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(realsense_launch_file),
                launch_arguments={
                    "align_depth.enable": LaunchConfiguration("align_depth"),
                    "depth_module.depth_profile": LaunchConfiguration("depth_profile"),  # 可选第二相机沿用统一深度配置
                    "rgb_camera.color_profile": LaunchConfiguration("color_profile"),  # 彩色流使用相同尺寸，关键点仍按实际图像宽高换算
                    "pointcloud.enable": LaunchConfiguration("pointcloud"),
                    "camera_namespace": "camera",
                    "camera_name": "camera2",
                    "serial_no": camera2_serial,
                }.items(),
            )
        ],
    )


    grasp_pose_sender=Node(
        package="sn_detection",
        executable="grasp_pose_send_node",
        name="grasp_pose_send_node",
        output="screen",
        emulate_tty=True,
    )

    grasp_pose_detector=ExecuteProcess(
        cmd=["bash", detector_script, "--ros-args", "-p", ["use_aligned_depth:=", LaunchConfiguration("align_depth")], "-p", ["show_preview:=", LaunchConfiguration("show_preview")]],  # 两个检测器与驱动同步切换深度模式
        cwd=workspace_path,
        output="screen",
    )

    hand_pose_detector=Node(
        package="sn_hand_detect",
        executable="hand_pose_detect_node",
        name="hand_pose_detect_node",
        output="screen",
        emulate_tty=True,
        parameters=[{  # 手部检测与器具检测严格使用同一 camera1
            'color_topic': '/camera/camera1/color/image_raw',  # 与器具识别一致的彩色流
            'use_aligned_depth': ParameterValue(LaunchConfiguration('align_depth'), value_type=bool),  # 节点自动选择对齐或原始深度话题
            'show_preview': ParameterValue(LaunchConfiguration('show_preview'), value_type=bool),  # 可选预览与相机参数一起管理
            'camera_info_topic': '/camera/camera1/color/camera_info',  # 当前彩色图像对应的标定信息
            'optical_frame': 'camera1_color_optical_frame',  # 与实际相机外参和图像头一致
            'tracking_point': 'palm',  # 跟踪手掌中心，同时发布可选掌面法线
            'inference_max_width': 640,  # 降低模型推理尺寸，三维定位仍用原始深度
        }],  # 采集分辨率和推理分辨率互相独立
    )

    hand_pose_sender=Node(
        package="sn_hand_detect",
        executable="hand_pose_send_node",
        name="hand_pose_send_node",
        output="screen",
        emulate_tty=True,
    )

    # 默认稳定手掌释放复用同一 RGB-D 检测结果，不启动第二套接手图像推理。

    robot_controller = Node(  # 启动接入异步跟踪状态机的主机械臂控制节点
        package="sn_control",  # 控制节点来自 sn_control 功能包
        executable="sn_control_node_mag",  # 保留完整系统原有的器具抓取与语音递送入口
        name="sn_control_node_mag",  # 指定主控制节点名称，便于观察参数和日志
        output="screen",  # 将节点日志输出到启动终端
        emulate_tty=True,  # 保留终端式日志输出格式
        parameters=[LaunchConfiguration('delivery_config'), {
            'operation_mode': ParameterValue(LaunchConfiguration('operation_mode'), value_type=str),
        }],
        )  # 结束参数填写，完成Node
    
    arduino_controller = Node(
        package="arduino_ros2",
        executable="arduino_command",
        name="arduino_command",
        output="screen",
        condition=IfCondition(LaunchConfiguration('start_arduino')),  # 使现有启动选项实际控制串口节点
        parameters=[
            {
                "serial_port": "/dev/ttyUSB0",
                "baud_rate": 115200,
            }
        ],
    )

    mqtt_command_bridge = Node(
        package='sn_mqtt',
        executable='mqtt_bridge',
        name='sn_mqtt_bridge',
        output="screen",
        condition=IfCondition(LaunchConfiguration('start_mqtt')),
        parameters=[{
            'mqtt_host': ParameterValue(LaunchConfiguration('mqtt_host'), value_type=str),
            'mqtt_port': ParameterValue(LaunchConfiguration('mqtt_port'), value_type=int),
            'mqtt_version': ParameterValue(LaunchConfiguration('mqtt_version'), value_type=str),
            'mqtt_tls': ParameterValue(LaunchConfiguration('mqtt_tls'), value_type=bool),
            'mqtt_ca_file': ParameterValue(LaunchConfiguration('mqtt_ca_file'), value_type=str),
        }],
    )


    # set the execute step
    start_cameras=TimerAction(
        period=3.0, 
        actions=[
            LogInfo(msg="Starting RealSense cameras..."),
            camera1,
            camera2,
        ],
    )

    start_detection = TimerAction(
        period=7.0,
        actions=[
            LogInfo(msg="Starting detection nodes..."),
            grasp_pose_sender,
            grasp_pose_detector,
        ],
    )

    start_hand_detection = TimerAction(  # 保存start_hand_detection，通过TimerAction得到当前值
        period=8.0,  # 使用8.0参与当前参数或条件的计算
        actions=[  # 使用LogInfo、hand_pose_detector、hand_pose_sender、release_hand_detector参与当前参数或条件的计算
            LogInfo(msg="Starting hand detection nodes..."),  # 使用LogInfo参与当前参数或条件的计算
            hand_pose_detector,  # 当前参数用于保存start_hand_detection，通过TimerAction得到当前值
            hand_pose_sender,  # 当前参数用于保存start_hand_detection，通过TimerAction得到当前值
            # 稳定手掌释放复用 hand_pose_detector 的结果，避免再次推理同一图像。
        ],  # 结束参数填写，完成TimerAction
    )  # 结束参数填写，完成TimerAction

    start_control = TimerAction(
        period=10.0,
        actions=[
            LogInfo(msg="Starting robot and Arduino control nodes..."),
            LogInfo(msg=['Delivery configuration: ', LaunchConfiguration('delivery_config')]),  # 明确记录实际参数文件路径
            robot_controller,
            arduino_controller,
        ],
    )

    aiui=IncludeLaunchDescription(
        PythonLaunchDescriptionSource(mic_init_launch_file),
    )



    start_mic=TimerAction(
        period=11.0,
        condition=IfCondition(LaunchConfiguration('start_mic')),  # 未连接麦克风时可关闭，无需改动追踪代码
        actions=[
        LogInfo(msg="Starting microphone hardware and voice control..."),
        aiui,
    ],
    )

    #all set done
    return LaunchDescription(
        [
            *vision_args,  # 注册视觉性能和深度模式选项
            robot_ip_arg,
            camera1_serial_arg,
            camera2_serial_arg,
            start_camera2_arg,  # 可选启动第二相机，但默认检测链路始终只使用 camera1
            start_arduino_arg,
            *mqtt_args,
            start_mic_arg,  # 麦克风不再是纯视觉追踪测试的必需设备
            delivery_config_arg,  # 配置路径在节点启动之前完成解析
            operation_mode_arg,
            LogInfo(msg="Starting the complete scrub-nurse system..."),
            robot,
            start_cameras,
            start_detection,
            start_hand_detection,
            start_control,
            start_mic,
            mqtt_command_bridge,
        ]
    )
