"""Read one persistent RTSP connection and emit JPEG samples without reopening it."""

from __future__ import annotations

import os
from pathlib import Path
import select
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator


MAX_FRAME_BYTES = 2_000_000


def split_jpegs(chunks: Iterator[bytes]) -> Iterator[bytes]:
    pending = bytearray()
    for chunk in chunks:
        pending.extend(chunk)
        while True:
            start = pending.find(b'\xff\xd8')
            if start < 0:
                pending[:] = pending[-1:]
                break
            if start:
                del pending[:start]
            end = pending.find(b'\xff\xd9', 2)
            if end < 0:
                if len(pending) > MAX_FRAME_BYTES:
                    pending.clear()
                break
            frame = bytes(pending[:end + 2])
            del pending[:end + 2]
            if len(frame) <= MAX_FRAME_BYTES:
                yield frame


def capture_stream(uri: str, stop: threading.Event,
                   on_frame: Callable[[bytes], None], fps: float = 1) -> None:
    """Reconnect on RTSP failure; never expose the URI in logs or responses."""
    if fps <= 0 or fps > 10:
        raise ValueError('invalid_fps')
    executable = shutil.which('ffmpeg') or next(
        (str(path) for path in (Path('/opt/homebrew/bin/ffmpeg'),
                                Path('/usr/local/bin/ffmpeg'), Path('/usr/bin/ffmpeg'))
         if path.is_file() and os.access(path, os.X_OK)), None)
    if not executable:
        raise RuntimeError('ffmpeg_unavailable')
    command = [executable, '-hide_banner', '-loglevel', 'error',
               '-rtsp_transport', 'tcp', '-i', uri, '-an', '-vf', f'fps={fps:g}',
               '-f', 'image2pipe', '-vcodec', 'mjpeg', '-q:v', '5', '-']
    while not stop.is_set():
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   bufsize=0)
        try:
            def chunks():
                while not stop.is_set() and process.poll() is None:
                    ready, _, _ = select.select([process.stdout], [], [], 1)
                    if ready:
                        data = os.read(process.stdout.fileno(), 65536)
                        if not data:
                            break
                        yield data
            for frame in split_jpegs(chunks()):
                if stop.is_set():
                    break
                on_frame(frame)
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            process.stdout.close()
        stop.wait(2)
