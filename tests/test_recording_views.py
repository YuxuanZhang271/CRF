"""Hardware-free checks for the standalone replay page and its archive."""
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from utilities.recording.server import STATIC, RecordingArchive, ViewerHandler
from utilities.runtime.status import Recorder, scrub_readings


class RecordingViews(unittest.TestCase):
    def test_viewer_titles_and_dashboard_theme(self):
        for filename, title in [('live.html', 'GSP - Live'), ('recording.html', 'GSP - Recording')]:
            with self.subTest(filename=filename):
                page = (STATIC / filename).read_text(encoding='utf-8')
                self.assertIn(f'<title>{title}</title>', page)
                self.assertIn('/static/theme.js', page)
                self.assertIn('/static/platform.css', page)
                self.assertIn('id="theme-toggle"', page)
                self.assertNotIn('/static/dashboard.css', page)

    def test_standalone_assets_include_shared_styles_and_fonts(self):
        def get(path):
            handler = SimpleNamespace(path=path, server=SimpleNamespace(archive=None), _send=Mock())
            ViewerHandler.do_GET(handler)
            code, mime, content = handler._send.call_args.args
            self.assertEqual(code, 200, path)
            self.assertTrue(content, path)
            return mime, content

        page = get('/viewer')[1].decode()
        self.assertIn('data-playback="true"', page)
        for path in re.findall(r'(?:src|href)="(/[^"]+)"', page):
            mime, content = get(path)
            if mime.startswith('text/css'):
                for font in re.findall(r'url\("([^"]+)"\)', content.decode()):
                    if font.startswith('data:'):
                        continue
                    self.assertEqual(get('/static/' + font)[0], 'font/woff2')

    def test_legacy_voice_events_share_a_window_boundary(self):
        with tempfile.TemporaryDirectory() as root:
            segment = Path(root) / 'voice' / '00000'
            segment.mkdir(parents=True)
            rows = [
                ('state', {'robot': {}, 'camera': {}}),
                ('llm', {'type': 'transcript', 'text': 'grab forceps'}),
                ('mqtt', {'topic': 'command', 'packet': {'type': 'Command',
                          'body': {'action': 'grasp', 'target': 'forceps'}}}),
            ]
            (segment / 'events.jsonl').write_text(''.join(
                json.dumps({'type': kind, 'data': data, 'elapsed_s': 0}) + '\n'
                for kind, data in rows), encoding='utf-8')
            window = RecordingArchive(root).window('voice', 0, 60)
            self.assertNotIn('scrub_nurse', window['states'][0][1])
            self.assertEqual([event['kind'] for event in window['events']], ['llm', 'mqtt'])
            self.assertIn('grasp · forceps', window['events'][1]['label'])

    def test_remote_snapshot_survives_initial_and_periodic_state_writes(self):
        gateway = Mock()
        gateway.snapshot.return_value = {'connection': 'Online', 'stop': {'state': 'REJECTED'}}
        self.assertEqual(scrub_readings(gateway)['telemetry'], {})
        self.assertIsNone(scrub_readings(None))
        receiver = Mock()
        receiver.snapshot.return_value = {'telemetry': {
            'robot.state': {'stale': True, 'age_s': 2, 'body': {'status': 'OK'},
                            'data': {'source': {'kind': 'simulator'}}},
            'perception.instrument': {'stale': False, 'age_s': 1,
                                      'body': {'counts': {'forceps': 1}, 'objects': [{}]}},
        }}
        source = SimpleNamespace(snapshot=lambda: {
            'robot': {}, 'camera': {}, 'config': {}, 'scrub_nurse': scrub_readings(gateway, receiver)})
        with tempfile.TemporaryDirectory() as root:
            recorder = Recorder(source, root)
            try:
                session = Path(recorder.start()['session']).name
            finally:
                recorder.close()
            archive = RecordingArchive(root)
            # Initial and final snapshots can share one Windows clock tick.
            states = archive.load(session)['states']
            self.assertGreaterEqual(len(states), 2)
            self.assertTrue(archive.window(session, 0, 60)['ended'])
            for _, state in states:
                remote = state['scrub_nurse']
                self.assertEqual(remote['connection'], 'Online')
                self.assertEqual(remote['stop']['state'], 'REJECTED')
                streams = remote['telemetry']
                self.assertTrue(streams['robot.state']['stale'])
                self.assertTrue(streams['robot.state']['simulated'])
                tools = streams['perception.instrument']['body']
                self.assertEqual(tools['counts'], {'forceps': 1})
                self.assertNotIn('objects', tools)
