"""Load and validate per-PC deployment profiles shared with the PowerShell launcher."""

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utilities.constants import (
    CONFIG_SCHEMA_VERSION,
    DRIVER_CONFIGURATIONS,
    DRIVER_FEEDBACK_MODES,
    FLEX_ENDO_DEVICE,
    JOG_SPEED_SCALES,
    PROJECT_ROOT,
    SUPPORTED_DEVICES,
)


CONFIG_DIR = PROJECT_ROOT / 'config'
DEFAULT_INTRINSICS_PATH = PROJECT_ROOT / 'calibration' / 'camera_intrinsics.json'


def load_device_profile(device, config_dir=None):
    """Load a complete local profile, falling back to its tracked example."""
    if device not in SUPPORTED_DEVICES:
        raise ValueError(f'Unsupported device profile: {device!r}')
    directory = Path(config_dir) if config_dir is not None else CONFIG_DIR
    local_path = directory / f'{device}.local.json'
    path = local_path if local_path.is_file() else directory / f'{device}.example.json'
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except OSError as error:
        raise ValueError(f'Could not read configuration profile {path}: {error}') from error
    except json.JSONDecodeError as error:
        raise ValueError(f'Invalid JSON in configuration profile {path}: {error}') from error
    if not isinstance(value, dict):
        raise ValueError(f'Configuration profile must contain a JSON object: {path}')
    if type(value.get('schema_version')) is not int or value['schema_version'] != CONFIG_SCHEMA_VERSION:
        raise ValueError(f'Unsupported configuration schema version in {path}')
    if value.get('device') != device:
        raise ValueError(f'Configuration profile {path} must declare device {device!r}')
    _validate_common(value, path)
    return value, path.resolve()


def _object(value, key, path):
    section = value.get(key)
    if not isinstance(section, dict):
        raise ValueError(f'{path}: expected "{key}" to be an object')
    return section


def _string(value, path, *, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(f'{path}: expected a non-empty string')
    return value


def _integer(value, path, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f'{path}: expected an integer from {minimum} to {maximum}')
    return value


def _number(value, path, minimum=None, maximum=None, *, nonzero=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f'{path}: expected a finite number')
    if minimum is not None and value < minimum:
        raise ValueError(f'{path}: must be at least {minimum}')
    if maximum is not None and value > maximum:
        raise ValueError(f'{path}: must be at most {maximum}')
    if nonzero and value == 0:
        raise ValueError(f'{path}: must not be zero')
    return float(value)


def _vector3(value, path):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f'{path}: expected three numeric coordinates')
    return tuple(_number(item, f'{path}[{index}]') for index, item in enumerate(value))


def stream_address(value, path):
    import ipaddress
    if 'streaming' not in value:
        # Older complete local profiles predate this section.
        example = CONFIG_DIR / f"{value['device']}.example.json"
        value = json.loads(example.read_text(encoding='utf-8'))
    settings = _object(value, 'streaming', path)
    if type(settings.get('enabled')) is not bool:
        raise ValueError(f'{path}.streaming.enabled: expected true or false')
    host = _string(settings.get('host'), f'{path}.streaming.host')
    try:
        address = 'auto' if host == 'auto' else ipaddress.ip_address(host)
    except ValueError as error:
        raise ValueError(f'{path}.streaming.host: expected an IP address') from error
    port = _integer(settings.get('port'), f'{path}.streaming.port', 1, 65535)
    return (str(address) if settings['enabled'] else None), port


def _validate_common(value, path):
    mqtt = _object(value, 'mqtt', path)
    _string(mqtt.get('broker_host'), f'{path}.mqtt.broker_host')
    _integer(mqtt.get('broker_port'), f'{path}.mqtt.broker_port', 1, 65535)
    _integer(mqtt.get('heartbeat_interval_s'), f'{path}.mqtt.heartbeat_interval_s', 1, 3600)
    recording = _object(value, 'recording', path)
    _integer(recording.get('segment_seconds'), f'{path}.recording.segment_seconds', 1, 86400)
    _integer(recording.get('state_hz'), f'{path}.recording.state_hz', 1, 1000)


@dataclass(frozen=True)
class FlexEndoSettings:
    """Validated settings consumed by the flex-endo PC app and launcher."""

    profile_path: Path
    stream_host: str | None
    stream_port: int | None
    broker_host: str
    broker_port: int
    heartbeat_interval_s: int
    manage_broker: bool
    allow_anonymous: bool | None
    web_host: str
    web_port: int
    flex_endo_enabled: bool
    llm_enabled: bool
    scope_enabled: bool
    robot_ip: str
    relay_port: int
    urdf_path: Path
    rcm_local: tuple
    tip_local: tuple
    jog_speed_scale: int
    driver_configuration: str
    driver_feedback: str
    gas_port: str
    water_velocity: float
    camera_index: int
    camera_width: int
    camera_height: int
    camera_fps: int
    camera_fourcc: str
    camera_intrinsics_path: Path
    camera_roll_offset_deg: float
    model_path: Path
    surgical_model_path: Path
    temporal_model_path: Path
    stage_tips_path: Path
    recordings_dir: Path
    segment_seconds: int
    state_hz: int
    llm_config_path: Path
    microphone: str | None
    dual_mic: bool
    reference_microphone: str | None

    def app_defaults(self):
        """Return the internal app defaults; explicit disable flags can only disable more."""
        return {
            'settings_path': str(self.profile_path),
            'stream_host': self.stream_host,
            'stream_port': self.stream_port,
            'mqtt_broker_host': self.broker_host,
            'mqtt_broker_port': self.broker_port,
            'mqtt_manage_broker': self.manage_broker,
            'mqtt_allow_anonymous': self.allow_anonymous,
            'mqtt_heartbeat_interval_s': self.heartbeat_interval_s,
            'no_flex_endo': not self.flex_endo_enabled,
            'no_llm': not self.llm_enabled,
            'no_scope': not self.scope_enabled,
            'flex_driver_configuration': self.driver_configuration,
            'flex_driver_feedback': self.driver_feedback,
            'gas_port': self.gas_port,
            'water_velocity': self.water_velocity,
            'urdf': self.urdf_path,
            'robot_ip': self.robot_ip,
            'relay_port': self.relay_port,
            'port_web': self.web_port,
            'host_web': self.web_host,
            'rcm_local': list(self.rcm_local),
            'tip_local': list(self.tip_local),
            'jog_speed_scale': self.jog_speed_scale,
            'camera_index': self.camera_index,
            'camera_width': self.camera_width,
            'camera_height': self.camera_height,
            'camera_fps': self.camera_fps,
            'camera_fourcc': self.camera_fourcc,
            'camera_intrinsics_path': self.camera_intrinsics_path,
            'camera_roll_offset_deg': self.camera_roll_offset_deg,
            'model': self.model_path,
            'surgical_model': self.surgical_model_path,
            'temporal_model': self.temporal_model_path,
            'stage_tips': self.stage_tips_path,
            'recordings_dir': self.recordings_dir,
            'recording_segment_seconds': self.segment_seconds,
            'recording_state_hz': self.state_hz,
            'llm_config': self.llm_config_path,
            'microphone': self.microphone,
            'dual_mic': self.dual_mic,
            'reference_microphone': self.reference_microphone,
        }


def load_flex_endo_settings(config_dir=None):
    value, path = load_device_profile(FLEX_ENDO_DEVICE, config_dir)
    web = _object(value, 'web', path)
    robot = _object(value, 'robot', path)
    driver = _object(value, 'flex_driver', path)
    camera = _object(value, 'camera', path)
    perception = _object(value, 'perception', path)
    voice = _object(value, 'voice', path)
    components = _object(value, 'components', path)
    recording = _object(value, 'recording', path)

    for key in ('flex_endo', 'llm', 'scope'):
        if type(components.get(key)) is not bool:
            raise ValueError(f'{path}.components.{key}: expected true or false')

    build = driver.get('configuration')
    if build not in DRIVER_CONFIGURATIONS:
        raise ValueError(f'{path}.flex_driver.configuration: expected one of {DRIVER_CONFIGURATIONS}')
    feedback = driver.get('feedback')
    if feedback not in DRIVER_FEEDBACK_MODES:
        raise ValueError(f'{path}.flex_driver.feedback: expected one of {DRIVER_FEEDBACK_MODES}')
    gas_port = _string(driver.get('gas_port'), f'{path}.flex_driver.gas_port')
    if re.fullmatch(r'COM[0-9]+', gas_port) is None:
        raise ValueError(f'{path}.flex_driver.gas_port: expected a COM port such as COM4')

    rcm_local = _vector3(robot.get('rcm_local'), f'{path}.robot.rcm_local')
    tip_local = _vector3(robot.get('tip_local'), f'{path}.robot.tip_local')
    jog_speed_scale = _integer(robot.get('jog_speed_scale'), f'{path}.robot.jog_speed_scale',
                               min(JOG_SPEED_SCALES), max(JOG_SPEED_SCALES))
    if jog_speed_scale not in JOG_SPEED_SCALES:
        raise ValueError(f'{path}.robot.jog_speed_scale: expected one of {JOG_SPEED_SCALES}')
    camera_fourcc = _string(camera.get('fourcc'), f'{path}.camera.fourcc')
    if re.fullmatch(r'[A-Z0-9]{4}', camera_fourcc) is None:
        raise ValueError(f'{path}.camera.fourcc: expected four uppercase letters or digits')

    stream_host, stream_port = stream_address(value, path)
    mqtt = value['mqtt']
    if type(mqtt.get('manage_broker', True)) is not bool:
        raise ValueError(f'{path}.mqtt.manage_broker: expected true or false')
    if 'allow_anonymous' in mqtt and type(mqtt['allow_anonymous']) is not bool:
        raise ValueError(f'{path}.mqtt.allow_anonymous: expected true or false')

    dual_mic = voice.get('dual_mic', False)
    if type(dual_mic) is not bool:
        raise ValueError(f'{path}.voice.dual_mic: expected true or false')
    reference = voice.get('reference_microphone')
    if reference is not None:
        reference = _string(reference, f'{path}.voice.reference_microphone')
    microphone = voice.get('microphone')
    if microphone is not None:
        microphone = _string(microphone, f'{path}.voice.microphone')
    return FlexEndoSettings(
        profile_path=path, stream_host=stream_host, stream_port=stream_port,
        manage_broker=mqtt.get('manage_broker', True),
        allow_anonymous=mqtt.get('allow_anonymous'),
        broker_host=_string(mqtt['broker_host'], f'{path}.mqtt.broker_host'),
        broker_port=_integer(mqtt['broker_port'], f'{path}.mqtt.broker_port', 1, 65535),
        heartbeat_interval_s=_integer(mqtt['heartbeat_interval_s'],
                                       f'{path}.mqtt.heartbeat_interval_s', 1, 3600),
        web_host=_string(web.get('host'), f'{path}.web.host'),
        web_port=_integer(web.get('port'), f'{path}.web.port', 1, 65535),
        flex_endo_enabled=components['flex_endo'],
        llm_enabled=components['llm'],
        scope_enabled=components['scope'],
        robot_ip=_string(robot.get('ip'), f'{path}.robot.ip'),
        relay_port=_integer(robot.get('relay_port'), f'{path}.robot.relay_port', 1, 65535),
        urdf_path=_path(robot.get('urdf'), f'{path}.robot.urdf'),
        rcm_local=rcm_local,
        tip_local=tip_local,
        jog_speed_scale=jog_speed_scale,
        driver_configuration=build,
        driver_feedback=feedback,
        gas_port=gas_port,
        water_velocity=_number(driver.get('water_velocity'), f'{path}.flex_driver.water_velocity',
                               -30, 30, nonzero=True),
        camera_index=_integer(camera.get('index'), f'{path}.camera.index', 0, 255),
        camera_width=_integer(camera.get('width'), f'{path}.camera.width', 1, 8192),
        camera_height=_integer(camera.get('height'), f'{path}.camera.height', 1, 8192),
        camera_fps=_integer(camera.get('fps'), f'{path}.camera.fps', 1, 120),
        camera_fourcc=camera_fourcc,
        camera_intrinsics_path=_path(camera.get('intrinsics_path', str(DEFAULT_INTRINSICS_PATH)),
                                     f'{path}.camera.intrinsics_path'),
        camera_roll_offset_deg=_number(camera.get('roll_offset_deg'),
                                       f'{path}.camera.roll_offset_deg', -180, 180),
        model_path=_path(perception.get('model'), f'{path}.perception.model'),
        surgical_model_path=_path(perception.get('surgical_model'),
                                  f'{path}.perception.surgical_model'),
        temporal_model_path=_path(perception.get('temporal_model'),
                                  f'{path}.perception.temporal_model'),
        stage_tips_path=_path(perception.get('stage_tips'), f'{path}.perception.stage_tips'),
        recordings_dir=_path(recording.get('directory'), f'{path}.recording.directory'),
        segment_seconds=_integer(recording.get('segment_seconds'),
                                 f'{path}.recording.segment_seconds', 1, 86400),
        state_hz=_integer(recording.get('state_hz'), f'{path}.recording.state_hz', 1, 1000),
        llm_config_path=_path(voice.get('settings'), f'{path}.voice.settings'),
        microphone=microphone, dual_mic=dual_mic, reference_microphone=reference,
    )


def _path(value, label):
    path = Path(_string(value, label))
    return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description='Validate the active flex-endo device profile.')
    parser.add_argument('--validate', action='store_true', help='Validate settings before starting hardware')
    args = parser.parse_args(argv)
    if not args.validate:
        parser.error('Use --validate.')
    try:
        settings = load_flex_endo_settings()
    except ValueError as error:
        parser.exit(2, f'Invalid flex-endo settings: {error}\n')
    print(f'Validated flex-endo settings: {settings.profile_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
