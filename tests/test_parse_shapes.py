#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""clarion_bg.parse_shapes: a line is a start point and signed byte steps, short data included."""
import random
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import clarion_bg as bg


def by_hand(d, p, n):
    """The same shapes decoded a byte at a time."""
    out = []
    for _ in range(n):
        cnt, typ, ref, x, y = struct.unpack_from('>HHHHH', d, p)
        p += 10
        pts = [(x, y)]
        for _ in range(cnt - 1):
            x += bg.s8(d[p])
            y += bg.s8(d[p + 1])
            p += 2
            pts.append((x, y))
        out.append(dict(type=typ, ref=ref, pts=pts))
    return p, out


def outcome(fn):
    try:
        return fn()
    except (struct.error, IndexError) as e:
        return type(e)


class TestParseShapes(unittest.TestCase):
    def test_random_runs_cut_at_every_length(self):
        rnd = random.Random(1)
        data, counts = b'xx', (0, 1, 2, 5, 40)
        for cnt in counts:
            data += struct.pack('>HHHHH', cnt, 7, 9, 100, 3) + rnd.randbytes(2 * max(cnt - 1, 0))
        for end in range(len(data) + 1):
            for buf in (data[:end], bytearray(data[:end]), memoryview(data)[:end]):
                self.assertEqual(outcome(lambda: bg.parse_shapes(buf, 2, 0x40, len(counts))),
                                 outcome(lambda: by_hand(buf, 2, len(counts))), end)

    def test_every_step_value(self):
        data = struct.pack('>HHHHH', 257, 1, 2, 0, 0) + bytes(b for v in range(256) for b in (v, 255 - v))
        self.assertEqual(bg.parse_shapes(data, 0, 0x40, 1), by_hand(data, 0, 1))

    def test_nothing_to_read(self):
        self.assertEqual(bg.parse_shapes(b'', 0, 0x40, 0), (0, []))


if __name__ == '__main__':
    unittest.main()
