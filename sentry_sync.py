"""Publish the local camera inventory to Sentry without video or RTSP secrets."""

from __future__ import annotations

import base64
import hashlib
import json
import os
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
            "last_error": state.get("sentry_inventory_last_error"),
        }

    def sync_once(self) -> bool:
        if not self.url or not self.key:
            return False
        store = get_store_by_code(self.store_code, self.database_path)
        if not store:
            return False
        cameras = []
        for source in get_camera_sources(store["id"], self.database_path):
            try:
                channel = int(source["channel"])
            except (ValueError, TypeError):
                continue
            if channel < 1:
                continue
            entry = {
                "id": source["source_id"],
                "name": source["name"],
                "channel": channel,
                "cameraapp_collecting": bool(source["cameraapp_collecting"]),
            }
            if source["thumbnail_jpeg"]:
                entry["thumbnail_base64"] = base64.b64encode(source["thumbnail_jpeg"]).decode("ascii")
            cameras.append(entry)
        body = json.dumps({"cameras": cameras}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        if get_central_sync_state(self.database_path).get("sentry_inventory_digest") == digest:
            return True
        request = Request(self.url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "X-Sentry-Edge-Key": self.key,
        })
        try:
            with urlopen(request, timeout=20) as response:
                if response.status != 200:
                    set_central_sync_state("sentry_inventory_last_error", f"HTTP {response.status}", self.database_path)
                    return False
        except HTTPError as error:
            set_central_sync_state("sentry_inventory_last_error", f"HTTP {error.code}", self.database_path)
            return False
        except (URLError, OSError) as error:
            set_central_sync_state("sentry_inventory_last_error", type(error).__name__, self.database_path)
            return False
        set_central_sync_state("sentry_inventory_digest", digest, self.database_path)
        set_central_sync_state("sentry_inventory_last_sync_at", datetime.now(timezone.utc).isoformat(), self.database_path)
        set_central_sync_state("sentry_inventory_last_error", None, self.database_path)
        return True
