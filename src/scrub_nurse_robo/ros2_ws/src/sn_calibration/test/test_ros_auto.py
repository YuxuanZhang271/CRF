"""隔离域中的假动作服务器：验证自动移动/采集/失败/取消，不连接真实控制器。"""
import os
import time

import numpy as np
import pytest
import yaml


@pytest.mark.skipif(os.environ.get('SN_CALIBRATION_ROS_TEST') != '1', reason='Explicit isolated ROS test only')
@pytest.mark.parametrize('mode', ['success', 'success_intrinsics', 'motion_failure', 'stop', 'stop_before_accept', 'capture_failure'])
@pytest.mark.parametrize('calibration_mode', ['eye_in_hand', 'eye_to_hand'])
def test_automatic_run_with_fake_robot(tmp_path, mode, calibration_mode):
    assert os.environ.get('ROS_DOMAIN_ID') == '207'
    import rclpy
    from rclpy.node import Node
    from rclpy.parameter import Parameter
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.qos import qos_profile_sensor_data
    from rclpy.action import ActionServer, CancelResponse
    from rclpy.callback_groups import ReentrantCallbackGroup
    from rclpy.task import Future
    from cv_bridge import CvBridge
    from sensor_msgs.msg import Image, CameraInfo
    from control_msgs.msg import DynamicJointState, InterfaceValue, JointTrajectoryControllerState
    from control_msgs.action import FollowJointTrajectory
    from realsense2_camera_msgs.srv import DeviceInfo
    from rcl_interfaces.srv import GetParameters
    from std_srvs.srv import Trigger
    from sn_calibration.auto_capture_node import AutoCaptureNode
    from sn_calibration.geometry import JOINTS
    from sn_calibration.dataset import load_records

    rclpy.init(args=[])
    fake = node = executor = server = None
    try:
        fake = Node('camera1', namespace='/camera', use_global_arguments=False)
        for name, value in {'serial_no':'_synthetic','rgb_camera.color_profile':'640x480x10',
                            'depth_module.depth_profile':'640x480x30','enable_depth':False,
                            'align_depth.enable':False,'rgb_camera.enable_auto_exposure':False,
                            'rgb_camera.exposure':100.,'rgb_camera.gain':1.}.items():
            fake.declare_parameter(name, value)
        def device(request,response):
            response.device_name='synthetic';response.serial_number='synthetic'
            return response
        fake.create_service(DeviceInfo,'/camera/camera1/device_info',device)
        def configuration(request,response):
            settings={'open_loop_control':True,'interpolation_method':'splines',
                      'set_last_command_interface_value_as_state_on_activation':False}
            response.values=[Parameter(k,value=settings[k]).to_parameter_msg().value for k in request.names]
            return response
        fake.create_service(GetParameters,'/scaled_joint_trajectory_controller/get_parameters',configuration)
        image_pub=fake.create_publisher(Image,'/camera/camera1/color/image_raw',qos_profile_sensor_data)
        info_pub=fake.create_publisher(CameraInfo,'/camera/camera1/color/camera_info',qos_profile_sensor_data)
        states_pub=fake.create_publisher(DynamicJointState,'/dynamic_joint_states',qos_profile_sensor_data)
        reference_pub=fake.create_publisher(JointTrajectoryControllerState,
                    '/scaled_joint_trajectory_controller/controller_state',qos_profile_sensor_data)
        image=np.full((480,640,3),180,np.uint8)
        if mode != 'capture_failure':
            for row in range(7):
                for col in range(10):
                    image[80+40*row:80+40*(row+1),100+40*col:100+40*(col+1)]=255 if (row+col)%2 else 0
        bridge=CvBridge();q=np.full(6,.2);goals=[];active=[]
        def publish():
            stamp=fake.get_clock().now().to_msg()
            msg=bridge.cv2_to_imgmsg(image,'bgr8');msg.header.stamp=stamp
            msg.header.frame_id='camera1_color_optical_frame';image_pub.publish(msg)
            info=CameraInfo();info.header=msg.header;info.width=640;info.height=480
            info.k=[600.,0.,320.,0.,600.,240.,0.,0.,1.];info.d=[0.]*5
            info.distortion_model='plumb_bob';info_pub.publish(info)
            state=DynamicJointState();state.header.stamp=stamp;state.joint_names=['tcp_pose',*JOINTS]
            tcp=InterfaceValue();tcp.interface_names=['position.'+a for a in 'xyz']+['orientation.'+a for a in 'xyzw']
            tcp.values=[float(q[0]),.2,.3,0.,0.,0.,1.];state.interface_values=[tcp]
            for angle in q:
                value=InterfaceValue();value.interface_names=['position','velocity'];value.values=[float(angle),0.]
                state.interface_values.append(value)
            states_pub.publish(state)
            reference=JointTrajectoryControllerState();reference.header.stamp=stamp;reference.joint_names=list(JOINTS)
            reference.reference.positions=q.tolist();reference.reference.velocities=[0.]*6
            reference.reference.accelerations=[0.]*6;reference_pub.publish(reference)
            for handle, future, start in list(active):
                if handle.is_cancel_requested or time.monotonic()-start>.3:
                    if not handle.is_cancel_requested and mode != 'motion_failure':
                        q[:]=handle.request.trajectory.points[-1].positions
                    future.set_result(None);active.remove((handle,future,start))
        fake.create_timer(.02,publish)
        async def execute(handle):
            goals.append(handle.request)
            future=Future();active.append((handle,future,time.monotonic()))
            await future
            result=FollowJointTrajectory.Result()
            if handle.is_cancel_requested:
                handle.canceled();result.error_code=0
            elif mode=='motion_failure':
                handle.abort();result.error_code=-4;result.error_string='synthetic failure'
            else:
                handle.succeed();result.error_code=0
            return result
        server=ActionServer(fake,FollowJointTrajectory,
            '/scaled_joint_trajectory_controller/follow_joint_trajectory',execute_callback=execute,
            cancel_callback=lambda request:CancelResponse.ACCEPT,callback_group=ReentrantCallbackGroup())
        path=tmp_path/'views.yaml'
        path.write_text(yaml.safe_dump(dict(joint_names=list(JOINTS),viewpoints=[
            dict(name='a',joints=[.21]*6,move_seconds=.1,dwell_seconds=.05,group='intrinsics' if mode=='success_intrinsics' else 'handeye'),
            dict(name='b',joints=[.22]*6,move_seconds=.1,dwell_seconds=.05,group='intrinsics_check' if mode=='success_intrinsics' else 'validation')])))
        params={'output_root':str(tmp_path/'data'),'expected_serial':'synthetic','square_size_m':.025,
                'tcp_config_id':'synthetic_tcp','tcp_definition_confirmed':True,
                'settle_sec':.1,'verify_after_sec':.04,'request_timeout_sec':1.,
                'viewpoints_file':str(path),'auto_input_timeout_sec':8.,'auto_cancel_timeout_sec':2.,
                'calibration_mode':calibration_mode, 'board_mount_confirmed':True,
                'service_namespace':'/sn_calibration' if calibration_mode=='eye_in_hand' else '/sn_calibration_eye_to_hand'}
        node=AutoCaptureNode(parameter_overrides=[Parameter(k,value=v) for k,v in params.items()],use_global_arguments=False)
        executor=SingleThreadedExecutor();executor.add_node(fake);executor.add_node(node)
        response=node.start_auto(None,Trigger.Response());assert response.success,response.message
        deadline=time.monotonic()+14
        stopped=False
        while time.monotonic()<deadline and node.auto_state not in ('COMPLETED','FAILED','CANCELED','FAULT'):
            executor.spin_once(timeout_sec=.01)
            if not stopped and ((mode=='stop' and node.goal_handle is not None) or
                                (mode=='stop_before_accept' and node.goal_future is not None)):
                node.stop_auto(None,Trigger.Response());stopped=True
            if node.auto_active:
                manual=node.request_capture('intrinsics',Trigger.Response())
                assert not manual.success
        records=load_records(node.dataset.root)
        if mode in ('success','success_intrinsics'):
            assert node.auto_state=='COMPLETED',node.auto_reason
            assert len(goals)==2 and len(records)==2
            assert {r['group'] for _,r in records}==({'intrinsics','intrinsics_check'} if mode=='success_intrinsics' else {'handeye','validation'})
            assert all(r['robot'] is not None for _,r in records)
            assert {r['automation']['viewpoint']['name'] for _,r in records}=={'a','b'}
            assert all(list(g.trajectory.points[0].velocities)==[0.]*6 for g in goals)
        else:
            assert node.auto_state==('CANCELED' if mode in ('stop','stop_before_accept') else 'FAILED'),node.auto_reason
            assert len(goals)==1 and not records
    finally:
        if executor is not None:executor.shutdown()
        if server is not None:server.destroy()
        if node is not None:node.destroy_node()
        if fake is not None:fake.destroy_node()
        rclpy.try_shutdown()
