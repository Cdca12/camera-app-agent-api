"""Independent capture and comparison workers for the Sentry Mac pilot."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import Empty, Full, Queue

import cv2
import numpy as np

from database import set_central_sync_state
from sentry_detection import enabled_cameras
from sentry_local_camera import saved_camera_uri
from sentry_stream import capture_stream


@dataclass(frozen=True)
class FaceCandidate:
    source_id: str
    captured_at: datetime
    jpeg: bytes


class FaceCandidateBuffer:
    def __init__(self, capacity: int = 120) -> None:
        self.queue: Queue[FaceCandidate] = Queue(maxsize=capacity)
        self.lock = threading.Lock()
        self.accepted = 0
        self.overflow = 0
        self.processed = 0
        self.expired = 0

    def put(self, candidate: FaceCandidate) -> None:
        try:
            self.queue.put_nowait(candidate)
            with self.lock:
                self.accepted += 1
        except Full:
            with self.lock:
                self.overflow += 1

    def status(self) -> dict[str, int]:
        with self.lock:
            return {'queued': self.queue.qsize(), 'accepted': self.accepted,
                    'processed': self.processed, 'overflow': self.overflow,
                    'expired': self.expired}


class FaceEventSelector:
    """Send two samples of each visible face; skip repeated stationary images."""

    def __init__(self) -> None:
        self.tracks: dict[int, tuple[datetime, datetime, int]] = {}

    @staticmethod
    def fingerprint(face: np.ndarray) -> int:
        sample = cv2.resize(cv2.cvtColor(face, cv2.COLOR_BGR2GRAY), (8, 8))
        return sum(1 << index for index, value in enumerate(sample.flat)
                   if value >= sample.mean())

    def select(self, frame: np.ndarray, boxes, at: datetime) -> bool:
        self.tracks = {key: value for key, value in self.tracks.items()
                       if at-value[0] < timedelta(seconds=30)}
        selected = False
        for x, y, width, height in boxes:
            key = self.fingerprint(frame[y:y+height, x:x+width])
            match = next((old for old in self.tracks if (old ^ key).bit_count() <= 12), None)
            if match is None:
                self.tracks[key] = (at, at, 1)
                selected = True
            else:
                seen_at, sent_at, count = self.tracks.pop(match)
                if count < 2 and at-sent_at >= timedelta(seconds=1):
                    self.tracks[key] = (at, at, count+1)
                    selected = True
                else:
                    self.tracks[key] = (at, sent_at, count)
        return selected


def run_sentry_capture(stop: threading.Event, database_path: Path, store_code: str,
                       buffer: FaceCandidateBuffer, interval: float = 2) -> None:
    workers: dict[str, tuple[threading.Event, threading.Thread]] = {}

    def start(source_id: str) -> tuple[threading.Event, threading.Thread]:
        worker_stop = threading.Event()
        selector = FaceEventSelector()

        def run() -> None:
            try:
                uri = saved_camera_uri(database_path, store_code, source_id)
                detector = cv2.CascadeClassifier(
                    cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')

                def on_frame(jpeg: bytes) -> None:
                    at = datetime.now(timezone.utc)
                    frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        return
                    faces = detector.detectMultiScale(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY),
                        scaleFactor=1.1, minNeighbors=3, minSize=(30, 30))
                    if len(faces) and selector.select(frame, faces, at):
                        buffer.put(FaceCandidate(source_id, at, jpeg))
                    set_central_sync_state(f'sentry_detection_{source_id}',
                        json.dumps({'at': at.isoformat(), 'faces': len(faces),
                                    'queue': buffer.status()}), database_path)

                capture_stream(uri, worker_stop, on_frame, fps=1)
            except Exception as error:
                set_central_sync_state(f'sentry_detection_{source_id}',
                    json.dumps({'at': datetime.now(timezone.utc).isoformat(),
                                'error': type(error).__name__}), database_path)

        thread = threading.Thread(target=run, name=f'sentry-capture-{source_id[:8]}', daemon=True)
        thread.start()
        return worker_stop, thread

    try:
        while not stop.is_set():
            enabled = set(enabled_cameras(database_path))
            for source_id, (_, thread) in list(workers.items()):
                if not thread.is_alive():
                    workers.pop(source_id)
            for source_id in set(workers)-enabled:
                worker_stop, thread = workers.pop(source_id)
                worker_stop.set()
                thread.join(timeout=3)
            for source_id in enabled-set(workers):
                workers[source_id] = start(source_id)
            stop.wait(interval)
    finally:
        for worker_stop, _ in workers.values():
            worker_stop.set()


def run_sentry_matcher(stop: threading.Event, database_path: Path,
                       buffer: FaceCandidateBuffer, alert_client) -> None:
    while not stop.is_set():
        try:
            candidate = buffer.queue.get(timeout=.5)
        except Empty:
            continue
        try:
            if candidate.source_id not in enabled_cameras(database_path):
                continue
            if datetime.now(timezone.utc) - candidate.captured_at > timedelta(seconds=15):
                with buffer.lock:
                    buffer.expired += 1
                continue
            frame = cv2.imdecode(np.frombuffer(candidate.jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is not None:
                alert_client.process_frame(candidate.source_id, frame)
        except Exception as error:
            set_central_sync_state(f'sentry_match_{candidate.source_id}',
                json.dumps({'at': datetime.now(timezone.utc).isoformat(),
                            'error': type(error).__name__}), database_path)
        finally:
            buffer.queue.task_done()
            with buffer.lock:
                buffer.processed += 1
