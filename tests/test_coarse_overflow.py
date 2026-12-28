#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A coarse parcel with more roads than its record holds, and an area number too large for its byte."""
import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import addre_io
import clarion_bg
import clarion_format
import clarion_profile
try:
    import lev_roads                     # needs shapely
except ImportError:
    lev_roads = None


def crooked(n, points=60):
    """n separate links of `points` points each, as graph_build hands them to put()."""
    return [(5, None, [(x * 30, (i * 7 + x % 2 * 9) % 2000) for x in range(points)], i + 1, None, 0, False) for i in range(n)]


@unittest.skipIf(lev_roads is None, 'shapely is not installed')
class Overflow(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, lev_roads, 'STRAIGHT_LINES', lev_roads.STRAIGHT_LINES)
        lev_roads.STRAIGHT_LINES = False

    def put(self, level, items):
        """(the parcel's road unit in words, what was printed)"""
        hdr = [1, 2, 0xfa] + [0xffff, 0] * 9 + [352]
        plain = clarion_bg.build_record(dict(hdr=hdr[:20] + [352, 0], nlayers=9, layers={}, sections={}, gi=9))
        D = dict(rows=[[None, dict(plain=plain)] if level != 5 else [dict(plain=plain)]], cols=1, pairs=2 if level != 5 else 1, y=32, x=904)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            n = lev_roads.put(D, level, 0, 0, items, 352, False)
        self.assertEqual(n[1], sum(len(it[2]) for it in items))
        return D['rows'][0][0]['plain'], out.getvalue()

    def links(self, plain, level):
        """The (link id, points) of every shape in the record."""
        words = clarion_bg.struct.unpack('>%dH' % (len(plain) // 2), plain)
        at = 2 * words[7]; got = []
        for layer in range(11):
            off, count = words[at + 2 * layer], words[at + 2 * layer + 1]
            if off == 0xffff: continue
            p = at + 2 * off
            for _ in range(count):
                s = lev_roads.decode(list(words[p:p + words[p] % 0x1000]), level)
                got += [(lid, len(pts)) for lid, pts in s['links']]
                p += words[p] % 0x1000
        return got

    def test_a_parcel_that_fits_is_written_as_it_is(self):
        for level in (4, 5):
            for straight in (False, True):
                lev_roads.STRAIGHT_LINES = straight
                plain, said = self.put(level, crooked(5))
                self.assertEqual(said, '')
                self.assertEqual(sorted(self.links(plain, level)), [(i, 59) for i in range(1, 6)])

    def test_too_many_roads_stop_the_build(self):
        for level, hint in ((3, False), (4, False), (5, True)):
            with self.assertRaises(SystemExit) as e:
                self.put(level, crooked(1200))
            self.assertIn('level %d parcel (0, 0)' % level, str(e.exception))
            self.assertIn('coarse_straight_lines', str(e.exception))
            self.assertEqual('level5_share' in str(e.exception), hint)

    def test_straight_lines_keep_every_link(self):
        lev_roads.STRAIGHT_LINES = True
        for level in (4, 5):
            plain, said = self.put(level, crooked(1200))
            self.assertIn('WARN: level %d parcel (0, 0)' % level, said)
            self.assertEqual(sorted(self.links(plain, level)), [(i, 1) for i in range(1, 1201)])

    def test_a_run_of_links_keeps_them_all(self):
        lev_roads.STRAIGHT_LINES = True
        step = [(5, None, [(i * 10 + x % 2, 1990 - x) for x in range(3)] + [(i * 10 + 10, 1990)], 2000 + i, None, 0, False) for i in range(50)]
        for a, b in zip(step, step[1:]): b[2][0] = a[2][-1]
        self.assertEqual(len(lev_roads.link_runs(step)), 1)
        plain, _ = self.put(4, crooked(1200) + step)
        self.assertEqual({lid for lid, _ in self.links(plain, 4)}, set(range(1, 1201)) | set(range(2000, 2050)))

    def test_a_loop_keeps_its_shape(self):
        lev_roads.STRAIGHT_LINES = True
        loop = (5, None, [(10, 10), (30, 10), (30, 30), (10, 10)], 3000, None, 0, False)
        plain, _ = self.put(4, crooked(1200) + [loop])
        self.assertIn((3000, 3), self.links(plain, 4))

    def test_too_many_for_straight_lines_still_stops(self):
        lev_roads.STRAIGHT_LINES = True
        with self.assertRaises(SystemExit) as e:
            self.put(5, crooked(12000, 6))
        self.assertIn('not even as straight lines', str(e.exception))

    def test_the_profile_turns_it_on(self):
        self.assertFalse(clarion_profile.load('iceland').coarse_straight_lines)


class LastLevel(unittest.TestCase):
    def test_it_warns_once_per_area(self):
        self.addCleanup(addre_io.CLAMPED.clear)
        fmt = clarion_format.get('x08-03'); out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for name in ('Rua Um', 'Rua Dois'):
                addre_io.name_record(name, 1, 2, (1, 2, 300), fmt=fmt)
            addre_io.name_record('Rua Um', 1, 2, (1, 2, 255), fmt=fmt)
        self.assertEqual(out.getvalue().count('WARN'), 1)
        self.assertIn('(1, 2, 300)', out.getvalue())


if __name__ == '__main__':
    unittest.main()
