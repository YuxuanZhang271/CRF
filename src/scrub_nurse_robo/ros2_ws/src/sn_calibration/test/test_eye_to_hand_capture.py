"""在隔离 ROS 域验证眼在手外采集入口，测试不启动相机或机械臂。"""
import os

import pytest
import yaml


@pytest.mark.skipif(os.environ.get('SN_CALIBRATION_ROS_TEST') != '1',
                    reason='Explicit isolated ROS test only')
@pytest.mark.parametrize('automatic', [False, True])
def test_board_mount_confirmation_before_capture_or_motion(tmp_path, automatic):
    assert os.environ.get('ROS_DOMAIN_ID') == '207'
    import rclpy
    from rclpy.parameter import Parameter
    from std_srvs.srv import Trigger
    from sn_calibration.capture_node import CaptureNode
    from sn_calibration.auto_capture_node import AutoCaptureNode
    from sn_calibration.geometry import JOINTS

    plan = tmp_path / 'viewpoints.yaml'
    plan.write_text(yaml.safe_dump(dict(joint_names=list(JOINTS), viewpoints=[
        dict(name='test', joints=[0.] * 6)])))
    overrides = dict(output_root=str(tmp_path / 'data'), square_size_m=.025,
                     tcp_config_id='test_tcp', tcp_definition_confirmed=True)
    if automatic:
        overrides['viewpoints_file'] = str(plan)
    rclpy.init(args=[])
    node = None
    try:
        node = (AutoCaptureNode if automatic else CaptureNode)(
            default_calibration_mode='eye_to_hand',
            default_service_namespace='/sn_calibration_eye_to_hand',
            parameter_overrides=[Parameter(k, value=v) for k, v in overrides.items()],
            use_global_arguments=False)
        assert node.endpoint('status') == '/sn_calibration_eye_to_hand/status'
        assert node.cfg['calibration_mode'] == 'eye_to_hand'
        response = (node.start_auto(None, Trigger.Response()) if automatic else
                    node.request_capture('handeye', Trigger.Response()))
        assert not response.success
        assert 'board_mount_confirmed' in response.message
        assert node.pending is None
        if automatic:
            assert not node.motion_sent
            assert node.goal_future is None
        # 内参采集不要求板固定，但仍保留方格实测尺寸检查。
        assert node.request_capture('intrinsics', Trigger.Response()).success
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()
