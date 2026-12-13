"""可选 ROS 集成测试；必须在隔离 ROS_DOMAIN_ID 下显式启用，不访问实机。"""
import json
import os
import time

import cv2
import numpy as np
import pytest


@pytest.mark.skipif(os.environ.get('SN_CALIBRATION_ROS_TEST') != '1', reason='Explicit isolated ROS test only')
@pytest.mark.parametrize('calibration_mode', ['eye_in_hand', 'eye_to_hand'])
def test_capture_from_fake_camera_and_actual_state(tmp_path, calibration_mode):
    assert os.environ.get('ROS_DOMAIN_ID') == '207', 'Use the isolated test ROS domain 207'
    import rclpy
    from rclpy.node import Node
    from rclpy.parameter import Parameter
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.qos import qos_profile_sensor_data
    from cv_bridge import CvBridge
    from sensor_msgs.msg import Image, CameraInfo
    from control_msgs.msg import DynamicJointState, InterfaceValue
    from realsense2_camera_msgs.srv import DeviceInfo
    from std_srvs.srv import Trigger
    from sn_calibration.capture_node import CaptureNode
    from sn_calibration.dataset import load_records
    from sn_calibration.geometry import JOINTS
    from sn_calibration.cli import check

    rclpy.init(args=[])
    fake = capture = executor = None
    try:
        fake = Node('camera1', namespace='/camera', use_global_arguments=False)
        for name,value in {'serial_no':'_synthetic','rgb_camera.color_profile':'640x480x10',
                           'depth_module.depth_profile':'640x480x30','enable_depth':False,
                           'align_depth.enable':False,'rgb_camera.enable_auto_exposure':False,
                           'rgb_camera.exposure':100.,'rgb_camera.gain':1.}.items():
            fake.declare_parameter(name,value)
        def device(request,response):
            response.device_name='synthetic_camera';response.serial_number='synthetic'
            response.firmware_version='test';response.usb_type_descriptor='test'
            return response
        fake.create_service(DeviceInfo,'/camera/camera1/device_info',device)
        image_pub=fake.create_publisher(Image,'/camera/camera1/color/image_raw',qos_profile_sensor_data)
        info_pub=fake.create_publisher(CameraInfo,'/camera/camera1/color/camera_info',qos_profile_sensor_data)
        state_pub=fake.create_publisher(DynamicJointState,'/dynamic_joint_states',qos_profile_sensor_data)
        chess=np.full((480,640,3),180,np.uint8)
        for row in range(7):
            for col in range(10):
                chess[80+40*row:80+40*(row+1),100+40*col:100+40*(col+1)]=(255 if (row+col)%2 else 0)
        bridge=CvBridge()
        def publish():
            stamp=fake.get_clock().now().to_msg()
            msg=bridge.cv2_to_imgmsg(chess,'bgr8');msg.header.stamp=stamp
            msg.header.frame_id='camera1_color_optical_frame';image_pub.publish(msg)
            info=CameraInfo();info.header=msg.header;info.width=640;info.height=480
            info.k=[600.,0.,320.,0.,600.,240.,0.,0.,1.];info.d=[0.]*5
            info.distortion_model='plumb_bob';info_pub.publish(info)
            state=DynamicJointState();state.header.stamp=stamp
            state.joint_names=['tcp_pose',*JOINTS]
            tcp=InterfaceValue();tcp.interface_names=['position.'+a for a in 'xyz']+['orientation.'+a for a in 'xyzw']
            tcp.values=[.1,.2,.3,0.,0.,0.,1.]
            state.interface_values=[tcp]
            for _ in JOINTS:
                value=InterfaceValue();value.interface_names=['position','velocity'];value.values=[.2,0.]
                state.interface_values.append(value)
            state_pub.publish(state)
        fake.create_timer(.02,publish)
        overrides={'output_root':str(tmp_path),'expected_serial':'synthetic','square_size_m':.025,
                   'tcp_config_id':'synthetic_tcp','tcp_definition_confirmed':True,
                   'settle_sec':.1,'verify_after_sec':.04,'show_preview':False,
                   'calibration_mode':calibration_mode, 'board_mount_confirmed':True,
                   'service_namespace':'/sn_calibration' if calibration_mode=='eye_in_hand' else '/sn_calibration_eye_to_hand'}
        capture=CaptureNode(parameter_overrides=[Parameter(k,value=v) for k,v in overrides.items()],use_global_arguments=False)
        executor=SingleThreadedExecutor();executor.add_node(fake);executor.add_node(capture)
        for group in ('intrinsics','handeye'):
            client=fake.create_client(Trigger,capture.endpoint('capture_'+group))
            deadline=time.monotonic()+12
            while not client.service_is_ready() and time.monotonic()<deadline:executor.spin_once(timeout_sec=.02)
            future=client.call_async(Trigger.Request())
            while (not future.done() or capture.counts[group]==0) and time.monotonic()<deadline:
                executor.spin_once(timeout_sec=.02)
            assert future.done() and future.result().success
            assert capture.counts[group]==1, capture.last_status
        records=load_records(capture.dataset.root)
        assert len(records)==2
        session=json.loads((capture.dataset.root/'session.json').read_text())
        assert session['calibration_mode']==calibration_mode
        assert session['board']['attachment']==('active_tcp' if calibration_mode=='eye_to_hand' else 'fixed_in_base')
        assert capture.endpoint('status') in capture.last_status or 'SAVED' in capture.last_status
        hand=[r for _,r in records if r['group']=='handeye'][0]
        assert hand['robot']['T_bg'][0][3]==.1
        assert len(hand['robot']['stationary_window'])>=7
        assert check(capture.dataset.root)['handeye']==1
    finally:
        if executor is not None:executor.shutdown()
        if capture is not None:capture.destroy_node()
        if fake is not None:fake.destroy_node()
        rclpy.try_shutdown()
