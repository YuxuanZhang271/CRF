import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from utilities.config import load_flex_endo_settings, load_device_profile


class DeviceProfileTests(unittest.TestCase):
    def test_mqtt_anonymous_gateway_requires_a_boolean(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            local = json.loads((ROOT / 'config/flex-endo.example.json').read_text())
            path = directory / 'flex-endo.local.json'
            self.assertIs(local['mqtt'].pop('allow_anonymous'), False)
            path.write_text(json.dumps(local))
            self.assertIsNone(load_flex_endo_settings(directory).allow_anonymous)
            for flag in (True, False, 'false', 1, None):
                with self.subTest(flag=flag):
                    local['mqtt']['allow_anonymous'] = flag
                    path.write_text(json.dumps(local))
                    if type(flag) is bool:
                        defaults = load_flex_endo_settings(directory).app_defaults()
                        self.assertIs(defaults['mqtt_allow_anonymous'], flag)
                    else:
                        with self.assertRaisesRegex(ValueError, 'mqtt.allow_anonymous'):
                            load_flex_endo_settings(directory)

    def test_broker_ownership_defaults_to_managed(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            local = json.loads((ROOT / 'config/flex-endo.example.json').read_text())
            path = directory / 'flex-endo.local.json'
            self.assertIs(local['mqtt'].pop('manage_broker'), True)
            path.write_text(json.dumps(local))
            self.assertTrue(load_flex_endo_settings(directory).manage_broker)
            local['mqtt']['manage_broker'] = False
            path.write_text(json.dumps(local))
            self.assertFalse(load_flex_endo_settings(directory).app_defaults()['mqtt_manage_broker'])
            local['mqtt']['manage_broker'] = 1
            path.write_text(json.dumps(local))
            with self.assertRaisesRegex(ValueError, 'mqtt.manage_broker'):
                load_flex_endo_settings(directory)

    def test_microphone_profile_and_legacy_defaults(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            local = json.loads((ROOT / 'config/flex-endo.example.json').read_text())
            path = directory / 'flex-endo.local.json'
            voice = local['voice']
            voice.pop('dual_mic')
            voice.pop('reference_microphone')
            path.write_text(json.dumps(local))
            self.assertFalse(load_flex_endo_settings(directory).dual_mic)
            voice.update(dual_mic=True, microphone='Headset', reference_microphone='Room')
            path.write_text(json.dumps(local))
            defaults = load_flex_endo_settings(directory).app_defaults()
            self.assertTrue(defaults['dual_mic'])
            self.assertEqual(defaults['reference_microphone'], 'Room')
            voice.update(dual_mic='false')
            path.write_text(json.dumps(local))
            with self.assertRaisesRegex(ValueError, 'dual_mic'):
                load_flex_endo_settings(directory)

    def test_flex_endo_example_supplies_app_and_launcher_defaults(self):
        settings = load_flex_endo_settings()

        self.assertEqual(settings.robot_ip, '192.168.1.10')
        self.assertEqual(settings.gas_port, 'COM4')
        self.assertEqual(settings.driver_configuration, 'Debug')
        self.assertEqual((settings.camera_width, settings.camera_height, settings.camera_fps),
                         (1504, 1504, 30))
        self.assertEqual(settings.app_defaults()['port_web'], 8080)
        self.assertFalse(settings.app_defaults()['no_flex_endo'])
        self.assertFalse(settings.app_defaults()['no_llm'])
        self.assertFalse(settings.app_defaults()['no_scope'])

    def test_local_profile_takes_precedence_over_example(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_dir = Path(temporary)
            shutil.copyfile(ROOT / 'config/flex-endo.example.json',
                            config_dir / 'flex-endo.example.json')
            local = json.loads((config_dir / 'flex-endo.example.json').read_text())
            local['web']['port'] = 8091
            (config_dir / 'flex-endo.local.json').write_text(json.dumps(local))

            settings = load_flex_endo_settings(config_dir)

            self.assertEqual(settings.web_port, 8091)
            self.assertEqual(settings.profile_path, config_dir / 'flex-endo.local.json')

    def test_intrinsics_path_defaults_for_legacy_profiles_and_honors_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            local = json.loads((ROOT / 'config/flex-endo.example.json').read_text())
            path = directory / 'flex-endo.local.json'
            default = local['camera'].pop('intrinsics_path')
            path.write_text(json.dumps(local))
            self.assertEqual(load_flex_endo_settings(directory).camera_intrinsics_path, ROOT / default)
            local['camera']['intrinsics_path'] = 'calibration/other.json'
            path.write_text(json.dumps(local))
            settings = load_flex_endo_settings(directory)
            self.assertEqual(settings.app_defaults()['camera_intrinsics_path'], ROOT / 'calibration/other.json')

    def test_unsupported_profile_device_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Unsupported device profile'):
            load_device_profile('unknown-device')

    def test_scrub_nurse_profile_contains_shared_settings(self):
        profile, _ = load_device_profile('scrub-nurse')

        self.assertEqual(profile['device'], 'scrub-nurse')
        self.assertEqual(profile['mqtt']['broker_port'], 1883)
        self.assertEqual(profile['mqtt']['heartbeat_interval_s'], 30)

    def test_invalid_motor_setting_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_dir = Path(temporary)
            local = json.loads((ROOT / 'config/flex-endo.example.json').read_text())
            local['flex_driver']['water_velocity'] = 0
            (config_dir / 'flex-endo.local.json').write_text(json.dumps(local))

            with self.assertRaisesRegex(ValueError, 'must not be zero'):
                load_flex_endo_settings(config_dir)


if __name__ == '__main__':
    unittest.main()
