# SPDX-License-Identifier: GPL-3.0-or-later
"""Charging stations: REFER002 records, the nearby tree, the area table and the OSM filter."""
import argparse
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools' / 'addr'))

import clarion_format
import drstr_add
import drstr_refresh
import ev_point
import extract_ev
import fatedit
import fatread
from addr import build_ev

class TestRecords(unittest.TestCase):
    def test_station_record_round_trip(self):
        f = ev_point.Station(name=b'QWELLO', levels=(20, 3, 7, 11), detail=0x215, lat=0xa6dc, lon=0xd75f, xw=0x800 | 77, y=1900,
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
        self.assertEqual(build_ev.extended(0, 2, None, False), b'3 3;@;*;&3;!;%;?')
        self.assertEqual(build_ev.extended(1, 2, False, True), b'1 1;3 1;@;*;&1;!;%;?')
        self.assertEqual(build_ev.extended(1, 0, True, False), b'1 2;@;*;&3;!;%;?')

    def test_phone(self):
        self.assertEqual(build_ev.phone_text('+48 71 123 45 67'), b'+(48)-711234567')
        self.assertIsNone(build_ev.phone_text('71 123 45 67'))

    def test_phone_country_code_is_as_long_as_the_itu_makes_it(self):
        self.assertEqual(build_ev.phone_text('+1 212 555 0100'), b'+(1)-2125550100')
        self.assertEqual(build_ev.phone_text('+7 495 123-45-67'), b'+(7)-4951234567')
        self.assertEqual(build_ev.phone_text('+358 9 1234567'), b'+(358)-91234567')
        self.assertEqual(build_ev.phone_text('+420 123 456 789'), b'+(420)-123456789')

    def test_phone_with_full_width_digits_is_no_number(self):
        # str.isdigit takes these, and the ASCII encode of them raised
        self.assertIsNone(build_ev.phone_text('+４８ ７１ １２３ ４５ ６７'))
        self.assertEqual(build_ev.phone_text('+48 71 123 45 67 (wew. ４)'), b'+(48)-711234567')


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

    def test_a_tethered_type_2_cable_is_no_plug_of_the_default_car(self):
        plugs = set(extract_ev.DEFAULT.split(','))
        tags = {'amenity': 'charging_station', 'socket:type2_cable': '2'}
        self.assertIsNone(extract_ev.station(tags, plugs))
        self.assertEqual(extract_ev.station(tags, plugs | {'type2_cable'}), (0, 2))
        self.assertEqual(extract_ev.station(dict(tags, **{'socket:type2': '1'}), plugs), (0, 1))

    def test_a_socket_tag_that_says_no_is_no_outlet(self):
        st = lambda **t: extract_ev.station(dict(amenity='charging_station', **t), self.PLUGS)
        self.assertIsNone(st(**{'socket:type2': 'no'}))
        self.assertIsNone(st(**{'socket:type2': '0', 'socket:chademo': 'no'}, capacity='4'))
        self.assertEqual(st(**{'socket:type2': 'no', 'socket:chademo': '1'}), (1, 0))


class TestTwins(unittest.TestCase):
    @staticmethod
    def s(sid, lat, quick=0, normal=1, name='', **more):
        return dict(id=sid, lat=lat, lon=17.0, name=name, quick=quick, normal=normal, **more)

    def test_two_nodes_15_m_apart_are_two_stations(self):
        kept, twins = extract_ev.merge_twins([self.s('n1', 51.0), self.s('n2', 51.000135, quick=1, normal=0)])
        self.assertEqual((len(kept), twins), (2, 0))
        self.assertEqual(sum(k['quick'] for k in kept), 1)

    def test_a_node_and_the_area_around_it_are_one_and_keep_the_quick_charger(self):
        kept, twins = extract_ev.merge_twins([self.s('w7', 51.000135, quick=1, normal=0, street='RYNEK'),
                                              self.s('n1', 51.0, name='QWELLO')])
        self.assertEqual(twins, 1)
        self.assertEqual(kept, [self.s('n1', 51.0, quick=1, normal=1, name='QWELLO', street='RYNEK')])

    def test_a_node_and_an_area_30_m_apart_are_two(self):
        self.assertEqual(extract_ev.merge_twins([self.s('n1', 51.0), self.s('w7', 51.00027)])[1], 0)

    def test_a_pair_two_narrow_longitude_cells_apart_is_one(self):
        # at 64.1 N a cell of the grid is 24.3 m wide: 24.5 m east-west can be two cells apart
        for lon in (-21.9400001, -21.9404):
            a = dict(self.s('n1', 64.1), lon=lon)
            b = dict(self.s('w7', 64.1), lon=lon + 24.5 / (111195 * math.cos(math.radians(64.1))))
            self.assertLessEqual(extract_ev.metres(a, b), extract_ev.DUP_M)
            self.assertEqual(extract_ev.merge_twins([a, b])[1], 1, lon)

    def test_30_m_east_west_in_the_north_is_still_two(self):
        a = dict(self.s('n1', 64.1), lon=-21.9400001)
        b = dict(self.s('w7', 64.1), lon=-21.9400001 + 30 / (111195 * math.cos(math.radians(64.1))))
        self.assertEqual(extract_ev.merge_twins([a, b])[1], 0)


def template():
    """A REFER002 POINT file's fixed parts with no station in them: the header page, the nearby
    table's head and the definition region with its two field dictionaries, laid out as
    ev_point reads them. What a build takes from the card's first file."""
    c = ev_point.Content()
    prefix = bytearray(0x1100)
    struct.pack_into('>I', prefix, 0x1002, 0xffffffff)
    prefix[0x1036:0x1040] = b'\x06\x00\x00\x01REGION'
    c.prefix = bytes(prefix)
    c.near_head = struct.pack('>HIIHHHHHHHHH', 0xffff, 0, 0, 0, 0, 5, 0x8c00, ev_point.LEAF_W, 0, 0, 1,
                              ev_point.CATEGORY).ljust(0x100, b'\0')
    df = bytearray(ev_point.DF_LEN)
    for label, at, skip, fields, tail in ((b'FACILITY', 62, 8, ev_point.FAC_FIELDS, 670),
                                          (b'INFORMATION', 398, 12, ev_point.INF_FIELDS, 698)):
        df[at:at + len(label)] = label
        df[tail:tail + len(label)] = label
        o = at + skip
        for name in fields:
            df[o + 14] = len(name)
            df[o + 16:o + 16 + len(name)] = name.encode()
            o += 16 + len(name) + len(name) % 2
    c.df = bytes(df)
    return c


deflate = clarion_format.FORMATS['x08-02'].deflate


def content(stations, area=20):
    """A Content of (name, lat code, lon code, x, y, quick) stations on the template."""
    c = template()
    c.area = area
    recs = sorted(stations)
    c.infos = [ev_point.info_record(installed=name, plug=build_ev.plug_words(quick, 1),
                                    extended=build_ev.extended(quick, 1, None, False))
               for name, _la, _lo, _x, _y, quick in recs]
    c.names = [ev_point.station_record(name=name, levels=(20, 3, 7), detail=0x215 if quick else 0x211, lat=la, lon=lo,
                                       xw=0x800 | x, y=y, glat=la, glon=lo, refs=((2, 0x40, 5),), info=i)
               for i, (name, la, lo, x, y, quick) in enumerate(recs)]
    c.rows = [ev_point.row((20, 3, 7), i, 0x215 if quick else 0x211) for i, (*_r, quick) in enumerate(recs)]
    c.near = [(i, la, lo, 0x800 | x, y, 0x215 if quick else 0x211) for i, (_n, la, lo, x, y, quick) in enumerate(recs)]
    return c


STATIONS = [(b'QWELLO', 0xa6dc, 0xd75f, 77, 1900, 1), (b'RYNEK', 0xa6dc, 0xd75f, 300, 20, 0),
            (b'', 0xa52f, 0xd10e, 5, 5, 0)]


class TestWholeFile(unittest.TestCase):
    def test_a_file_reads_back_and_assembles_to_the_same_bytes(self):
        c = content(STATIONS)
        d = ev_point.assemble(c, deflate)
        self.assertEqual(len(d) % 0x100, 0)
        back = ev_point.Stations(d)
        self.assertEqual((back.area, back.rows, back.names, back.infos, sorted(back.near)),
                         (20, c.rows, c.names, c.infos, sorted(c.near)))
        self.assertEqual(ev_point.assemble(back, deflate), d)

    def test_an_information_table_of_42_blocks_reads_back(self):
        # 8,201 to 8,400 stations: the tail table fills its 512 bytes and no zero word ends it
        n = 8201
        c = content([(b'S%04d' % i, 0xa000 + i // 100, 0xd000 + i % 100, 5, 5, 0) for i in range(n)])
        d = ev_point.assemble(c, deflate)
        back = ev_point.Stations(d)
        self.assertEqual((len(back.infos), back.infos, back.names), (n, c.infos, c.names))

    def test_every_record_survives_parse_and_pack(self):
        back = ev_point.Stations(ev_point.assemble(content(STATIONS), deflate))
        self.assertEqual([ev_point.station_record(**ev_point.parse_station(r)) for r in back.names], back.names)
        self.assertEqual([ev_point.info_record(**ev_point.parse_info(r)) for r in back.infos], back.infos)


class TestBuild(unittest.TestCase):
    """build() against a road layer that has one road: in parcel (a6dc, d75f) at x 100, y 1900."""

    def setUp(self):
        self.old = build_ev.link_refs
        self.road = (0xa6dc, 0xd75f)

        def link_refs(tile_recs, la, lo, x, y, lat, around=False):
            return (((2, 0x40, 5),), 100, 1900, self.road) if (la, lo) == self.road else None
        build_ev.link_refs = link_refs

    def tearDown(self):
        build_ev.link_refs = self.old

    def station(self, sid, x, **more):
        # a level-1 parcel is 1/32 degree of longitude wide: x units of 2048 across it
        lat, lon = build_ev.point_ll(*self.road, x, 1900)
        return dict(id=sid, lat=lat + 1e-9, lon=lon + 1e-9, name=sid, quick=0, normal=1, **more)

    def build(self, stations, old=None, boxes=()):
        return build_ev.build(template(), lambda lat, lon: (20, 3, 7), stations, {}, 20, old, boxes)

    def test_a_station_beside_the_road_is_written_and_one_far_from_it_is_not(self):
        # x 110 is some 10 m from the road at this latitude, x 1500 over a kilometre
        new, st, skipped = self.build([self.station('NEAR', 110), self.station('FAR', 1500)])
        self.assertEqual([ev_point.parse_station(r)['name'] for r in new.names], [b'NEAR'])
        self.assertEqual([k['id'] for k in skipped], ['FAR'])
        self.assertEqual(st['stations'], 1)

    def test_the_cards_stations_outside_the_rebuilt_cells_stay(self):
        old = ev_point.Stations(ev_point.assemble(content(STATIONS), deflate))
        lat0, lon0 = build_ev.point_ll(*self.road, 0, 0)
        new, st, _skipped = self.build([self.station('NEW', 110)], old, [(lon0, lat0, lon0 + 1 / 32, lat0 + 1 / 48)])
        got = [ev_point.parse_station(r) for r in new.names]
        # QWELLO and RYNEK are in the rebuilt parcel and go; the station in another parcel
        # stays as the card has it
        self.assertEqual(sorted(f['name'] for f in got), [b'', b'NEW'])
        self.assertEqual([f['info'] for f in got], [0, 1])
        kept = {ev_point.parse_station(r)['name']: (r, old.infos[ev_point.parse_station(r)['info']]) for r in old.names}
        for f, r, info in zip(got, new.names, new.infos):
            if f['name'] != b'NEW':
                self.assertEqual(ev_point.station_record(**ev_point.with_info(f, ev_point.parse_station(kept[f['name']][0])['info'])),
                                 kept[f['name']][0])
                self.assertEqual(info, kept[f['name']][1])
        self.assertEqual(st["the card's stations outside the rebuilt cells, kept"], 1)
        self.assertEqual(st["the card's stations in the rebuilt cells, replaced"], 2)
        d = ev_point.assemble(new, deflate)
        self.assertEqual(ev_point.Stations(d).names, new.names)

    def test_a_kept_station_goes_over_as_its_stored_bytes(self):
        old = ev_point.Stations(ev_point.assemble(content(STATIONS), deflate))
        calls = []
        record = ev_point.station_record
        with mock.patch.object(ev_point, 'station_record', lambda **f: calls.append(f['name']) or record(**f)):
            new, _st, _skipped = self.build([self.station('NEW', 110)], old, [])
        self.assertEqual(calls, [b'NEW'])       # the three kept ones were not packed again
        for r in new.names:
            f = ev_point.parse_station(r)
            if f['name'] != b'NEW':
                was = next(o for o in old.names if ev_point.parse_station(o)['name'] == f['name'])
                self.assertEqual(ev_point.reindexed(r, ev_point.parse_station(was)['info']), was)


class TestOtherForm(unittest.TestCase):
    """A card whose REFER002 is not the 2011 form (a 2014 QY7 card) stops the step with a reason."""

    def test_an_area_table_with_another_header_is_refused(self):
        d = bytearray(0x1300)
        struct.pack_into('>5H', d, 0x1000, 0, 203, 28, 7, 0)
        with self.assertRaisesRegex(ev_point.OtherForm, '203 words for 28 entries'):
            build_ev.coord_areas(bytes(d))

    def test_a_record_that_does_not_come_back_the_same_is_refused(self):
        r = ev_point.station_record(name=b'QWELLO', levels=(20, 3), detail=0x211, lat=1, lon=2, xw=0x800, y=0, glat=1,
                                    glon=2, refs=((2, 0x40, 0),), info=0)
        ev_point.check_form([r])
        # a reference block that is not the guide parcel's two words and whole references,
        # as on a card of another year: one word less
        other = struct.pack('>H', struct.unpack_from('>H', r)[0] - 1) + r[2:10] + bytes([r[10] - 1, r[11]]) + r[14:]
        with self.assertRaisesRegex(ev_point.OtherForm, 'record 1 of 2'):
            ev_point.check_form([r, other])

    def test_reindexed_changes_the_index_alone(self):
        r = ev_point.station_record(name=b'QWELLO', levels=(20, 3), detail=0x211, lat=1, lon=2, xw=0x800, y=0, glat=1,
                                    glon=2, refs=((2, 0x40, 0), (3, 0x40, 9)), info=7, address=b'1@RYNEK')
        self.assertEqual(ev_point.parse_station(ev_point.reindexed(r, 300)), ev_point.with_info(ev_point.parse_station(r), 300))
        self.assertEqual(ev_point.reindexed(r, 7), r)


def short_content(stations, area):
    """A Content in the 2014 form of (name, ladder, lat code, lon code, x, y) stations."""
    c = template()
    c.area = area
    c.infos = [ev_point.info_record(installed=name, plug=build_ev.plug_words(0, 1)) for name, *_r in stations]
    c.names = [ev_point.station_record(name=name, levels=levels, detail=0x211, lat=la, lon=lo, xw=0x800 | x, y=y, glat=None,
                                       glon=None, refs=(), info=i, address=b'@')
               for i, (name, levels, la, lo, x, y) in enumerate(stations)]
    c.rows = [ev_point.row(s[1], i, 0x211) for i, s in enumerate(stations)]
    c.near = [(i, la, lo, 0x800 | x, y, 0x211) for i, (_n, _lv, la, lo, x, y) in enumerate(stations)]
    return c


class TestShortForm(unittest.TestCase):
    """The 2014 form: no guide parcel words, a 6-byte end on the area table."""

    road = (0xa6dc, 0xd75f)

    def setUp(self):
        self.old = build_ev.link_refs
        build_ev.link_refs = lambda tiles, la, lo, x, y, lat, around=False: (((2, 0x40, 5),), x, y, self.road)

    def tearDown(self):
        build_ev.link_refs = self.old

    def station(self, sid, x, **more):
        lat, lon = build_ev.point_ll(*self.road, x, 1900)
        return dict(id=sid, lat=lat + 1e-9, lon=lon + 1e-9, name=sid, quick=0, normal=1, **more)

    def test_a_record_reads_back_and_takes_another_index(self):
        r = short_content([(b'QWELLO', (9, 0x800), *self.road, 77, 1900)], 9).names[0]
        self.assertEqual(r[10], 0)
        f = ev_point.parse_station(r)
        self.assertEqual((f['glat'], f['glon'], f['refs'], f['address']), (None, None, (), b'@'))
        self.assertEqual(ev_point.station_record(**f), r)
        self.assertEqual(ev_point.parse_station(ev_point.reindexed(r, 300)), ev_point.with_info(f, 300))

    def test_new_records_take_the_cards_form(self):
        card = short_content([(b'QWELLO', (9, 0x800), *self.road, 77, 1900)], 9)
        stations = [self.station('RYNEK', 110), dict(self.station('', 120), name='')]
        new, _st, _skipped = build_ev.build(card, lambda lat, lon: (9, 0x801), stations, {}, 9)
        got = [ev_point.parse_station(r) for r in new.names]
        self.assertEqual([(f['name'], f['address'], f['glat'], f['refs']) for f in got],
                         [(b'CHARGING STATION', b'@', None, ()), (b'RYNEK', b'@', None, ())])
        self.assertEqual({ev_point.parse_info(i)['plug'] for i in new.infos}, {bytes.fromhex('000186940001')})

    def area_table(self, entries, tail):
        words = (10 + 14 * len(entries) + tail) // 2
        blob = struct.pack('>5H', 0, words, len(entries), 7, 0)
        blob += b''.join((1 << 47 - a).to_bytes(6, 'big') + struct.pack('>4H', *box) for a, box in entries)
        blob += struct.pack('>HHI', 0, words, 0)[:tail]
        return bytes(0x1000) + blob + bytes(-len(blob) % 0x100) + b'\xaa' * 0x100

    def test_an_area_table_of_two_blocks_comes_back_as_it_was(self):
        entries = [(a, (a, a, a, a)) for a in range(28)]
        d = self.area_table(entries, 6)
        self.assertEqual(build_ev.coord_areas(d), entries)
        self.assertEqual(build_ev.coord_with(d, 3, (3, 3, 3, 3)), d)
        out = build_ev.coord_with(d, 3, (1, 2, 3, 4))
        self.assertEqual((len(out), out[-0x100:]), (len(d), d[-0x100:]))
        self.assertEqual(build_ev.coord_areas(out)[3], (3, (1, 2, 3, 4)))

    def test_no_card_station_in_the_cells_stops_with_a_reason(self):
        own = short_content([(b'HOME', (9, 0x800), *self.road, 100, 1900)], 9)
        coord = self.area_table([(9, (0xa6dc, 0xd75f, 0xa6dc, 0xd75f))], 6)
        P = build_ev.clarion_profile.load('finland')
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(build_ev.clarion_profile, 'cell_box', lambda name: (50, 0, 51, 1)):
            a = argparse.Namespace(outdir=tmp, tiles=['CELL.DAT'])
            with self.assertRaisesRegex(SystemExit, 'no charging station in the rebuilt cells'):
                build_ev.short_main(a, P, 'POINT010.DAT', own, [], coord, [self.station('NEW', 110)], {})

    def test_a_station_goes_into_the_file_of_its_nearest_neighbour(self):
        own = short_content([(b'HOME', (9, 0x800), *self.road, 100, 1900)], 9)
        over = short_content([(b'OVER', (32, 0x801), *self.road, 1900, 1900)], 32)
        lat, lon = build_ev.point_ll(*self.road, 0, 0)
        boxes = [(lon - 1, lat - 1, lon + 1, lat + 1)]
        coord = self.area_table([(9, (0xa6dc, 0xd75f, 0xa6dc, 0xd75f)), (32, (0xa6dc, 0xd75f, 0xa6dc, 0xd75f))], 6)
        P = build_ev.clarion_profile.load('finland')
        with tempfile.TemporaryDirectory() as tmp:
            a = argparse.Namespace(outdir=tmp, tiles=['CELL.DAT'])
            with mock.patch.object(build_ev.clarion_profile, 'cell_box', lambda name: boxes[0]):
                build_ev.short_main(a, P, 'POINT010.DAT', own, [ev_point.assemble(over, deflate)], coord,
                                    [self.station('NEAR-HOME', 110), self.station('NEAR-OVER', 1890)], {})
            names = {f: [ev_point.parse_station(r)['name'] for r in ev_point.Stations(Path(tmp, f).read_bytes()).names]
                     for f in ('POINT010.DAT', 'POINT033.DAT')}
        self.assertEqual(names, {'POINT010.DAT': [b'NEAR-HOME'], 'POINT033.DAT': [b'NEAR-OVER']})


def fat32(path, mib=4):
    """An empty FAT32 volume in an MBR partition, with a REFER002 folder: enough of a card for
    fatedit and drstr_refresh."""
    sectors, start, res, spf = mib * 2048, 64, 32, 64
    img = bytearray((start + sectors) * 512)
    img[446:462] = struct.pack('<8sII', b'\0\0\0\0\x0c\0\0\0', start, sectors)
    img[510:512] = b'\x55\xaa'
    b = bytearray(512)
    b[0:3], b[3:11] = b'\xeb\x58\x90', b'MSDOS5.0'
    struct.pack_into('<HBHB', b, 11, 512, 1, res, 2)
    struct.pack_into('<I', b, 32, sectors)
    struct.pack_into('<IHHIHH', b, 36, spf, 0, 0, 2, 1, 6)
    b[82:90], b[510:512] = b'FAT32   ', b'\x55\xaa'
    base = start * 512
    img[base:base + 512] = b
    fat = bytearray(spf * 512)
    struct.pack_into('<4I', fat, 0, 0x0ffffff8, 0x0fffffff, 0x0fffffff, 0x0fffffff)     # root at 2, REFER002 at 3
    for k in (0, 1):
        o = base + (res + k * spf) * 512
        img[o:o + len(fat)] = fat
    data = base + (res + 2 * spf) * 512
    img[data:data + 32] = struct.pack('<11sB8xHHHHI', b'REFER002   ', 0x10, 0, 0, 0, 3, 0)
    img[data + 512:data + 512 + 64] = (struct.pack('<11sB8xHHHHI', b'.          ', 0x10, 0, 0, 0, 3, 0)
                                       + struct.pack('<11sB8xHHHHI', b'..         ', 0x10, 0, 0, 0, 0, 0))
    Path(path).write_bytes(img)


def drstr(rows):
    """A DRSTR001.DAT with the root and REFER002, whose rows are (name, size)."""
    recs = [('/', 0, 0, [('REFER002', 1, sum(sz for _n, sz in rows))]), ('REFER002', 1, 0, [(n, 0, sz) for n, sz in rows])]
    head, body = b'', b''
    for name, own, parent, kids in recs:
        head += struct.pack('<20sHHH', name.encode().ljust(20, b'\0'), own, parent, len(kids)) + b'\0' * 10
        head += struct.pack('<I', 0x28 * len(recs) + len(body))
        body += b''.join(drstr_add.child_bytes(n, t, sz) for n, t, sz in kids)
    return head + body


class TestOnACard(unittest.TestCase):
    def test_a_countrys_first_file_goes_on_the_card_with_its_index_row(self):
        new = ev_point.assemble(content(STATIONS), deflate)
        first = ev_point.assemble(content(STATIONS[:1], area=1), deflate)
        with tempfile.TemporaryDirectory() as tmp:
            img = os.path.join(tmp, 'card.img')
            fat32(img)
            ed = fatedit.Editor(img)
            ed.write('REFER002', 'POINT002.DAT', first)
            ed.write('REFER002', 'POINT031.DAT', first)
            ed.write('', 'DRSTR001.DAT', drstr([('POINT002.DAT', len(first)), ('POINT031.DAT', len(first))]))
            ed.close()
            # what the card step does with the ev step's card.json
            ed = fatedit.Editor(img)
            ed.write('REFER002', 'POINT021.DAT', new)
            ed.close()
            drstr_refresh.refresh(img, {('REFER002', 'POINT021.DAT'): len(new)})
            with fatread.Fat32(img) as fs:
                self.assertEqual(fs.read('/REFER002/POINT021.DAT'), new)
                self.assertEqual(fs.read('/REFER002/POINT002.DAT'), first)
                index = fs.read('/DRSTR001.DAT')
        recs = drstr_add.dir_records(index)
        self.assertEqual(drstr_add.children(index, recs[1]),
                         [('POINT002.DAT', 0, len(first)), ('POINT021.DAT', 0, len(new)), ('POINT031.DAT', 0, len(first))])
        self.assertEqual(drstr_add.children(index, recs[0]), [('REFER002', 1, 2 * len(first) + len(new))])
        self.assertEqual([ev_point.parse_station(r)['name'] for r in ev_point.Stations(new).names], [b'', b'QWELLO', b'RYNEK'])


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
