"""Capture enabled Sentry cameras locally; keep frames on this machine."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from database import get_central_sync_state, set_central_sync_state
from sentry_local_camera import capture_saved_camera


def enabled_cameras(database_path: Path) -> list[str]:
    state = get_central_sync_state(database_path)
    last_sync = state.get('sentry_inventory_last_heartbeat_at')
    try:
        if (datetime.now(timezone.utc) - datetime.fromisoformat(last_sync)).total_seconds() > 90:
            return []
        ids = json.loads(state.get('sentry_analysis_enabled') or '[]')
        return ids if isinstance(ids, list) else []
    except (TypeError, ValueError):
        return []


def inspect_camera(database_path: Path, store_code: str, source_id: str,
                   capture_frame: Callable[[str], np.ndarray] | None = None,
                   on_face: Callable[[str, np.ndarray], None] | None = None) -> int:
    if capture_frame:
        frame = capture_frame(source_id)
    else:
        image = capture_saved_camera(database_path, store_code, source_id)
        frame = cv2.imdecode(np.frombuffer(image, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError('invalid_frame')
    detector = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
    faces = detector.detectMultiScale(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY),
                                      scaleFactor=1.1, minNeighbors=5, minSize=(40, 40))
    if len(faces) and on_face:
        on_face(source_id, frame)
    return len(faces)


def run_detection_monitor(stop_event: threading.Event, database_path: Path,
                          store_code: str, interval: float = 5,
                          capture_frame: Callable[[str], np.ndarray] | None = None,
                          alert_client=None) -> None:
    while not stop_event.is_set():
        for source_id in enabled_cameras(database_path):
            if stop_event.is_set() or source_id not in enabled_cameras(database_path):
                break
            try:
                if alert_client:
                    count = inspect_camera(database_path, store_code, source_id,
                                           capture_frame, alert_client.process_frame)
                else:
                    count = inspect_camera(database_path, store_code, source_id, capture_frame)
                result = {'at': datetime.now(timezone.utc).isoformat(), 'faces': count}
            except Exception as error:
                result = {'at': datetime.now(timezone.utc).isoformat(),
                          'error': type(error).__name__}
            set_central_sync_state(f'sentry_detection_{source_id}',
                                   json.dumps(result), database_path)
        stop_event.wait(interval)
