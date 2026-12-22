from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from sentry_match import Confirmation


class MatchConfirmationTests(unittest.TestCase):
    def test_requires_two_matching_frames(self):
        state = Confirmation()
        now = datetime.now(timezone.utc)
        self.assertFalse(state.observe(.27, now))
        self.assertTrue(state.observe(.28, now + timedelta(seconds=5)))

    def test_rejection_breaks_sequence(self):
        state = Confirmation()
        now = datetime.now(timezone.utc)
        self.assertFalse(state.observe(.27, now))
        self.assertFalse(state.observe(.31, now + timedelta(seconds=5)))
        self.assertFalse(state.observe(.28, now + timedelta(seconds=10)))

    def test_expired_confirmation_and_cooldown(self):
        state = Confirmation()
        now = datetime.now(timezone.utc)
        self.assertFalse(state.observe(.27, now))
        self.assertFalse(state.observe(.27, now + timedelta(seconds=21)))
        self.assertTrue(state.observe(.27, now + timedelta(seconds=26)))
        self.assertFalse(state.observe(.27, now + timedelta(seconds=31)))
        self.assertFalse(state.observe(.27, now + timedelta(minutes=10)))
        self.assertFalse(state.observe(.27, now + timedelta(minutes=10, seconds=31)))
        self.assertTrue(state.observe(.27, now + timedelta(minutes=10, seconds=36)))


if __name__ == '__main__':
    unittest.main()
