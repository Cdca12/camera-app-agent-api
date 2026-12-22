from __future__ import annotations

import tempfile
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from configuration import create_camera, delete_camera
from database import database_connection, get_camera_sources, get_central_sync_state, initialize_database, set_central_sync_state
from sentry_sync import SentryInventorySync


class SentryInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "agent.db"
        initialize_database(self.path)
        with database_connection(self.path) as connection:
            self.store_id = connection.execute(
                "INSERT INTO stores(name,code) VALUES('Corporativo','maja-corpo')"
            ).lastrowid
            connection.commit()

    def tearDown(self):
        self.temp.cleanup()

    def test_source_survives_cameraapp_removal(self):
        camera = create_camera(self.store_id, "Entrada", "302", database_path=self.path)
        source = get_camera_sources(self.store_id, self.path)[0]
        delete_camera(self.store_id, camera["id"], self.path)
        retained = get_camera_sources(self.store_id, self.path)
        self.assertEqual(len(retained), 1)
        self.assertEqual(retained[0]["source_id"], source["source_id"])
        self.assertEqual(retained[0]["cameraapp_collecting"], 0)

    def test_unchanged_inventory_sends_small_control_poll(self):
        create_camera(self.store_id, "Entrada", "302", database_path=self.path)
        sent = []

        class Response(io.BytesIO):
            status = 200
            def __init__(self): super().__init__(b'{"analysis_enabled":[]}')
            def __enter__(self): return self
            def __exit__(self, *args): return False

        def capture(request, timeout):
            sent.append(request.data)
            return Response()

        with patch.dict("os.environ", {
            "SENTRY_INVENTORY_URL": "https://example.test/api/cameras/edge-sync",
            "SENTRY_EDGE_SYNC_KEY": "test-key",
            "CAMERA_APP_LOCAL_STORE_CODE": "maja-corpo",
        }), patch("sentry_sync.urlopen", side_effect=capture):
            sync = SentryInventorySync(self.path)
            self.assertTrue(sync.sync_once())
            self.assertTrue(sync.sync_once())
        self.assertEqual(len(sent), 2)
        self.assertIn(b'"channel":302', sent[0])
        self.assertEqual(sent[1], b'{"cameras":[]}')
        self.assertNotIn(b"rtsp", sent[0])

    def test_unchanged_inventory_sends_small_heartbeat_after_a_minute(self):
        sent = []

        class Response(io.BytesIO):
            status = 200
            def __init__(self): super().__init__(b'{"analysis_enabled":[]}')
            def __enter__(self): return self
            def __exit__(self, *args): return False

        def capture(request, timeout):
            sent.append(request.data)
            return Response()

        with patch.dict("os.environ", {
            "SENTRY_INVENTORY_URL": "https://example.test/api/cameras/edge-sync",
            "SENTRY_EDGE_SYNC_KEY": "test-key",
            "CAMERA_APP_LOCAL_STORE_CODE": "maja-corpo",
        }), patch("sentry_sync.urlopen", side_effect=capture):
            sync = SentryInventorySync(self.path)
            self.assertTrue(sync.sync_once())
            set_central_sync_state("sentry_inventory_last_heartbeat_at", "2020-01-01T00:00:00+00:00", self.path)
            self.assertTrue(sync.sync_once())
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[1], b'{"cameras":[]}')

    def test_thumbnail_is_not_uploaded_on_each_signal_check(self):
        create_camera(self.store_id, "Entrada", "302", database_path=self.path)
        with database_connection(self.path) as connection:
            connection.execute("UPDATE camera_sources SET thumbnail_jpeg=?,thumbnail_updated_at=?,reachable=1,checked_at=?",
                               (b'\xff\xd8\xfftest', '2026-12-22T00:00:00+00:00', '2026-12-22T00:00:00+00:00'))
            connection.commit()
        sent = []

        class Response(io.BytesIO):
            status = 200
            def __init__(self): super().__init__(b'{"analysis_enabled":[]}')
            def __enter__(self): return self
            def __exit__(self, *args): return False

        def capture(request, timeout):
            sent.append(request.data)
            return Response()

        with patch.dict("os.environ", {
            "SENTRY_INVENTORY_URL": "https://example.test/api/cameras/edge-sync",
            "SENTRY_EDGE_SYNC_KEY": "test-key",
            "CAMERA_APP_LOCAL_STORE_CODE": "maja-corpo",
        }), patch("sentry_sync.urlopen", side_effect=capture):
            sync = SentryInventorySync(self.path)
            self.assertTrue(sync.sync_once())
            with database_connection(self.path) as connection:
                connection.execute("UPDATE camera_sources SET checked_at=?", ('2026-12-22T00:01:00+00:00',))
                connection.commit()
            self.assertTrue(sync.sync_once())
        self.assertEqual(len(sent), 2)
        self.assertIn(b'thumbnail_base64', sent[0])
        self.assertNotIn(b'thumbnail_base64', sent[1])
        self.assertIn(b'checked_at', sent[1])

    def test_server_controls_only_local_cameras(self):
        create_camera(self.store_id, 'Entrada', '302', database_path=self.path)
        source_id = get_camera_sources(self.store_id, self.path)[0]['source_id']

        class Response(io.BytesIO):
            status = 200
            def __init__(self):
                super().__init__(json.dumps({'analysis_enabled': [source_id,
                    '00000000-0000-0000-0000-000000000000']}).encode())

        with patch.dict('os.environ', {
            'SENTRY_INVENTORY_URL': 'https://example.test/api/cameras/edge-sync',
            'SENTRY_EDGE_SYNC_KEY': 'test-key',
            'CAMERA_APP_LOCAL_STORE_CODE': 'maja-corpo',
        }), patch('sentry_sync.urlopen', return_value=Response()):
            self.assertTrue(SentryInventorySync(self.path).sync_once())
        self.assertEqual(json.loads(get_central_sync_state(self.path)['sentry_analysis_enabled']), [source_id])


if __name__ == "__main__":
    unittest.main()
