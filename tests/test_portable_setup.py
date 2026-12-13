"""Hardware-free checks for moving a checkout without rewriting configuration."""

import json
import importlib
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import types
import unittest


ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / 'src/llm/streamingcommand_sdk/src'
sys.path.insert(0, str(SDK))

from streamingcommand.config import StreamingConfig


class PortableProjectPaths(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.checkout = Path(self.temporary.name) / 'moved checkout'
        unrelated = Path(self.temporary.name) / 'other working directory'
        unrelated.mkdir()
        previous = Path.cwd()
        os.chdir(unrelated)
        self.addCleanup(os.chdir, previous)

    def copy_config(self, relative):
        destination = self.checkout / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, destination)
        return destination

    def test_application_cache_follows_settings_in_a_moved_checkout(self):
        path = self.copy_config(Path('src/llm/settings.json'))
        stored = json.loads(path.read_text(encoding='utf-8'))
        self.assertFalse(Path(stored['cache_dir']).is_absolute())
        config = StreamingConfig.load(path)
        self.assertEqual(Path(config.cache_dir).resolve(), self.checkout / 'models/llm')

    def test_local_preset_uses_the_prepared_snapshots_in_a_moved_checkout(self):
        relative = Path('src/llm/streamingcommand_sdk/src/streamingcommand/assets/presets/local-latest.json')
        path = self.copy_config(relative)
        stored = json.loads(path.read_text(encoding='utf-8'))
        config = StreamingConfig.load(path)
        manifest = json.loads((SDK / 'streamingcommand/assets/models.json').read_text(encoding='utf-8'))
        cache = self.checkout / 'models/llm'
        self.assertEqual(Path(config.cache_dir).resolve(), cache)
        for name, entry in config.models.items():
            with self.subTest(model=name):
                self.assertFalse(Path(stored['models'][name]['path']).is_absolute())
                spec = manifest[name]
                expected = (cache / 'hub' / ('models--' + spec['repo_id'].replace('/', '--'))
                            / 'snapshots' / spec['revision'] / spec.get('prefix', ''))
                self.assertEqual(Path(entry['path']).resolve(), expected)

    def test_vision_defaults_follow_a_moved_checkout(self):
        for filename in ('yolo.py', 'catalog.py', 'stage_tips.json'):
            self.copy_config(Path('src/scope') / filename)
        package_name = '_crf_relocated_scope'
        package = types.ModuleType(package_name)
        package.__path__ = [str(self.checkout / 'src/scope')]
        sys.modules[package_name] = package
        self.addCleanup(sys.modules.pop, package_name, None)
        for name in ('yolo', 'catalog'):
            self.addCleanup(sys.modules.pop, package_name + '.' + name, None)
        yolo = importlib.import_module(package_name + '.yolo')
        catalog = importlib.import_module(package_name + '.catalog')
        models = self.checkout / 'models/scope'
        self.assertEqual(yolo.MODEL_PATH, models / 'yolov8n.pt')
        self.assertEqual(catalog.SURGICAL_MODEL_PATH, models / 'gastro28_yolo26m_seg.pt')
        self.assertEqual(catalog.TEMPORAL_MODEL_PATH, models / 'YOLO26m_CausalMSTCN_fold0.pt')
        self.assertEqual(catalog.TIPS_PATH, self.checkout / 'src/scope/stage_tips.json')

    def test_preparation_and_recordings_follow_a_moved_checkout(self):
        prepare = runpy.run_path(str(self.copy_config(Path('src/utilities/tools/prepare_models.py'))))
        status = runpy.run_path(str(self.copy_config(Path('src/utilities/runtime/status.py'))))
        self.assertEqual(prepare['LLM_CACHE'], self.checkout / 'models/llm')
        self.assertEqual(prepare['SCOPE_MODELS'], self.checkout / 'models/scope')
        self.assertEqual(Path(prepare['_sdk_environment']()['HF_HUB_CACHE']),
                         self.checkout / 'models/llm/hub')
        self.assertEqual(status['RECORDINGS_DIR'], self.checkout / 'recordings')


if __name__ == '__main__':
    unittest.main()
