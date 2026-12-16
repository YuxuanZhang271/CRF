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
    def test_three_feeds_share_playback_outside_the_inspector(self):
        page = (STATIC / 'recording.html').read_text(encoding='utf-8')
        main, inspector = page.split('<aside ')
        self.assertEqual(re.findall(r'<img [^>]*id="([^"]+)"', main), ['frame', 'replay-rgb', 'replay-depth'])
        self.assertLess(main.index('id="replay-depth"'), main.index('id="sessions"'))
        self.assertLess(main.index('id="replay-depth"'), main.index('id="seek"'))
        self.assertEqual(re.findall(r'<button aria-controls="([^"]+)"', inspector),
                         ['statistics', 'console', 'motion'])
        self.assertEqual(re.findall(r'<canvas id="([^"]+)"', inspector), ['joints', 'flex', 'scrub-joints'])
        self.assertNotIn('id="network-panel"', page)

    def test_arm_motion_uses_measured_positions_from_one_transport(self):
        with tempfile.TemporaryDirectory() as root:
            segment = Path(root) / 'demo' / '00000'
            segment.mkdir(parents=True)
            file = segment / 'events.jsonl'

            def packet(kind, t, angle, status='OK'):
                body = dict(status=status, positionRad=[angle] * 6, reference={'positionRad': [99] * 6})
                return json.dumps(dict(type=kind, elapsed_s=t,
                                       data=dict(data={'stream': 'robot.state'}, body=body))) + '\n'

            file.write_text(packet('mqtt_data', 1, 1.2), encoding='utf-8')
            archive = RecordingArchive(root)
            self.assertEqual(archive.window('demo', 0, 10)['scrub_arm'], [(1, [1.2] * 6)])
            with file.open('a', encoding='utf-8') as stream:
                stream.write(packet('scrub_data', 2, 1.5))
                stream.write(packet('scrub_data', 3, 2.5, 'STALE'))
            self.assertEqual(archive.window('demo', 0, 10)['scrub_arm'], [(2, [1.5] * 6), (3, None)])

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
            legacy = RecordingArchive(root).streams('voice')
            self.assertEqual(legacy['streams'], {})
            self.assertEqual(legacy['events'], [window['events'][1]])

    def test_stream_offsets_losses_and_cursor_across_segments(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'demo'
            def write(segment, rows):
                folder = path / segment
                folder.mkdir(parents=True)
                with (folder / 'events.jsonl').open('wb') as file:
                    for t, kind, data in rows:
                        row = dict(elapsed_s=t, type=kind, data=data)
                        file.write(json.dumps(row, ensure_ascii=False).encode() + b'\r\n')

            def sample(seq):
                return dict(sequenceId=seq, data=dict(stream='perception.hand'))

            cached = {'camera.calibration': {'age_s': 3.5}}
            write('00000', [
                (0, 'session_start', dict(snapshot=dict(scrub_nurse=dict(cached_at_start=cached)))),
                (1, 'console', dict(message='已受理')),
                (2, 'mqtt_data', sample(1)), (2, 'scrub_data', sample(9)),
                (3, 'mqtt', dict(event='first_reply', request_id='a', ms=31)),
                (4, 'transport_gap', dict(transport='WebSocket', stream='camera.rgb', missing=3)),
                (4, 'transport_gap', dict(transport='WebSocket', stream='camera.depth', missing=1)),
                (5, 'transport_rejected', dict(transport='MQTT', channel='perception')),
                (6, 'scrub_disconnect', dict(channel='perception')),
            ])
            write('00001', [(300, 'mqtt_data', sample(2)), (300, 'mqtt_data', sample(3)),
                            (301, 'session_stop', dict(dropped={'mqtt_data': 2}))])
            archive = RecordingArchive(root)
            key = 'MQTT/perception.hand'
            self.assertIsNone(archive.streams('demo')['streams'][key]['dropped'])
            (path / 'manifest.json').write_text(json.dumps({'stream_drops': {key: 2}}))
            info = archive.streams('demo')
            self.assertEqual(archive.streams('demo', summary_only=True),
                             {'streams': info['streams'], 'latency': [(3, 31)]})
            self.assertEqual(info['cached_at_start'], cached)
            self.assertEqual(info['streams'][key], dict(count=3, first_s=2, last_s=300, missing=0, dropped=2))
            self.assertEqual(info['streams']['WebSocket/camera.rgb']['missing'], 3)
            self.assertEqual(info['rejected'], {'MQTT/perception': 1})
            self.assertEqual(info['dropped'], {'mqtt_data': 2})
            self.assertIn('31 ms', info['events'][0]['label'])
            self.assertEqual([e['time'] for e in info['events']], [3, 4, 4, 5, 6])
            self.assertIn('Disconnected', info['events'][-1]['label'])
            self.assertIsNone(archive.sample('demo', key, 1)['sample'])
            self.assertEqual(archive.sample('demo', key, 299.9)['sample'], sample(1))
            self.assertEqual(archive.sample('demo', key, 300)['sample'], sample(3))
            hand = archive.sample('demo', 'WebSocket/perception.hand', 300)
            self.assertEqual(hand['sample'], sample(9))
            self.assertEqual(hand['stale_after'], 1)
            for stream, cursor in ((key, -1), (key, float('nan')), ('../secret', 2)):
                with self.assertRaises(ValueError):
                    archive.sample('demo', stream, cursor)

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
