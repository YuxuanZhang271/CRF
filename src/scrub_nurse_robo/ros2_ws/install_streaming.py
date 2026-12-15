#!/usr/bin/env python3
"""Integrate the observer into a built sn_bringup launch file, never its source."""
import argparse
from pathlib import Path
import tempfile

WORKSPACE = Path(__file__).resolve().parent
START = '# --- CRF stream observer (managed) ---'
END = '# --- end CRF stream observer ---'


def integrate(workspace, repo):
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
    args = parser.parse_args()
    print('Streaming integrated into', integrate(args.workspace.resolve(), WORKSPACE.parents[2]))
