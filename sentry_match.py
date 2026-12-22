"""Conservative face comparison for the opt-in Sentry pilot."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np


MAX_COSINE_DISTANCE = 0.30
CONFIRMATION_WINDOW = timedelta(seconds=45)
ALERT_COOLDOWN = timedelta(minutes=10)


def compare_faces(reference_jpeg: bytes, frame: np.ndarray) -> float | None:
    """Return the closest cosine distance; None means no comparable face."""
    from deepface import DeepFace

    reference = cv2.imdecode(np.frombuffer(reference_jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if reference is None or frame is None:
        return None
    try:
        result = DeepFace.verify(reference, frame, model_name='Facenet512',
                                 detector_backend='retinaface', distance_metric='cosine',
                                 enforce_detection=True, align=True)
    except ValueError:
        return None
    return float(result['distance'])


@dataclass
class Confirmation:
    first_match_at: datetime | None = None
    last_alert_at: datetime | None = None

    def observe(self, distance: float | None, at: datetime | None = None) -> bool:
        """Require two close matches within 45 seconds and rate-limit alerts."""
        at = at or datetime.now(timezone.utc)
        if distance is None or distance > MAX_COSINE_DISTANCE:
            self.first_match_at = None
            return False
        if self.last_alert_at and at - self.last_alert_at < ALERT_COOLDOWN:
            return False
        if self.first_match_at and at - self.first_match_at <= CONFIRMATION_WINDOW:
            self.first_match_at = None
            self.last_alert_at = at
            return True
        self.first_match_at = at
        return False
