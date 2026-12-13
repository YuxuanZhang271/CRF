"""离线完整性检查和 MATLAB 结果导出，不连接或控制机器人。"""
import argparse
from collections import Counter
import json
from pathlib import Path
import shutil
import tempfile

import cv2
import numpy as np
from scipy.spatial.transform import Rotation
import yaml

from .dataset import load_records, GROUPS
from .geometry import transform, from_pose6, RobotState, stationary_bracket
from .results import camera_info, handeye_result, calibration_mode, require_fixed_board_mount


def check(root):
    root = Path(root).expanduser().resolve()
    session = json.loads((root / 'session.json').read_text(encoding='utf-8'))
    if session.get('schema_version') != 1 or session.get('units') != 'm':
        raise ValueError('Unsupported dataset schema/units')
    mode = calibration_mode(session)
    rows = load_records(root)
    rotations = []
    counts = Counter()
    for path, record in rows:
        if record['session_id'] != session['session_id']:
            raise ValueError('Session mismatch: ' + record['sample_id'])
        image = cv2.imread(str(path.parent / record['image_file']))
        if image is None or list(image.shape[:2]) != [record['image']['height'], record['image']['width']]:
            raise ValueError('Image dimensions disagree with record')
        info = session['factory_color_camera_info']
        if list(image.shape[:2]) != [info['height'], info['width']] or record['image']['frame_id'] != session['frames']['optical']:
            raise ValueError('Frozen camera profile/frame mismatch')
        if record['group'] in ('handeye', 'validation'):
            if mode == 'eye_to_hand':
                require_fixed_board_mount(session)
            robot = record.get('robot')
            if not robot or not session['tcp_definition']['confirmed']:
                raise ValueError('Missing actual robot data/TCP confirmation')
            matrix = transform(robot['T_bg'])
            if not np.allclose(matrix, from_pose6(robot['actual_tcp_pose_m_rotvec_rad']), atol=1e-9):
                raise ValueError('Matrix and UR rotation vector disagree')
            stamp = record['image']['ros_stamp_ns']
            if not robot['before']['ros_stamp_ns'] <= stamp <= robot['after']['ros_stamp_ns']:
                raise ValueError('Robot feedback does not bracket the image')
            cfg = session['capture_parameters']
            states = [RobotState(s['ros_stamp_ns'], s['received_monotonic_ns'],
                                 transform(s['T_bg']), np.asarray(s['joint_position_rad']),
                                 np.asarray(s['joint_velocity_rad_s']))
                      for s in robot['stationary_window']]
            before, after, _ = stationary_bracket(
                states, stamp, cfg['settle_sec'], cfg['verify_after_sec'], cfg['max_state_gap_sec'],
                cfg['max_joint_velocity_rad_s'], cfg['max_tcp_translation_m'], cfg['max_tcp_rotation_rad'])
            if not np.allclose(matrix, before.matrix, atol=1e-9):
                raise ValueError('Stored pose is not the exposure-bracketing actual feedback')
            if record['group'] == 'handeye':
                rotations.append(matrix[:3, :3])
        counts[record['group']] += 1
    print('Calibration mode:', mode)
    print('Images, sample IDs, session, units and pose pairing verified:', len(rows))
    for group in GROUPS:
        print(group + ': ' + str(counts[group]))
    if len(rotations) >= 3:
        vectors = np.array([Rotation.from_matrix(rotations[0].T @ r).as_rotvec() for r in rotations[1:]])
        singular = np.linalg.svd(vectors, compute_uv=False)
        print('Hand-eye rotation excitation singular values:', singular.tolist())
        if singular[1] < .05:
            print('INSUFFICIENT rotation excitation: add poses rotating around another axis.')
    if min(counts['intrinsics_check'], counts['validation']) < 3:
        print('Independent validation is optional; absent hold-out groups do not prevent direct calibration.')
    return counts


def export(root, intrinsic_file, handeye_file, output):
    root = Path(root).expanduser().resolve()
    session = json.loads((root / 'session.json').read_text(encoding='utf-8'))
    intrinsics = json.loads(Path(intrinsic_file).read_text(encoding='utf-8'))
    result = json.loads(Path(handeye_file).read_text(encoding='utf-8'))
    if (intrinsics.get('session_id') != session['session_id'] or intrinsics.get('units') != 'm'
            or not intrinsics.get('calibration_id')
            or intrinsics['calibration_id'] != result.get('intrinsics_calibration_id')
            or intrinsics.get('optical_frame') != session['frames']['optical']
            or list(intrinsics['image_size']) != [session['factory_color_camera_info']['height'],
                                                 session['factory_color_camera_info']['width']]):
        raise ValueError('Intrinsic session/frame/image size mismatch')
    camera = camera_info(intrinsics)
    handeye = handeye_result(session, result)
    output = Path(output).expanduser().resolve()
    if output.exists():
        raise ValueError('Output exists; choose a new export directory')
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.calibration_export_', dir=output.parent))
    try:
        for name, data in [('camera_info.yaml', camera), ('handeye.yaml', handeye)]:
            (temporary / name).write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding='utf-8')
        fixed_camera = handeye['calibration_mode'] == 'eye_to_hand'
        description = (
            'Units: meters. T_bc maps color optical coordinates into the native UR base.\n'
            'T_gt, when present, maps the rigidly attached board into the active controller TCP.\n'
            'ros_mount is base->camera_link, never tool0->camera_link.\n'
            if fixed_camera else
            'Units: meters. T_gc maps color optical coordinates into the active controller TCP.\n'
            'ros_mount is tool0->camera_link.\n')
        (temporary / 'README.txt').write_text(description +
            'camera_info.yaml uses ROS zero-based pixels; MATLAB principal points were reduced by one.\n'
            'No SDK calibration, alignment, TF or application configuration was changed.\n'
            'Before publishing camera_link, remove its existing mount TF publisher; one child has one parent.\n',
            encoding='utf-8')
        temporary.rename(output)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('check'); p.add_argument('dataset')
    p = sub.add_parser('export'); p.add_argument('dataset')
    p.add_argument('--intrinsics', required=True); p.add_argument('--handeye', required=True)
    p.add_argument('--output', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'check':
            check(args.dataset)
        else:
            export(args.dataset, args.intrinsics, args.handeye, args.output)
    except (ValueError, KeyError, OSError) as error:
        parser.exit(1, 'ERROR: ' + str(error) + '\n')
