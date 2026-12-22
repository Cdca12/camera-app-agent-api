from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from database import get_central_sync_state, initialize_database, set_central_sync_state
from sentry_detection import enabled_cameras, run_detection_monitor


class DetectionControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'agent.db'
        initialize_database(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_stale_configuration_disables_capture(self):
        set_central_sync_state('sentry_analysis_enabled', json.dumps(['camera-1']), self.path)
        set_central_sync_state('sentry_inventory_last_heartbeat_at',
                               (datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat(), self.path)
        self.assertEqual(enabled_cameras(self.path), [])

    def test_enabled_camera_is_inspected_without_saving_image(self):
        set_central_sync_state('sentry_analysis_enabled', json.dumps(['camera-1']), self.path)
        set_central_sync_state('sentry_inventory_last_heartbeat_at',
                               datetime.now(timezone.utc).isoformat(), self.path)

        class StopAfterOne:
            def is_set(self): return False
            def wait(self, interval): pass

        with patch('sentry_detection.inspect_camera', return_value=0) as inspect, \
             patch('sentry_detection.enabled_cameras', side_effect=[['camera-1'], ['camera-1']]):
            # The loop is stopped immediately after its first wait.
            event = StopAfterOne()
            event.wait = lambda interval: setattr(event, 'is_set', lambda: True)
            run_detection_monitor(event, self.path, 'depa', interval=0)
        inspect.assert_called_once_with(self.path, 'depa', 'camera-1', None)
        result = json.loads(get_central_sync_state(self.path)['sentry_detection_camera-1'])
        self.assertEqual(result['faces'], 0)


if __name__ == '__main__':
    unittest.main()
