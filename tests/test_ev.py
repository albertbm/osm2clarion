# SPDX-License-Identifier: GPL-3.0-or-later
"""Charging stations: REFER002 records, the nearby tree, the area table and the OSM filter."""
import os
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools' / 'addr'))

import ev_point
import extract_ev


class TestRecords(unittest.TestCase):
    def test_station_record_round_trip(self):
        f = dict(name=b'QWELLO', levels=(20, 3, 7, 11), detail=0x215, lat=0xa6dc, lon=0xd75f, xw=0x800 | 77, y=1900,
                 glat=0xa6dc, glon=0xd75e, refs=((2, 0x40, 300), (3, 0x40, 305)), info=7, address=b'12@RYNEK',
                 items=b'', arrival=0, parking=0, flags=0x0c)
        r = ev_point.station_record(**f)
        self.assertEqual(len(r), 2 * (struct.unpack_from('>H', r)[0] & 0x7ff))
        self.assertEqual(ev_point.parse_station(r), f)

    def test_an_unnamed_station_has_no_name_words(self):
        r = ev_point.station_record(name=b'', levels=(20, 3), detail=0x211, lat=1, lon=2, xw=0x800, y=0, glat=1, glon=2,
                                    refs=((2, 0x40, 0),), info=0)
        self.assertEqual(ev_point.parse_station(r)['name'], b'')

    def test_info_record_round_trip(self):
        f = dict(postcode=b'50-001', phone=b'+(48)-711234567', extended=b'1 2;3 2;@;*;&1;!;%;?', installed=b'QWELLO',
                 limitation=b'', capacity=b'\0\0', plug=bytes.fromhex('000206010001869800002'[:20]), image=b'\0\0')
        r = ev_point.info_record(**f)
        self.assertEqual(struct.unpack_from('>H', r)[0] * 2, len(r))
        self.assertEqual(ev_point.parse_info(r), f)

    def test_row_pads_the_ladder(self):
        self.assertEqual(ev_point.row((21, 6, 4, 5), 3, 0x211).hex(),
                         '0015000600040005ffffffff02110077ffff3f0000000003')

    def test_nearby_tree_round_trip(self):
        names = [b'B', b'A', b'C']
        items = [(0, 0xa6dc, 0xd75f, 0x805, 9, 0x211), (1, 0xa6dc, 0xd75f, 0x805, 9, 0x205),
                 (2, 0xa52f, 0xd10e, 0x8ff, 3, 0x211)]
        nb = ev_point.nearby_frame(items, names)
        self.assertEqual(len(nb) % 0x100, 0)
        back = ev_point.parse_nearby(nb, 0, 2)
        # two stations on one spot are in name order
        self.assertEqual([it[0] for it in back], [2, 1, 0])
        self.assertEqual(sorted(back), sorted(items))


class TestAreaTable(unittest.TestCase):
    def coord(self, areas):
        import build_ev
        d = bytearray(0x1100)
        body = b''.join((1 << 47 - a).to_bytes(6, 'big') + struct.pack('>4H', *box) for a, box in areas)
        words = (10 + len(body) + 8) // 2
        d[0x1000:0x1000 + 10 + len(body) + 8] = (struct.pack('>5H', 0, words, len(areas), 7, 0) + body
                                                 + struct.pack('>HHI', 0, words, 0))
        return build_ev, bytes(d)

    def test_a_new_area_goes_in_area_order(self):
        build_ev, d = self.coord([(1, (1, 2, 3, 4)), (21, (5, 6, 7, 8))])
        out = build_ev.coord_with(d, 20, (9, 10, 11, 12))
        self.assertEqual(build_ev.coord_areas(out), [(1, (1, 2, 3, 4)), (20, (9, 10, 11, 12)), (21, (5, 6, 7, 8))])
        self.assertEqual(len(out), len(d))

    def test_an_area_it_has_takes_the_new_box(self):
        build_ev, d = self.coord([(20, (1, 2, 3, 4))])
        self.assertEqual(build_ev.coord_areas(build_ev.coord_with(d, 20, (5, 6, 7, 8))), [(20, (5, 6, 7, 8))])

    def test_extended_string(self):
        import build_ev
        self.assertEqual(build_ev.extended(0, 2, None, False), b'3 3;@;*;&3;!;%;?')
        self.assertEqual(build_ev.extended(1, 2, False, True), b'1 1;3 1;@;*;&1;!;%;?')
        self.assertEqual(build_ev.extended(1, 0, True, False), b'1 2;@;*;&3;!;%;?')

    def test_phone(self):
        import build_ev
        self.assertEqual(build_ev.phone_text('+48 71 123 45 67'), b'+(48)-711234567')
        self.assertIsNone(build_ev.phone_text('71 123 45 67'))


class TestOsmFilter(unittest.TestCase):
    PLUGS = set(extract_ev.DEFAULT.split(','))

    def test_sockets(self):
        st = lambda **t: extract_ev.station(dict(amenity='charging_station', **t), self.PLUGS)
        self.assertEqual(st(**{'socket:chademo': '1', 'socket:type2': '2', 'socket:type2_combo': '1'}), (1, 2))
        self.assertIsNone(st(**{'socket:type2_combo': '2'}))
        self.assertIsNone(st(**{'socket:tesla_supercharger': '8'}))
        self.assertEqual(st(capacity='4'), (0, 4))
        self.assertEqual(st(), (0, 1))
        self.assertEqual(st(**{'socket:type2': 'yes', 'socket:type2:output': '22 kW'}), (0, 1))
        self.assertIsNone(st(access='private'))
        self.assertIsNone(st(motorcar='no', **{'socket:schuko': '2'}))


@unittest.skipUnless(os.environ.get('OSM2CLARION_FACTORY_EV'), 'set OSM2CLARION_FACTORY_EV to a factory REFER002 POINT file')
class TestFactory(unittest.TestCase):
    def test_round_trip(self):
        import clarion_profile
        d = Path(os.environ['OSM2CLARION_FACTORY_EV']).read_bytes()
        p = ev_point.Stations(d)
        self.assertEqual([ev_point.station_record(**ev_point.parse_station(r)) for r in p.names], p.names)
        self.assertEqual([ev_point.info_record(**ev_point.parse_info(r)) for r in p.infos], p.infos)
        self.assertEqual(ev_point.assemble(p, clarion_profile.load('finland').fmt.deflate), d)


if __name__ == '__main__':
    unittest.main()
