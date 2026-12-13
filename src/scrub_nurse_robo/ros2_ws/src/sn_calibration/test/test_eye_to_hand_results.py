"""固定相机导出必须保留 Base 方向，且不能套用眼在手上的 TCP 偏置。"""
import copy
import json

import numpy as np
import pytest
import yaml

from sn_calibration.cli import check, export
from sn_calibration.dataset import Dataset
from sn_calibration.geometry import from_pose6
from sn_calibration.results import handeye_result


def fixed_session():
    return dict(
        schema_version=1, session_id='fixed-camera-test', units='m',
        calibration_mode='eye_to_hand',
        frames=dict(base='arm_base', tcp='active_tcp',
                    optical='camera_color_optical_frame', camera_link='camera_link'),
        board=dict(id='board_on_tool', attachment='active_tcp', mount_confirmed=True),
        tcp_definition=dict(confirmed=True, config_id='test',
                            tool0_to_tcp_m_rotvec_rad=[.2, -.1, .3, .4, -.2, .1]),
        capture_parameters=dict(tf_prefix='arm_'),
        device=dict(serial_number='synthetic'),
        factory_color_camera_info=dict(height=48, width=64),
        T_camera_link_color_optical=from_pose6([.01, -.02, .03, -.4, .7, -.5]).tolist())


def fixed_result():
    return dict(
        session_id='fixed-camera-test', units='m', calibration_mode='eye_to_hand',
        direction='color_optical_to_base', parent_frame='arm_base',
        child_frame='camera_color_optical_frame', intrinsics_calibration_id='i1',
        T_bc=from_pose6([.7, -.4, .8, .5, -.3, .2]).tolist(),
        T_gt=from_pose6([.02, .06, .15, .4, .1, -.2]).tolist(),
        fit_consistency=dict(available=True), validation=dict(available=False))


def fixed_intrinsics():
    return dict(
        session_id='fixed-camera-test', calibration_id='i1', units='m',
        optical_frame='camera_color_optical_frame', pixel_coordinates='matlab_1_based',
        image_size=[48, 64], focal_length=[50., 51.], principal_point=[33., 25.],
        radial_distortion=[.01, .02, .03], tangential_distortion=[.001, .002], skew=0.)


def test_fixed_camera_mount_excludes_tcp_offset_and_has_native_base_parent():
    session, result = fixed_session(), fixed_result()
    output = handeye_result(session, result)
    mount = np.asarray(output['ros_mount']['matrix'])
    lc = np.asarray(session['T_camera_link_color_optical'])
    bc = np.asarray(result['T_bc'])
    np.testing.assert_allclose(mount @ lc, bc, atol=1e-12)
    assert output['ros_mount']['parent_frame'] == 'arm_base'
    assert output['ros_mount']['child_frame'] == 'camera_link'
    assert output['T_bc']['parent_frame'] == 'arm_base'
    assert output['T_gt']['parent_frame'] == 'active_tcp'
    assert output['T_gt']['child_frame'] == 'board_on_tool'
    assert 'T_gc' not in output
    # A nonidentity TCP definition must not leak into fixed-camera mounting.
    other = copy.deepcopy(session)
    other['tcp_definition']['tool0_to_tcp_m_rotvec_rad'] = [0.] * 6
    np.testing.assert_allclose(handeye_result(other, result)['ros_mount']['matrix'], mount)


def test_fixed_board_on_tool_consistency_and_transform_direction():
    result = fixed_result()
    bc, gt = np.asarray(result['T_bc']), np.asarray(result['T_gt'])
    for pose in ([.1, .2, .3, .4, -.5, .2], [.4, -.2, .1, -.3, .2, .6]):
        bg = from_pose6(pose)
        ct = np.linalg.inv(bc) @ bg @ gt
        np.testing.assert_allclose(np.linalg.inv(bg) @ bc @ ct, gt, atol=1e-12)
        assert not np.allclose(np.linalg.inv(bg) @ np.linalg.inv(bc) @ ct, gt)


@pytest.mark.parametrize('field,value', [
    ('calibration_mode', 'eye_in_hand'),
    ('calibration_mode', 'unknown'),
    ('direction', 'color_optical_to_active_tcp'),
    ('parent_frame', 'tool0'),
    ('parent_frame', 'world'),
    ('child_frame', 'camera_link'),
    ('units', 'mm'),
    ('session_id', 'different'),
])
def test_fixed_result_rejects_wrong_mode_direction_frame_or_session(field, value):
    result = fixed_result()
    result[field] = value
    with pytest.raises(ValueError):
        handeye_result(fixed_session(), result)


def test_fixed_mode_requires_explicit_result_mode_and_expected_matrix():
    result = fixed_result()
    del result['calibration_mode']
    with pytest.raises(ValueError, match='calibration_mode'):
        handeye_result(fixed_session(), result)
    result = fixed_result()
    result['T_gc'] = result.pop('T_bc')
    with pytest.raises(ValueError, match='Missing T_bc'):
        handeye_result(fixed_session(), result)


def test_moving_session_rejects_fixed_result():
    session = fixed_session()
    del session['calibration_mode']  # Legacy datasets are moving-camera.
    with pytest.raises(ValueError, match='calibration_mode'):
        handeye_result(session, fixed_result())


@pytest.mark.parametrize('change', [dict(mount_confirmed=False),
                                   dict(attachment='fixed_in_base')])
def test_fixed_result_requires_confirmed_board_attachment(change):
    session = fixed_session()
    session['board'].update(change)
    with pytest.raises(ValueError, match='board attachment'):
        handeye_result(session, fixed_result())


def test_fixed_mount_optional_internal_tf_and_board_reference():
    session, result = fixed_session(), fixed_result()
    session['T_camera_link_color_optical'] = None
    del result['T_gt']
    output = handeye_result(session, result)
    assert output['ros_mount'] is None and 'T_gt' not in output
    np.testing.assert_allclose(output['T_bc']['matrix'], result['T_bc'])


def test_fixed_export_checks_intrinsics_and_preserves_mount_direction(tmp_path):
    for name, content in [('session.json', fixed_session()),
                          ('intrinsics.json', fixed_intrinsics()),
                          ('handeye.json', fixed_result())]:
        (tmp_path / name).write_text(json.dumps(content))
    output = tmp_path / 'export'
    export(tmp_path, tmp_path / 'intrinsics.json', tmp_path / 'handeye.json', output)
    exported = yaml.safe_load((output / 'handeye.yaml').read_text())
    assert exported['calibration_mode'] == 'eye_to_hand'
    assert exported['ros_mount']['parent_frame'] == 'arm_base'
    assert 'T_bc maps' in (output / 'README.txt').read_text()
    assert 'base->camera_link' in (output / 'README.txt').read_text()
    # Export never writes back to acquisition session metadata.
    assert json.loads((tmp_path / 'session.json').read_text()) == fixed_session()
    intrinsic = fixed_intrinsics()
    intrinsic['calibration_id'] = 'other'
    (tmp_path / 'intrinsics.json').write_text(json.dumps(intrinsic))
    with pytest.raises(ValueError, match='Intrinsic session'):
        export(tmp_path, tmp_path / 'intrinsics.json', tmp_path / 'handeye.json', tmp_path / 'bad')


def test_dataset_check_rejects_unknown_mode(tmp_path):
    session = fixed_session()
    session['calibration_mode'] = 'guess_from_tf'
    Dataset(tmp_path).freeze(session)
    with pytest.raises(ValueError, match='Unsupported calibration_mode'):
        check(tmp_path)


def test_dataset_check_rejects_unconfirmed_board_for_robot_samples(tmp_path):
    session = fixed_session()
    session['board']['mount_confirmed'] = False
    dataset = Dataset(tmp_path)
    dataset.freeze(session)
    dataset.save('handeye', np.zeros((48, 64, 3), dtype=np.uint8), dict(
        session_id=session['session_id'],
        image=dict(height=48, width=64, frame_id=session['frames']['optical'])))
    with pytest.raises(ValueError, match='board attachment'):
        check(tmp_path)
