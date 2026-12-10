# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import extract_frway
import frway_io


class TestRecords(unittest.TestCase):
    def test_main_record_round_trip(self):
        f = dict(name=b'WROCLAW POLUDNIE', levels=(20, 2, 22, 6, 16), attr=frway_io.ENTRANCE, index=3, lat=0xa6ee,
                 lon=0xd7ce, xw=0x0e27, y=0x04ef, refs=((2, 0x40, 0x1da), (2, 0, 0x1e0), (3, 0x40, 0x1ec)),
                 glat=0xa6ee, glon=0xd7cf, first=False)
        r = frway_io.main_record(**f)
        self.assertEqual(r[0] >> 3, 0x0d)
        self.assertEqual(frway_io.parse_main(r), f)
        self.assertEqual(frway_io.main_record(**dict(f, first=True))[0] >> 3, 0x0c)

    def test_an_odd_name_is_padded(self):
        f = frway_io.parse_main(frway_io.main_record(b'KLAJ 75', (20, 0, 0, 0, 0), frway_io.EXIT, 0, 1, 2, 0x800, 4,
                                                     ((2, 0x40, 8), (3, 0x40, 12))))
        self.assertEqual(f['name'], b'KLAJ 75')

    def test_route_record(self):
        r = frway_io.route_record(b'A12', (20, 4, 5, 4, 8), 100, 2)
        self.assertEqual(r.hex(), 'a00c000000640002050200140004000500040008413132' + '00')
        self.assertEqual(frway_io.parse_route(r), dict(number=b'A12', levels=(20, 4, 5, 4, 8), first=100, count=2))

    def test_keys_are_the_shortest_starts_no_other_route_shares(self):
        got = frway_io.route_keys([b'14', b'5', b'A1', b'A12', b'A15', b'A2', b'E28', b'E30', b'S3'])
        self.assertEqual(got, {b'14': b'1', b'5': b'5', b'A1': b'A1', b'A12': b'A12', b'A15': b'A15', b'A2': b'A2',
                               b'E28': b'E2', b'E30': b'E3', b'S3': b'S'})

    def test_content_numbers_a_route_and_marks_its_first_record(self):
        rec = dict(name=b'X', levels=(20, 1, 2, 3, 4), attr=frway_io.EXIT, lat=1, lon=2, xw=0x800, y=0,
                   refs=((2, 0x40, 8), (3, 0x40, 12)))
        keys, rows, rrecs, mrecs = frway_io.content([(b'S3', [rec, rec]), (b'A4', [rec])])
        self.assertEqual(keys, [(b'A', 0, 1), (b'S', 1, 1)])
        self.assertEqual([frway_io.parse_route(r)['first'] for r in rrecs], [0, 1])
        self.assertEqual([(m[0] >> 3, frway_io.parse_main(m)['index']) for m in mrecs], [(0x0c, 0), (0x0c, 0), (0x0d, 1)])
        self.assertEqual(rows[1][-4:], b'\0\0\0\1')


class TestRamps(unittest.TestCase):
    def test_exit_and_entrance_take_the_junction_name(self):
        loc = {1: (51.0, 17.0), 2: (51.0, 17.01), 3: (51.0, 17.02), 10: (51.001, 17.011), 11: (51.002, 17.012),
               20: (50.999, 17.0)}
        mains = [(['A4'], [1, 2, 3])]
        links = [([2, 10, 11], ''), ([20, 1], 'Opole'), ([11, 10], '')]
        out, left = extract_frway.ramps(mains, links, {2: 'Wrocław Południe'}, loc)
        self.assertEqual([(e['route'], e['kind'], e['name']) for e in out],
                         [('A4', 'entrance', 'Wrocław Południe'), ('A4', 'exit', 'Wrocław Południe')])
        ex = out[1]
        self.assertAlmostEqual(extract_frway.metres((ex['lat'], ex['lon']), loc[2]), 40, delta=1)
        self.assertEqual(left, {})

    def test_a_ramp_without_a_name_is_counted(self):
        loc = {1: (51.0, 17.0), 2: (51.0, 17.1), 10: (51.001, 17.1)}
        out, left = extract_frway.ramps([(['S8'], [1, 2])], [([2, 10], '')], {}, loc)
        self.assertEqual((out, left), ([], {'exit without a name': 1}))

    def test_refs(self):
        import re
        p = re.compile('^[AS][0-9]+[a-z]?$')
        self.assertEqual(extract_frway.route_refs('A4; E 40;S8', p), ['A4', 'S8'])
        self.assertEqual(extract_frway.route_refs(None, p), [])


if __name__ == '__main__':
    unittest.main()
