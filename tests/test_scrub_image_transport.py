"""Hardware-free checks for the two independent v1 image sockets."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from utilities.scrub_stream.publisher import Publisher
from utilities.scrub_stream.receiver import Receiver
from utilities.scrub_stream.wire import depth_preview, media, unpack


class ImageTransportTests(unittest.TestCase):
    def setUp(self):
        self.rgb = np.zeros((24, 32, 3), np.uint8)
        self.z = np.arange(12 * 16, dtype=np.uint16).reshape(12, 16)
        self.z[-1, -1] = 65535

    def packet(self, channel, seq, pair, **kw):
        image = self.rgb if channel == 'rgb' else self.z
        return media(channel, image, seq, kw.pop('stamp', pair), pair,
                     kw.pop('camera', 'camera1'), aligned=False, **kw)

    def test_failed_encode_keeps_the_whole_previous_pair(self):
        pub = Publisher()
        pub.images(self.rgb, self.z, 100, 101, aligned=False)
        before = pub.latest.copy()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.assertRaises(ValueError):
                pub.images(self.rgb, self.z.astype('uint8'), 200, 201, aligned=False, executor=pool)
            self.assertEqual(pub.latest, before)
            pub.images(self.rgb, self.z, 300, 301, aligned=False, executor=pool)
        for channel in ('rgb', 'depth'):
            header, _, _ = unpack(channel, pub.latest[channel][1])
            self.assertEqual(header['sequenceId'], 1)
            self.assertEqual(header['pairId'], '300')
        self.assertEqual(pub.latest['rgb'][2], pub.latest['depth'][2])

    def test_delayed_and_missing_frames_never_mix_exposures(self):
        r = Receiver(None, None)
        for channel in ('depth', 'rgb'):
            self.assertTrue(r.receive(channel, self.packet(channel, 0, 100)))
        for i in range(1, 5):
            self.assertTrue(r.receive('rgb', self.packet('rgb', i, 100+i)))
        frames = r.snapshot()['frames']
        self.assertEqual(len(frames), 2)
        self.assertEqual({m['pairId'] for m in frames.values()}, {'100'})
        self.assertTrue(r.receive('depth', self.packet('depth', 3, 103, stamp=113)))
        self.assertEqual({m['pairId'] for m in r.snapshot()['frames'].values()}, {'103'})
        self.assertEqual(r.image('rgb'), r.image('rgb', '103'))
        self.assertEqual(r.image('depth'), r.image('depth', '113'))
        self.assertEqual(r.snapshot()['imageStats']['depth']['gaps'], 2)
        for i in range(5, 14):
            self.assertTrue(r.receive('rgb', self.packet('rgb', i, 100+i)))
        self.assertEqual(list(r.snapshot()['frames']), ['rgb'])
        self.assertIsNone(r.image('rgb', '103'))

    def test_wrong_camera_mode_or_timestamp_is_not_a_match(self):
        for kw in [dict(camera='camera2'), dict(simulated=True), dict(stamp=40_000_101)]:
            with self.subTest(kw=kw):
                r = Receiver(None, None)
                r.receive('rgb', self.packet('rgb', 1, 100))
                r.receive('depth', self.packet('depth', 1, 100, **kw))
                self.assertEqual(len(r.snapshot()['frames']), 1)

    def test_depth_preview_is_lazy_and_recording_keeps_original_png(self):
        recorder = Mock()
        r = Receiver(None, None, recorder)
        packet = self.packet('depth', 1, 123)
        with patch('utilities.scrub_stream.receiver.depth_preview', wraps=depth_preview) as render:
            self.assertTrue(r.receive('depth', packet))
            r.snapshot()
            render.assert_not_called()
            raw = recorder.event.call_args.kwargs['media']
            np.testing.assert_array_equal(cv2.imdecode(np.frombuffer(raw, np.uint8), -1), self.z)
            self.assertEqual(r.image('depth'), r.image('depth', '123'))
            render.assert_called_once()

    def test_invalid_truncated_duplicate_and_wraparound(self):
        r = Receiver(None, None)
        packet = self.packet('depth', 2**32-1, 10)
        self.assertFalse(r.receive('depth', packet[:len(packet)//2]))
        self.assertFalse(r.receive('depth', packet[:-1]))
        bad_crc = bytearray(packet)
        bad_crc[-13] ^= 1
        self.assertFalse(r.receive('depth', bytes(bad_crc)))
        self.assertTrue(r.receive('depth', packet))
        self.assertFalse(r.receive('depth', packet))
        self.assertTrue(r.receive('depth', self.packet('depth', 0, 11)))
        self.assertFalse(r.receive('depth', packet))
        self.assertEqual(r.snapshot()['imageStats']['depth'], dict(received=2, gaps=0, rejected=5))

    def test_slow_socket_skips_backlog_and_resumes_at_latest_pair(self):
        pub = Publisher()
        sent = Queue()
        pong = Event()
        ws = SimpleNamespace(request=SimpleNamespace(path='/stream/rgb'), close_code=None,
                             send=sent.put, ping=lambda: pong)
        worker = Thread(target=pub.send, args=(ws,), daemon=True)
        worker.start()
        try:
            for i in range(2):
                pub.images(self.rgb, self.z, i, i, aligned=False)
                self.assertEqual(unpack('rgb', sent.get(timeout=2))[0]['sequenceId'], i)
            for i in range(2, 20):
                pub.images(self.rgb, self.z, i, i, aligned=False)
            with self.assertRaises(Empty):
                sent.get(timeout=.15)
            pong.set()
            self.assertEqual(unpack('rgb', sent.get(timeout=2))[0]['sequenceId'], 19)
        finally:
            pub.done.set()
            pong.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
