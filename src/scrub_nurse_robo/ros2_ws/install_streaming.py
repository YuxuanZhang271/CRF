#!/usr/bin/env python3
"""Integrate the observer into a built sn_bringup launch file, never its source."""
import argparse
from pathlib import Path
import shutil
import tempfile

WORKSPACE = Path(__file__).resolve().parent
START = '# --- CRF stream observer (managed) ---'
END = '# --- end CRF stream observer ---'


def prepare_crf_install(install, models, vendor=None):
    """Check the isolated Humble build and stage missing assets outside the ROS sources."""
    for package in ('ur_dashboard_msgs', 'ur_controllers', 'ur_robot_driver'):
        if not (install / package / 'share' / package / 'package.sh').is_file():
            raise ValueError(f'Build the bundled {package} before preparing CRF.')
    paths = list((install / 'sn_detection/lib').glob('python*/site-packages/ultralytics'))
    if len(paths) != 1:
        raise ValueError('Expected one installed sn_detection Ultralytics package.')
    detector = paths[0]
    hand = install / 'sn_hand_detect/share/sn_hand_detect/models/hand_landmarker.task'
    if not (hand.parent.parent / 'package.xml').is_file():
        raise ValueError('Build sn_hand_detect before preparing CRF.')
    for target in (detector / 'models', detector / 'cfg/models', hand):
        if not target.resolve().is_relative_to(install.resolve()):
            raise ValueError(f'Expected an isolated, non-linked colcon install: {target}')
    for name in ('hand_landmarker.task', 'yolo26-obbpose-cadaver.pt'):
        if not (models / name).is_file():
            raise ValueError(f'Missing checkpoint: {models / name}')
    # The supplied snapshot excludes directories named models, including Python code.
    if not (detector / 'models').exists() or not (detector / 'cfg/models').exists():
        if not vendor:
            raise ValueError('Missing ultralytics.models. Supply --ultralytics-from with the matching vendor directory.')
        for name in ('__init__.py', 'nn/tasks.py', 'cfg/default.yaml'):
            if (detector / name).read_bytes() != (vendor / name).read_bytes():
                raise ValueError(f'Incompatible Ultralytics source: {vendor / name}')
        if not (vendor / 'models/yolo/model.py').is_file() or not (vendor / 'cfg/models').is_dir():
            raise ValueError(f'Incomplete Ultralytics source: {vendor}')
        for name in ('models', 'cfg/models'):
            if not (detector / name).exists():
                shutil.copytree(vendor / name, detector / name,
                                ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    if not (detector / 'models/yolo/model.py').is_file() or not (detector / 'models/__init__.py').is_file():
        raise ValueError('Incomplete existing models directory. Rebuild sn_detection in a clean install.')
    hand.parent.mkdir(parents=True, exist_ok=True)
    if not hand.exists():
        shutil.copyfile(models / hand.name, hand)


def crf_launch(base):
    """Adapt only the bundled no-microphone deployment, including earlier manual installs."""
    mic = 'mic_share=os.path.join(sn_bringup_share, "../../../../src/wheeltec_mic/wheeltec_mic_aiui")'
    for lookup in ('get_package_share_directory("wheeltec_mic_aiui")',
                   'os.path.join(os.environ["SN_WORKSPACE_DIR"], "src/wheeltec_mic/wheeltec_mic_aiui")'):
        base = base.replace('mic_share=' + lookup, mic)
    detector = '"ros2", "run", "sn_detection", "grasp_pose_detect_node",'
    base = base.replace('"bash", detector_script,', detector)
    # Keep the process environment local to the detector and honor explicit model overrides.
    cwd = 'cwd=workspace_path,'
    model = 'os.path.join(workspace_path, "../../../models/scrub-nurse/yolo26-obbpose-cadaver.pt")'
    env = 'additional_env={"SN_MODEL_PATH": os.environ.get("SN_MODEL_PATH") or ' + model + '},'
    if mic not in base or detector not in base or base.count(cwd) != 1:
        raise ValueError('Unexpected bundled launch file. Rebuild sn_bringup first.')
    if env not in base:
        base = base.replace(cwd, cwd + '\n        ' + env)
    return base.replace("'start_mic', default_value='true'", "'start_mic', default_value='false'")


def integrate(workspace, repo, *, crf_no_mic=False, vendor=None):
    install = workspace / 'install'
    suffix = Path('share/sn_bringup/bringup/full_system.launch.py')
    paths = [p for p in (install / 'sn_bringup' / suffix, install / suffix) if p.is_file()]
    if len(paths) != 1:
        raise ValueError('Expected one installed sn_bringup. Build the ROS workspace first.')
    launch = paths[0]
    if not launch.parent.resolve().is_relative_to(install.resolve()) or launch.parent.is_symlink():
        raise ValueError('Use a regular colcon install, without a linked bringup directory.')
    src = repo / 'src'
    if not (src / 'utilities/scrub_stream/ros_observer.py').is_file():
        raise ValueError('Run this installer from the complete CRF checkout.')
    original = launch.read_text(encoding='utf-8')
    base, marker, previous = original.partition(START)
    if marker and not previous.rstrip().endswith(END):
        raise ValueError('Local changes follow the managed block. Rebuild sn_bringup before installing.')
    if 'def generate_launch_description():' not in base:
        raise ValueError('Unexpected installed full_system.launch.py')
    if 'utilities.scrub_stream.ros_observer' in base:
        raise ValueError('This launch already includes the observer. Skip install_streaming.py.')
    if crf_no_mic:
        if workspace != repo / 'src/scrub_nurse_robo/ros2_ws' or install.is_symlink():
            raise ValueError('--crf-no-mic requires the bundled CRF workspace.')
        base = crf_launch(base)
        prepare_crf_install(install, repo / 'models/scrub-nurse', vendor)
    # Extend the installed description after its launch arguments, respecting all CLI overrides.
    code = base.rstrip() + '\n\n' + START + '\n' + f"""
_crf_base_description = generate_launch_description


def generate_launch_description():
    import sys
    from launch.actions import ExecuteProcess
    from launch.substitutions import LaunchConfiguration
    description = _crf_base_description()
    description.add_action(ExecuteProcess(
        cmd=[sys.executable, '-m', 'utilities.scrub_stream.ros_observer',
             '--ros-args',
             '-p', ['align_depth:=', LaunchConfiguration('align_depth')],
             '-p', ['mqtt_host:=', LaunchConfiguration('mqtt_host')],
             '-p', ['mqtt_port:=', LaunchConfiguration('mqtt_port')],
             '-p', ['mqtt_tls:=', LaunchConfiguration('mqtt_tls')],
             '-p', ['mqtt_ca_file:="', LaunchConfiguration('mqtt_ca_file'), '"'],
             '-p', ['start_mqtt:=', LaunchConfiguration('start_mqtt')]],
        cwd={str(src)!r}, output='screen', name='scrub_stream_observer'))
    return description
""" + END + '\n'
    compile(code, str(launch), 'exec')
    if original != code:
        # Atomic replacement replaces a file symlink itself, never the linked source.
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=launch.parent, delete=False) as output:
            output.write(code)
        temporary = Path(output.name)
        try:
            temporary.chmod(launch.stat().st_mode & 0o777)
            temporary.replace(launch)
        finally:
            temporary.unlink(missing_ok=True)
    return launch


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=WORKSPACE)
    parser.add_argument('--crf-no-mic', action='store_true', help='Prepare the bundled Ubuntu build without WheelTec audio')
    parser.add_argument('--ultralytics-from', type=Path, help='Trusted original sn_detection/ultralytics directory')
    args = parser.parse_args()
    if args.ultralytics_from and not args.crf_no_mic:
        parser.error('--ultralytics-from requires --crf-no-mic')
    print('Streaming integrated into', integrate(args.workspace.resolve(), WORKSPACE.parents[2],
                                                crf_no_mic=args.crf_no_mic, vendor=args.ultralytics_from))
