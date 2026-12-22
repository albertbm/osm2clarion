#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The country of a road, way by way, in a cell that holds the roads of two countries.

    python3 -m unittest tests.test_road_country -v

Measured on the 45 tiles of the 2014 QY7 card: a section-2 record lists every country of its
parcel in rising order (12,390 of 12,390 border records), the road-shape record carries the
first two at words 20 and 21 (956,198 of 956,198 records with both), and each shape's names
item has the country of its own road.
"""
import hashlib, struct, sys, unittest, zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import clarion_profile, clarion_rd, fa_encode, rd_build, rd_check, rd_encode

CELL = 'B60R050R'      # Tornio and Haparanda
FI, SE = 246, 752
# sha256 over every record of ways() at levels 1 and 2, taken with the code before a way could
# name its country
BEFORE = 'bd1bae41bdee93dc104c9c46db0c749fcde654a5336c92f3f4d21d56a6e4a0be'


def ways(fi=None, se=None):
    a = dict(id=1, hw='primary', name='Hallituskatu', ref='29', dir=0, maxspeed='50',
             nodes=[(24.160, 65.846), (24.150, 65.846), (24.146, 65.8465)])
    b = dict(id=2, hw='primary', name='Storgatan', ref='E4', dir=0, maxspeed='50',
             nodes=[(24.146, 65.8465), (24.140, 65.847), (24.130, 65.847)])
    c = dict(id=3, hw='residential', name='Rantakatu', ref=None, dir=0, nodes=[(24.150, 65.846), (24.150, 65.850)])
    if fi: a['country'] = c['country'] = fi
    if se: b['country'] = se
    return [a, b, c]


def encode(w, level):
    return rd_build.encode_parcels(rd_build.build_graphs(w, CELL, level, True), level)


def digest(w):
    h = hashlib.sha256()
    for level in (1, 2):
        recs = encode(w, level)
        for pc in sorted(recs):
            for part in recs[pc]: h.update(repr(part).encode())
    return h.hexdigest()


def item_countries(section):
    """Word 5 of each names item, in shape order."""
    h = struct.unpack_from('>12H', section)
    sub = section[4 * h[4]:]; o = 16; out = []
    for _ in range(struct.unpack_from('>H', sub, 2)[0]):
        it = struct.unpack_from('>9H', sub, o)
        out.append(it[5]); o += 2 * it[1]
    return out


class TestRoadCountry(unittest.TestCase):
    def setUp(self):
        self.was = [(m, k, getattr(m, k)) for m, ks in ((rd_build, ('ORIGIN', 'COUNTRY', 'SPEED_UNIT', 'FMT')), (rd_encode, ('FMT',)),
                                                        (fa_encode, ('FMT', 'LIFT_SECONDARY', 'LIFT_ROUTES'))) for k in ks]
        rd_build.use_profile(clarion_profile.load(str(ROOT / 'profiles' / 'finland.toml')))

    def tearDown(self):
        for m, k, v in self.was: setattr(m, k, v)

    def test_one_country_writes_the_bytes_it_did(self):
        self.assertEqual(digest(ways()), BEFORE)
        self.assertEqual(digest(ways(fi=FI, se=FI)), BEFORE, 'ways that name the profile\'s country change nothing')

    def test_a_border_parcel_lists_both_countries(self):
        recs = encode(ways(FI, SE), 1); alone = encode(ways(), 1)
        seen = {}
        for pc, (graph, _, shapes, _, section) in recs.items():
            rec = clarion_rd.parse_record(graph)
            seen[tuple(rec['countries'])] = pc
            self.assertEqual(rec['pairs'][0][0], 26 + len(rec['countries']), 'unit 0 starts after the list')
            self.assertEqual(rd_check.check(graph, 1), rd_check.check(alone[pc][0], 1), 'the body reads as it did')
            self.assertEqual(graph[54 + 2 * (len(rec['countries']) - 1):], alone[pc][0][54:], 'and is the same body')
            w = struct.unpack_from('>22H', shapes)
            self.assertEqual([c for c in w[20:22] if c], list(rec['countries']))
            self.assertEqual(sorted(set(item_countries(section))), list(rec['countries']))
        self.assertIn((FI, SE), seen)
        self.assertIn((FI,), seen, 'a parcel with one country\'s roads keeps the one-word list')
        _, _, _, _, section = recs[seen[(FI, SE)]]
        self.assertEqual(sorted(item_countries(section)), [FI, FI, SE], 'each shape has its own road\'s country')

    def test_level_2_carries_the_list_in_both_parts(self):
        (graph, partb, shapes, _, section), = encode(ways(FI, SE), 2).values()
        for part in (graph, partb):
            self.assertEqual(struct.unpack_from('>2H', part, 52), (FI, SE))
        self.assertEqual(struct.unpack_from('>II', partb, 20), (28, (len(partb) - 56) // 2))
        self.assertEqual(struct.unpack_from('>22H', shapes)[20:22], (FI, SE))
        self.assertEqual(sorted(item_countries(section)), [FI, FI, SE])

    def test_a_shape_stops_at_the_border(self):
        """One street, same name and class on both sides: one shape in one country, two across a border."""
        def street(se):
            a = dict(id=1, hw='residential', name='Krannikatu', ref=None, dir=0, nodes=[(24.150, 65.846), (24.148, 65.846)])
            b = dict(id=2, hw='residential', name='Krannikatu', ref=None, dir=0, nodes=[(24.148, 65.846), (24.146, 65.846)])
            side = dict(id=3, hw='residential', name='Sivukatu', ref=None, dir=0, nodes=[(24.148, 65.846), (24.148, 65.847)])
            a['country'] = side['country'] = FI; b['country'] = se
            return [a, b, side]
        for se, want in ((FI, [FI, FI]), (SE, [FI, FI, SE])):
            (_, _, _, _, section), = encode(street(se), 1).values()
            self.assertEqual(sorted(item_countries(section)), want)

    def test_a_neighbours_road_takes_its_own_area_codes(self):
        pc = (98, 948, 24, 4)
        old = rd_build.AREA_BASE, dict(rd_build.AREA_OTHER)
        try:
            rd_build.AREA_BASE = {(1,) + pc: (6, 2, 4)}
            rd_build.AREA_OTHER[SE] = {(1,) + pc: (9, 1, 7)}
            rd_build.STATE.area_grid = None; rd_build.STATE.area_grids.clear()
            self.assertEqual(rd_build.area_of(1, pc), (6, 2, 4))
            self.assertEqual(rd_build.area_of(1, pc, country=SE), (9, 1, 7))
            self.assertEqual(rd_build.area_of(1, pc, country=578), (0, 0, 0), 'no codes read for that country')
            recs = encode(ways(FI, SE), 1)
            section = recs[pc][4]
            h = struct.unpack_from('>12H', section); sub = section[4 * h[4]:]
            items = [struct.unpack_from('>9H', sub, 16 + 18 * i) for i in range(struct.unpack_from('>H', sub, 2)[0])]
            self.assertEqual(sorted((it[5], it[6:9]) for it in items), [(FI, (6, 2, 4)), (FI, (6, 2, 4)), (SE, (9, 1, 7))])
        finally:
            rd_build.AREA_BASE = old[0]
            rd_build.AREA_OTHER.clear(); rd_build.AREA_OTHER.update(old[1])
            rd_build.STATE.area_grid = None; rd_build.STATE.area_grids.clear()


if __name__ == '__main__':
    unittest.main()
