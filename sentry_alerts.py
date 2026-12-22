"""Outbound-only reference retrieval and alert delivery for Sentry Test."""

from __future__ import annotations

import base64
import json
import os
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

import cv2
import numpy as np

from sentry_match import Confirmation, compare_faces


class SentryAlertClient:
    def __init__(self) -> None:
        self.url = os.environ['SENTRY_INVENTORY_URL'].replace('/edge-sync', '/edge-alert')
        self.key = os.environ['SENTRY_EDGE_SYNC_KEY']
        self.references: list[tuple[str, bytes]] = []
        self.last_refresh: datetime | None = None
        self.confirmations: dict[tuple[str, str], Confirmation] = {}

    def refresh(self) -> None:
        now = datetime.now(timezone.utc)
        if self.last_refresh and now - self.last_refresh < timedelta(minutes=5):
            return
        request = Request(self.url, headers={'X-Sentry-Edge-Key': self.key})
        with urlopen(request, timeout=20) as response:
            result = json.load(response)
        self.references = [(item['id'], base64.b64decode(item['image']))
                           for item in result['references']]
        self.last_refresh = now

    def process_frame(self, source_id: str, frame: np.ndarray) -> None:
        self.refresh()
        for reference_id, photo in self.references:
            state = self.confirmations.setdefault((source_id, reference_id), Confirmation())
            distance = compare_faces(photo, frame)
            if not state.observe(distance):
                continue
            success, image = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
            if not success:
                state.last_alert_at = None
                continue
            body = json.dumps({'source': source_id, 'reference': reference_id,
                               'capture': base64.b64encode(image.tobytes()).decode()}).encode()
            request = Request(self.url, data=body, method='POST', headers={
                'Content-Type': 'application/json', 'X-Sentry-Edge-Key': self.key})
            try:
                with urlopen(request, timeout=30) as response:
                    if response.status != 201:
                        raise ValueError('alert_rejected')
            except Exception:
                state.last_alert_at = None
                raise
