from __future__ import annotations

import unittest

from sentry_stream import split_jpegs


class StreamParsingTests(unittest.TestCase):
    def test_complete_frames_across_chunk_boundaries(self):
        chunks = [b'noise\xff', b'\xd8first\xff\xd9\xff\xd8sec', b'ond\xff\xd9']
        self.assertEqual(list(split_jpegs(iter(chunks))),
                         [b'\xff\xd8first\xff\xd9', b'\xff\xd8second\xff\xd9'])


if __name__ == '__main__':
    unittest.main()
