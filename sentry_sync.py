"""Publish the local camera inventory to Sentry without video or RTSP secrets."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
from pathlib import Path
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from database import get_camera_sources, get_central_sync_state, get_store_by_code, set_central_sync_state


class SentryInventorySync:
    def __init__(self, database_path: Path | None = None) -> None:
        self.database_path = database_path
        self.url = os.getenv("SENTRY_INVENTORY_URL", "").strip()
        self.key = os.getenv("SENTRY_EDGE_SYNC_KEY", "").strip()
        self.store_code = os.getenv("CAMERA_APP_LOCAL_STORE_CODE", "local").strip().lower()

    def status(self) -> dict:
        state = get_central_sync_state(self.database_path)
        return {
            "configured": bool(self.url and self.key),
            "last_sync_at": state.get("sentry_inventory_last_sync_at"),
            "last_heartbeat_at": state.get("sentry_inventory_last_heartbeat_at"),
            "last_error": state.get("sentry_inventory_last_error"),
        }

    def sync_once(self) -> bool:
        if not self.url or not self.key:
            return False
        store = get_store_by_code(self.store_code, self.database_path)
        if not store:
            return False
        state = get_central_sync_state(self.database_path)
        cameras = []
        sent_thumbnails = []
        for source in get_camera_sources(store["id"], self.database_path):
            try:
                channel = int(source["channel"])
            except (ValueError, TypeError, OverflowError):
                continue
            if channel < 1:
                continue
            entry = {
                "id": source["source_id"],
                "name": source["name"],
                "channel": channel,
                "cameraapp_collecting": bool(source["cameraapp_collecting"]),
            }
            if source["reachable"] is not None:
                entry["reachable"] = bool(source["reachable"])
                entry["checked_at"] = source["checked_at"]
            thumbnail_key = f'sentry_thumbnail_sent_{source["source_id"]}'
            thumbnail_version = source["thumbnail_updated_at"] or 'initial'
            if source["thumbnail_jpeg"] and state.get(thumbnail_key) != thumbnail_version:
                entry["thumbnail_base64"] = base64.b64encode(source["thumbnail_jpeg"]).decode("ascii")
                sent_thumbnails.append((thumbnail_key, thumbnail_version))
            cameras.append(entry)
        body = json.dumps({"cameras": cameras}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        unchanged = state.get("sentry_inventory_digest") == digest
        if unchanged:
            last_heartbeat = state.get("sentry_inventory_last_heartbeat_at")
            try:
                recent = (datetime.now(timezone.utc) - datetime.fromisoformat(last_heartbeat)).total_seconds() < 60
            except (ValueError, TypeError):
                recent = False
            if recent:
                return True
            body = b'{"cameras":[]}'
        request = Request(self.url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "X-Sentry-Edge-Key": self.key,
        })
        try:
            with urlopen(request, timeout=20) as response:
                if response.status != 200:
                    set_central_sync_state("sentry_inventory_last_error", f"HTTP {response.status}", self.database_path)
                    return False
                reply = json.load(response)
                enabled = reply.get('analysis_enabled', [])
                if not isinstance(enabled, list) or any(not isinstance(value, str) for value in enabled):
                    raise ValueError('invalid_analysis_config')
                local_ids = {camera['id'] for camera in cameras} if not unchanged else {
                    source['source_id'] for source in get_camera_sources(store['id'], self.database_path)
                }
                set_central_sync_state('sentry_analysis_enabled',
                                       json.dumps(sorted(set(enabled) & local_ids)), self.database_path)
        except HTTPError as error:
            set_central_sync_state("sentry_inventory_last_error", f"HTTP {error.code}", self.database_path)
            return False
        except (URLError, OSError, ValueError) as error:
            set_central_sync_state("sentry_inventory_last_error", type(error).__name__, self.database_path)
            return False
        now = datetime.now(timezone.utc).isoformat()
        if not unchanged:
            set_central_sync_state("sentry_inventory_digest", digest, self.database_path)
            set_central_sync_state("sentry_inventory_last_sync_at", now, self.database_path)
        set_central_sync_state("sentry_inventory_last_heartbeat_at", now, self.database_path)
        set_central_sync_state("sentry_inventory_last_error", None, self.database_path)
        for key, version in sent_thumbnails:
            set_central_sync_state(key, version, self.database_path)
        return True


def run_sentry_inventory_monitor(stop_event: threading.Event,
                                 service: SentryInventorySync | None = None) -> None:
    """Send only outbound inventory updates, independently of CameraApp Central."""
    service = service or SentryInventorySync()
    try:
        interval = max(10, float(os.getenv("SENTRY_SYNC_INTERVAL_SECONDS", "30")))
    except ValueError:
        interval = 30
    while not stop_event.is_set():
        service.sync_once()
        stop_event.wait(interval)
