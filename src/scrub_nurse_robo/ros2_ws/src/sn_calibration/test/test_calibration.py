"""离线验证坐标方向、图像配对、真实反馈停稳和像素约定。"""
import copy
import json
from types import SimpleNamespace as Obj

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from sn_calibration.dataset import Dataset, load_records
from sn_calibration.geometry import (JOINTS, RobotState, decode_state, from_pose6,
                                     pose6, stationary_bracket, transform)
from sn_calibration.results import camera_info, handeye_result
from sn_calibration.cli import check, export


def state(stamp, matrix=None, dq=0.):
    return RobotState(round(stamp*1e9), round(stamp*1e9),
                      np.eye(4) if matrix is None else matrix,
                      np.zeros(6), np.full(6, dq))


def session():
    return dict(schema_version=1, session_id='synthetic', units='m',
                frames=dict(base='base', tcp='ur_active_tcp', optical='camera1_color_optical_frame', camera_link='camera1_link'),
                tcp_definition=dict(confirmed=True, config_id='test',
                                    tool0_to_tcp_m_rotvec_rad=[.01, -.02, .16, .1, 0., .3]),
                capture_parameters=dict(tf_prefix=''),
                device=dict(serial_number='synthetic'),
                factory_color_camera_info=dict(height=48,width=64),
                T_camera_link_color_optical=from_pose6([.01,.02,.03,-.5,.5,-.5]).tolist())


def intrinsic():
    return dict(calibration_id='intrinsics_v1', session_id='synthetic', units='m', optical_frame='camera1_color_optical_frame',
                pixel_coordinates='matlab_1_based', image_size=[48,64], focal_length=[50.,51.],
                principal_point=[33.,25.], radial_distortion=[.01,.02,.03],
                tangential_distortion=[.001,.002], skew=0.)


def result():
    return dict(intrinsics_calibration_id='intrinsics_v1', session_id='synthetic', units='m', direction='color_optical_to_active_tcp',
                parent_frame='ur_active_tcp', child_frame='camera1_color_optical_frame',
                T_gc=from_pose6([.03,.08,-.1,.4,-.3,.2]).tolist(), validation={})


@pytest.mark.parametrize('angle', [0.,1e-10,.8,np.pi])
def test_ur_rotvec_round_trip(angle):
    p = [.2,-.5,.6,angle,0.,0.]
    np.testing.assert_allclose(from_pose6(pose6(from_pose6(p))),from_pose6(p),atol=1e-10)


def test_decode_actual_tcp_not_moveit_or_euler():
    q = Rotation.from_rotvec([.3,-.4,.5]).as_quat()
    tcp = dict(zip(['position.'+a for a in 'xyz']+['orientation.'+a for a in 'xyzw'],[.1,.2,.3,*q]))
    rows = [tcp]+[dict(position=.2,velocity=.001) for _ in JOINTS]
    msg = Obj(joint_names=['tcp_pose',*JOINTS],
              interface_values=[Obj(interface_names=list(d),values=list(d.values())) for d in rows],
              header=Obj(stamp=Obj(sec=2,nanosec=3)))
    decoded = decode_state(msg,'',123)
    np.testing.assert_allclose(pose6(decoded.matrix),[.1,.2,.3,.3,-.4,.5],atol=1e-10)
    assert decoded.stamp_ns == 2_000_000_003
    msg.joint_names[0] = 'missing'
    with pytest.raises(ValueError,match='Missing actual TCP'):
        decode_state(msg,'',123)


def test_stationary_exposure_requires_before_after_and_full_window():
    states = [state(t) for t in np.arange(1.,2.01,.01)]
    before,after,window = stationary_bracket(states,1_800_000_000,.5,.1,.03,.01,.0005,.002)
    assert before.stamp_ns <= 1_800_000_000 <= after.stamp_ns
    assert len(window)>50
    with pytest.raises(ValueError,match='complete exposure'):
        stationary_bracket(states[:80],1_800_000_000,.5,.1,.03,.01,.0005,.002)
    states[55].velocities[2] = .03
    with pytest.raises(ValueError,match='moving'):
        stationary_bracket(states,1_800_000_000,.5,.1,.03,.01,.0005,.002)


@pytest.mark.parametrize('cause',['gap','translation','rotation'])
def test_stationary_rejects_gaps_and_drift(cause):
    states = [state(t) for t in np.arange(1.,2.01,.01)]
    if cause == 'gap':
        del states[45:55]
    elif cause == 'translation':
        states[55].matrix[0,3] = .001
    else:
        states[55].matrix[:3,:3] = Rotation.from_rotvec([0.,.01,0.]).as_matrix()
    with pytest.raises(ValueError):
        stationary_bracket(states,1_800_000_000,.5,.1,.03,.01,.0005,.002)


def test_image_and_record_commit_atomically_and_detect_tampering(tmp_path):
    dataset = Dataset(tmp_path)
    dataset.freeze(session())
    image = np.zeros((48,64,3),dtype=np.uint8)
    for _ in range(2):
        dataset.save('intrinsics',image,dict(session_id='synthetic'))
    records = load_records(tmp_path)
    assert len(records)==2 and records[0][1]['sample_id']!=records[1][1]['sample_id']
    assert not list((tmp_path/'samples').glob('.*'))
    with pytest.raises(ValueError,match='Frozen session'):
        dataset.freeze(dict(session(), units='mm'))
    (records[0][0].parent/'image.png').write_bytes(b'changed')
    with pytest.raises(ValueError,match='hash mismatch'):
        load_records(tmp_path)


def test_camera_export_pixel_origin_and_distortion_order():
    info = camera_info(intrinsic())
    assert info['camera_matrix']['data']==[50.,0.,32.,0.,51.,24.,0.,0.,1.]
    assert info['distortion_coefficients']['data']==[.01,.02,.001,.002,.03]
    wrong = dict(intrinsic(), pixel_coordinates='unknown')
    with pytest.raises(ValueError):camera_info(wrong)


def test_mount_chain_matches_known_physical_transforms():
    s,r = session(),result()
    output = handeye_result(s,r)
    tg = from_pose6(s['tcp_definition']['tool0_to_tcp_m_rotvec_rad'])
    gc = np.array(r['T_gc']); lc = np.array(s['T_camera_link_color_optical'])
    actual = np.array(output['ros_mount']['matrix'])
    np.testing.assert_allclose(actual@lc,tg@gc,atol=1e-12)
    # 固定标定板：T_bg * T_gc * T_ct 必须与机器人姿态无关。
    bt = from_pose6([.5,.1,.2,.2,.4,.1])
    for p in ([.1,.2,.3,.4,.1,-.1],[.2,-.1,.4,-.3,.3,.2]):
        bg = from_pose6(p); ct = np.linalg.inv(bg@gc)@bt
        np.testing.assert_allclose(bg@gc@ct,bt,atol=1e-12)
        assert not np.allclose(bg@np.linalg.inv(gc)@ct,bt)


@pytest.mark.parametrize('change',[dict(units='mm'),dict(direction='tcp_to_camera'),dict(session_id='other')])
def test_refuse_mismatched_result(change):
    with pytest.raises(ValueError):handeye_result(session(),dict(result(),**change))


def test_export_is_explicit_and_does_not_overwrite(tmp_path):
    source=tmp_path/'data';source.mkdir()
    for name,content in [('session.json',session()),('intrinsics.json',intrinsic()),('handeye.json',result())]:
        (source/name).write_text(json.dumps(content))
    output=tmp_path/'export'
    export(source,source/'intrinsics.json',source/'handeye.json',output)
    assert (output/'camera_info.yaml').is_file() and (output/'handeye.yaml').is_file()
    with pytest.raises(ValueError,match='exists'):
        export(source,source/'intrinsics.json',source/'handeye.json',output)


def test_wrong_se3_is_rejected():
    bad=np.eye(4);bad[0,0]=-1
    with pytest.raises(ValueError):transform(bad)


def test_reader_ignores_uncommitted_directory_and_save_rolls_back(tmp_path, monkeypatch):
    dataset=Dataset(tmp_path)
    temporary=tmp_path/'samples'/'.unfinished';temporary.mkdir()
    (temporary/'record.json').write_text('{partial')
    assert load_records(tmp_path)==[]
    monkeypatch.setattr('sn_calibration.dataset.cv2.imwrite', lambda *a:False)
    with pytest.raises(OSError,match='PNG save'):
        dataset.save('handeye',np.zeros((48,64,3),np.uint8),{})
    assert list((tmp_path/'samples').iterdir())==[temporary]


def test_export_rejects_mixing_intrinsic_versions(tmp_path):
    for name,content in [('session.json',session()),('intrinsics.json',intrinsic()),
                         ('handeye.json',dict(result(),intrinsics_calibration_id='another_version'))]:
        (tmp_path/name).write_text(json.dumps(content))
    with pytest.raises(ValueError,match='Intrinsic session'):
        export(tmp_path,tmp_path/'intrinsics.json',tmp_path/'handeye.json',tmp_path/'out')
