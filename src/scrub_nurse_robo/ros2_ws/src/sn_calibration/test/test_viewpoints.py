"""视点解析与低速静止到静止轨迹时长验证。"""
import numpy as np
import pytest
import yaml

from sn_calibration.geometry import JOINTS
from sn_calibration.viewpoints import load_viewpoints, motion_duration


def test_image_capture_compatible_and_reorders_joint_names(tmp_path):
    file = tmp_path/'views.yaml'
    names=list(JOINTS)[::-1]
    file.write_text(yaml.safe_dump(dict(joint_names=names,viewpoints=[
        dict(name='a',joints=[0,1,2,3,4,5],move_seconds=5,dwell_seconds=1),
        dict(name='b',joints=[0,1,2,3,4,5],group='validation') ])))
    joint_names,views=load_viewpoints(file,default_group='intrinsics')
    assert joint_names==list(JOINTS)
    assert views[0]['joints']==[5,4,3,2,1,0]
    assert [v['group'] for v in views]==['intrinsics','validation']


@pytest.mark.parametrize('bad', [dict(joints=[0]*5),dict(joints=[float('nan')]*6),
                                 dict(move_seconds=0),dict(dwell_seconds=-1),dict(group='unknown')])
def test_invalid_plan_rejected_before_motion(tmp_path,bad):
    view=dict(name='a',joints=[0]*6,move_seconds=5,dwell_seconds=1);view.update(bad)
    path=tmp_path/'views.yaml';path.write_text(yaml.safe_dump(dict(joint_names=list(JOINTS),viewpoints=[view])))
    with pytest.raises(ValueError):load_viewpoints(path)


def test_duration_respects_peak_velocity_and_acceleration():
    start=np.array([.1,.2,.3,.4,.5,.6]);goal=np.array([1.,-.2,.1,1.5,-1.,.6])
    duration=motion_duration(start,goal,5.,.15,.3)
    u=np.linspace(0,1,10001)
    velocity=(goal-start)[:,None]*(30*u**2-60*u**3+30*u**4)/duration
    acceleration=(goal-start)[:,None]*(60*u-180*u**2+120*u**3)/duration**2
    assert np.max(np.abs(velocity))<=.15*.8+1e-9
    assert np.max(np.abs(acceleration))<=.3*.8+1e-9
    assert motion_duration(start,start,5.,.15,.3)==5.
