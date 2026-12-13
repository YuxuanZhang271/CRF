"""MATLAB 结果到 ROS 相机模型/挂载 TF 的显式转换。"""
import numpy as np
from scipy.spatial.transform import Rotation

from .geometry import from_pose6, transform


def camera_info(intrinsics):
    if intrinsics.get('pixel_coordinates') != 'matlab_1_based':
        raise ValueError('Expected MATLAB one-based pixel coordinates')
    height, width = map(int, intrinsics['image_size'])
    fx, fy = map(float, intrinsics['focal_length'])
    cx, cy = map(float, np.asarray(intrinsics['principal_point'], dtype=float) - 1.)  # ROS/OpenCV 像素从零开始
    radial = list(intrinsics['radial_distortion'])
    tangent = list(intrinsics['tangential_distortion'])
    skew = float(intrinsics.get('skew', 0))
    if (height <= 0 or width <= 0 or fx <= 0 or fy <= 0 or len(radial) not in (2, 3)
            or len(tangent) != 2 or skew != 0 or not np.isfinite([fx, fy, cx, cy, *radial, *tangent]).all()):
        raise ValueError('Unsupported/invalid camera model (expected zero-skew Brown-Conrady)')
    radial += [0.] * (3 - len(radial))
    return dict(image_width=width, image_height=height, camera_name=intrinsics['optical_frame'],
                camera_matrix=dict(rows=3, cols=3, data=[fx, 0., cx, 0., fy, cy, 0., 0., 1.]),
                distortion_model='plumb_bob',
                distortion_coefficients=dict(rows=1, cols=5, data=[radial[0], radial[1], tangent[0], tangent[1], radial[2]]),
                rectification_matrix=dict(rows=3, cols=3, data=np.eye(3).ravel().tolist()),
                projection_matrix=dict(rows=3, cols=4, data=[fx, 0., cx, 0., 0., fy, cy, 0., 0., 0., 1., 0.]))


def describe_transform(matrix, parent, child):
    matrix = transform(matrix)
    return dict(parent_frame=parent, child_frame=child, matrix=matrix.tolist(),
                translation_m=matrix[:3, 3].tolist(),
                quaternion_xyzw=Rotation.from_matrix(matrix[:3, :3]).as_quat().tolist())


def calibration_mode(metadata):
    """旧会话没有模式字段时保留眼在手上语义；未知模式不能猜测。"""
    mode = metadata.get('calibration_mode', 'eye_in_hand')
    if mode not in ('eye_in_hand', 'eye_to_hand'):
        raise ValueError('Unsupported calibration_mode: ' + str(mode))
    return mode


def require_fixed_board_mount(session):
    """眼在手外的板必须与活动 TCP 刚性相连；不能复用固定板数据。"""
    board = session.get('board', {})
    if board.get('attachment') != 'active_tcp' or board.get('mount_confirmed') is not True:
        raise ValueError('Eye-to-hand board attachment to active TCP was not confirmed')


def handeye_result(session, result):
    mode = calibration_mode(session)
    if calibration_mode(result) != mode:
        raise ValueError('Hand-eye calibration_mode does not match session')
    fixed_camera = mode == 'eye_to_hand'
    if fixed_camera:
        require_fixed_board_mount(session)
    parent = session['frames']['base' if fixed_camera else 'tcp']
    direction = 'color_optical_to_base' if fixed_camera else 'color_optical_to_active_tcp'
    if (result.get('session_id') != session['session_id'] or result.get('units') != 'm'
            or result.get('direction') != direction
            or result.get('parent_frame') != parent
            or result.get('child_frame') != session['frames']['optical']):
        raise ValueError('Hand-eye session, units or transform direction do not match')
    if not session['tcp_definition']['confirmed']:
        raise ValueError('The active controller TCP was not confirmed')
    key = 'T_bc' if fixed_camera else 'T_gc'
    if key not in result:
        raise ValueError('Missing ' + key + ' for ' + mode)
    calibrated = transform(result[key])
    output = dict(schema_version=1, session_id=session['session_id'], units='m',
                  calibration_mode=mode, direction=direction,
                  intrinsics_calibration_id=result.get('intrinsics_calibration_id'),
                  transform_convention='column_vectors: T_ab maps b to a',
                  device=session['device'], image_size=[session['factory_color_camera_info']['height'],
                                                       session['factory_color_camera_info']['width']],
                  tcp_definition=session['tcp_definition'],
                  fit_consistency=result.get('fit_consistency', {}),
                  validation=result['validation'], ros_mount=None)
    output[key] = describe_transform(calibrated, parent, session['frames']['optical'])
    if fixed_camera:
        gt = result.get('T_gt', result.get('reference_T_gt'))
        if gt is not None:
            if ('T_gt' in result and 'reference_T_gt' in result
                    and not np.allclose(transform(result['T_gt']), transform(result['reference_T_gt']), atol=1e-9)):
                raise ValueError('Conflicting board-to-TCP reference transforms')
            output['T_gt'] = describe_transform(
                gt, session['frames']['tcp'], session.get('board', {}).get('id', 'calibration_board'))
    lc = session.get('T_camera_link_color_optical')
    if lc is not None:
        if fixed_camera:
            # 相机固定：Base→光学相机，再消去内部 camera_link→光学变换。
            # 不乘活动 TCP 偏置，不把 UR 原生 base 改名为 world/base_link。
            mount = calibrated @ np.linalg.inv(transform(lc))
            mount_parent = session['frames']['base']
        else:
            # tool0→当前TCP + 标定出的 相机光学→TCP + 相机内部 TF 的逆。
            mount = (from_pose6(session['tcp_definition']['tool0_to_tcp_m_rotvec_rad'])
                     @ calibrated @ np.linalg.inv(transform(lc)))
            mount_parent = session['capture_parameters']['tf_prefix'] + 'tool0'
        output['ros_mount'] = describe_transform(
            mount, mount_parent, session['frames']['camera_link'])
    return output
