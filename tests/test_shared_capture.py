from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

import main
from shared_capture import SharedSource, run_shared_capture


class SharedCaptureTests(unittest.TestCase):
    def test_cameraapp_and_sentry_on_same_channel_need_one_source(self):
        with patch('main.get_store_by_code', return_value={'id': 1}), \
             patch('main.list_collection_enabled_cameras', return_value=[
                 {'id': 7, 'store_id': 1, 'channel': '101', 'name': 'Entrada'}]), \
             patch('main.get_camera_sources', return_value=[
                 {'source_id': 'sentry-1', 'channel': '101'}]), \
             patch('main.enabled_cameras', return_value=['sentry-1']), \
             patch('main.get_or_restore_store_runtime_config', return_value={}), \
             patch('main.get_camera_source', return_value='rtsp://camera'):
            sources = main.shared_camera_sources()
        self.assertEqual(sources, [SharedSource('101', 'rtsp://camera')])

    def test_one_reader_delivers_to_both_consumers(self):
        stop = threading.Event()
        collected = []
        compared = []
        readers = []

        def fake_stream(uri, worker_stop, deliver, fps):
            readers.append(uri)
            deliver(b'frame')
            worker_stop.wait(.1)

        def fanout(channel, frame):
            collected.append((channel, frame))
            compared.append((channel, frame))
            stop.set()

        with patch('shared_capture.capture_stream', side_effect=fake_stream):
            run_shared_capture(stop, lambda: [SharedSource('101', 'rtsp://camera')],
                               fanout, interval=.01)

        self.assertEqual(readers, ['rtsp://camera'])
        self.assertEqual(collected, [('101', b'frame')])
        self.assertEqual(compared, collected)


if __name__ == '__main__':
    unittest.main()
