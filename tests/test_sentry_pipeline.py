from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import numpy as np

from sentry_pipeline import FaceCandidate, FaceCandidateBuffer, FaceEventSelector


class SentryPipelineTests(unittest.TestCase):
    def test_standing_face_produces_two_candidates_and_new_face_is_not_hidden(self):
        selector = FaceEventSelector()
        now = datetime.now(timezone.utc)
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        frame[10:60, 10:60] = 100
        other = frame.copy()
        other[10:35, 10:60] = 255
        self.assertTrue(selector.select(frame, [(10, 10, 50, 50)], now))
        self.assertTrue(selector.select(frame, [(10, 10, 50, 50)], now+timedelta(seconds=1)))
        self.assertFalse(selector.select(frame, [(10, 10, 50, 50)], now+timedelta(seconds=2)))
        self.assertTrue(selector.select(other, [(10, 10, 50, 50)], now+timedelta(seconds=3)))

    def test_overflow_is_visible_without_blocking_capture(self):
        buffer = FaceCandidateBuffer(capacity=1)
        now = datetime.now(timezone.utc)
        buffer.put(FaceCandidate('one', now, b'first'))
        buffer.put(FaceCandidate('two', now, b'second'))
        self.assertEqual(buffer.status()['overflow'], 1)
        self.assertEqual(buffer.queue.get_nowait().jpeg, b'first')
        buffer.queue.task_done()


if __name__ == '__main__':
    unittest.main()
