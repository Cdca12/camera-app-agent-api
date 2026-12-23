"""One persistent reader per physical camera, with independent consumers."""

from __future__ import annotations

import threading
import logging
from dataclasses import dataclass
from typing import Callable

from sentry_stream import capture_stream

logger = logging.getLogger('camera-app-api')


@dataclass(frozen=True)
class SharedSource:
    source_id: str
    uri: str


def run_shared_capture(stop: threading.Event,
                       sources: Callable[[], list[SharedSource]],
                       deliver: Callable[[str, bytes], None],
                       interval: float = 2) -> None:
    """Refresh desired sources; each worker owns exactly one stream."""
    workers: dict[str, tuple[str, threading.Event, threading.Thread]] = {}

    def start(source: SharedSource):
        worker_stop = threading.Event()
        def read() -> None:
            try:
                capture_stream(source.uri, worker_stop,
                               lambda jpeg: deliver(source.source_id, jpeg), fps=1)
            except Exception as error:
                logger.warning('Lector compartido de cámara %s detenido: %s',
                               source.source_id, type(error).__name__)
        thread = threading.Thread(
            target=read,
            name=f'shared-camera-{source.source_id[:8]}', daemon=True)
        thread.start()
        return source.uri, worker_stop, thread

    try:
        while not stop.is_set():
            try:
                desired = {source.source_id: source for source in sources()}
                for source_id, (uri, worker_stop, thread) in list(workers.items()):
                    if source_id not in desired or desired[source_id].uri != uri or not thread.is_alive():
                        worker_stop.set()
                        thread.join(timeout=3)
                        workers.pop(source_id)
                for source_id, source in desired.items():
                    if source_id not in workers:
                        workers[source_id] = start(source)
            except Exception as error:
                # A transient inventory failure must not stop existing readers.
                logger.warning('No se pudo actualizar el catálogo de captura: %s',
                               type(error).__name__)
            stop.wait(interval)
    finally:
        for _, worker_stop, _ in workers.values():
            worker_stop.set()
