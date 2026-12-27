#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The osm and ryhti address readers, on synthetic rows."""
import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from shapely.geometry import MultiPolygon, Polygon, box

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools' / 'addr'))
import addr_sources  # noqa: E402

BOX = (62.1, 62.5, 25.0, 26.0)
HEADER = 'address_key building_key street street_swe number number2 letter letter2 postcode town municipality lat lon'.split()


class TestHousenumber(unittest.TestCase):
    def test_splits(self):
        s = addr_sources.split_housenumber
        self.assertEqual(s('12'), ('12', ''))
        self.assertEqual(s('12a'), ('12', 'A'))
        self.assertEqual(s('12 A'), ('12', 'A'))
        self.assertEqual(s('12-14'), ('12', ''))
        self.assertEqual(s('12b-d'), ('12', 'B'))
        self.assertEqual(s('3 ä'), ('3', 'Ä'))

    def test_no_number(self):
        for v in ('', None, 'A', 'n/a'):
            self.assertIsNone(addr_sources.split_housenumber(v))


class TestOsmRow(unittest.TestCase):
    def test_row(self):
        r = addr_sources._osm_row({'addr:street': 'Kauppakatu', 'addr:housenumber': '12 a',
                                   'addr:postcode': '40100', 'addr:city': 'Jyväskylä'}, 62.24, 25.75, BOX)
        self.assertEqual(r, dict(street='Kauppakatu', dative='', svf='', num='12', letter='A', post=40100,
                                 lat=62.24, lon=25.75, town='Jyväskylä'))

    def test_missing_postcode_is_zero(self):
        r = addr_sources._osm_row({'addr:street': 'X', 'addr:housenumber': '1'}, 62.2, 25.5, BOX)
        self.assertEqual((r['post'], r['town']), (0, ''))

    def test_place_is_the_street_of_an_address_with_none(self):
        t = {'addr:place': 'Wola', 'addr:housenumber': '7'}
        self.assertIsNone(addr_sources._osm_row(t, 62.2, 25.5, BOX))
        r = addr_sources._osm_row(t, 62.2, 25.5, BOX, places=True)
        assert r is not None
        self.assertEqual((r['street'], r.get('town'), r['num']), ('Wola', 'Wola', '7'))
        r = addr_sources._osm_row(dict(t, **{'addr:street': 'Polna', 'addr:city': 'Lipa'}), 62.2, 25.5, BOX, places=True)
        assert r is not None
        self.assertEqual((r['street'], r.get('town')), ('Polna', 'Lipa'))

    def test_skips(self):
        t = {'addr:street': 'X', 'addr:housenumber': '1'}
        self.assertIsNone(addr_sources._osm_row({'addr:housenumber': '1'}, 62.2, 25.5, BOX))
        self.assertIsNone(addr_sources._osm_row({'addr:street': 'X', 'addr:housenumber': 'B'}, 62.2, 25.5, BOX))
        self.assertIsNone(addr_sources._osm_row(t, 61.0, 25.5, BOX))


class TestMunicipalityLookup(unittest.TestCase):
    def test_a_neighbours_municipality_gives_no_name(self):
        # Sweden's Bergs kommun reaches Norway's extract and took the card's Norwegian row BERG
        home, over = box(17, 69, 18, 70), box(13, 62, 14, 63)
        lookup = addr_sources.MunicipalityLookup(
            [('5421', home), ('2326', over)],
            {'5421': ['Senja'], '2326': ['Bergs kommun'], '2305': ['Bräcke kommun'], '1818': ['Herøy'], '5401': ['Tromsø']})
        lookup.at_home(box(4, 57, 31, 71).difference(box(11, 61, 15, 64)), {'5421', '5401'})
        self.assertEqual(sorted(lookup.names), ['5401', '5421'],
                         'gone: a boundary over the border, and one with no boundary that no address names')

    def test_islands_holes_shared_edges_and_outside_points(self):
        main = Polygon([(0, 0), (4, 0), (4, 4), (0, 4)], holes=[[(1, 1), (2, 1), (2, 2), (1, 2)]])
        a = MultiPolygon([main, box(6, 6, 7, 7)])
        b = box(4, 0, 5, 3)
        lookup = addr_sources.MunicipalityLookup([('001', a), ('Neighbor', b)])
        self.assertEqual(lookup.lookup([0.5, 1.5, 6.5, 2, 2, 9], [0.5, 1.5, 6.5, 4, 4.5, 9]),
                         ['001', '', '001', 'Neighbor', 'Neighbor', ''])
        self.assertEqual(addr_sources.MunicipalityLookup([]).lookup([0], [0]), [''])


@unittest.skipUnless(subprocess.run(['which', 'osmium'], capture_output=True).returncode == 0,
                     'osmium command line tool not installed')
class TestOsmFile(unittest.TestCase):
    def test_node_and_building_way(self):
        xml = '''<?xml version="1.0"?>
<osm version="0.6">
 <node id="1" lat="62.20" lon="25.50"><tag k="addr:street" v="Testitie"/><tag k="addr:housenumber" v="5b"/><tag k="addr:postcode" v="40100"/></node>
 <node id="2" lat="62.30" lon="25.60"/><node id="3" lat="62.30" lon="25.62"/>
 <node id="4" lat="62.32" lon="25.62"/><node id="5" lat="62.32" lon="25.60"/>
 <node id="6" lat="62.40" lon="25.60"><tag k="addr:street" v="Pois"/><tag k="addr:housenumber" v="1"/></node>
 <node id="7" lat="62.15" lon="25.45"/><node id="8" lat="62.15" lon="25.55"/>
 <node id="9" lat="62.25" lon="25.55"/><node id="10" lat="62.25" lon="25.45"/>
 <way id="10"><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="5"/><nd ref="2"/>
  <tag k="building" v="yes"/><tag k="addr:street" v="Mallikuja"/><tag k="addr:housenumber" v="7"/></way>
 <way id="11"><nd ref="7"/><nd ref="8"/><nd ref="9"/></way>
 <way id="12"><nd ref="9"/><nd ref="10"/><nd ref="7"/></way>
 <relation id="1"><member type="way" ref="11" role="outer"/><member type="way" ref="12" role="outer"/>
  <tag k="type" v="boundary"/><tag k="boundary" v="administrative"/><tag k="admin_level" v="8"/>
  <tag k="ref" v="179"/><tag k="name" v="Jyväskylä"/></relation>
 <relation id="2"><member type="way" ref="10" role="outer"/>
  <tag k="type" v="multipolygon"/><tag k="boundary" v="administrative"/><tag k="admin_level" v="8"/>
  <tag k="name" v="Testkunta"/><tag k="name:sv" v="Testkommun"/></relation>
</osm>'''
        with tempfile.TemporaryDirectory() as d:
            src, out = os.path.join(d, 'a.osm'), os.path.join(d, 'a.osm.pbf')
            Path(src).write_text(xml)
            subprocess.run(['osmium', 'cat', src, '-o', out], check=True, capture_output=True)
            rows = list(addr_sources.osm_addresses(out, (62.0, 62.35, 25.0, 26.0)))
            municipalities = addr_sources.osm_municipalities(out)
        by = {r['street']: r for r in rows}
        self.assertEqual(sorted(by), ['Mallikuja', 'Testitie'])
        self.assertEqual((by['Testitie']['num'], by['Testitie']['letter'], by['Testitie']['post']), ('5', 'B', 40100))
        self.assertEqual((by['Testitie']['svf'], by['Mallikuja']['svf']), ('179', 'Testkunta'))
        self.assertEqual(municipalities.names, {'179': ['Jyväskylä'], 'Testkunta': ['Testkunta', 'Testkommun']})
        self.assertAlmostEqual(by['Mallikuja']['lat'], 62.30, places=1)
        self.assertAlmostEqual(by['Mallikuja']['lon'], 25.61, places=2)


class TestRyhti(unittest.TestCase):
    def rows(self, **kw):
        base = [
            ['k1', 'b1', 'Kauppakatu', '', '12', '', 'a', '', '40100', 'JYVÄSKYLÄ', '179', '62.24', '25.75'],
            ['k2', 'b2', 'Isokuja', 'Stora gränden', '3', '5', '', '', '41800', 'KORPILAHTI', '179', '62.00', '25.50'],
            ['k3', 'b3', '', '', '', '', '', '', '40100', 'JYVÄSKYLÄ', '179', '62.24', '25.75'],
            ['k4', 'b4', 'Muurametie', '', '9', '', '', '', '40950', 'MUURAME', '931', '62.13', '25.67'],
        ]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'r.csv')
            with open(p, 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow(HEADER)
                w.writerows(base)
            return list(addr_sources.ryhti_addresses(p, **kw))

    def test_rows(self):
        r = self.rows(box=BOX)
        self.assertEqual([x['street'] for x in r], ['Kauppakatu', 'Muurametie'])
        self.assertEqual(r[0], dict(street='Kauppakatu', dative='', svf='179', num='12', letter='A', post=40100,
                                    lat=62.24, lon=25.75, town='JYVÄSKYLÄ', street_swe=''))

    def test_box_and_municipalities(self):
        self.assertEqual([x['street'] for x in self.rows(box=(62.2, 62.3, 25.0, 26.0))], ['Kauppakatu'])
        self.assertEqual([x['street'] for x in self.rows(municipalities={'931'})], ['Muurametie'])


class TestDispatch(unittest.TestCase):
    def test_addr_csv_follows_source(self):
        for addr in ({'format': 'ryhti'}, {'source': 'register', 'register': 'ryhti'},
                     {'source': 'register', 'register': 'kartverket'}, {'source': 'register', 'register': 'dar'}):
            with self.subTest(addr=addr):
                self.check(addr)

    def check(self, addr):
        import addr_csv
        with tempfile.TemporaryDirectory() as d:
            csvp = os.path.join(d, 'r.csv')
            with open(csvp, 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f)
                w.writerow(HEADER)
                w.writerow(['k1', 'b1', 'Kauppakatu', '', '12', '', 'a', '', '40100', 'JYVÄSKYLÄ', '179', '62.24', '25.75'])
            cfg = os.path.join(d, 'c.json')
            Path(cfg).write_text(json.dumps({'addr': dict(addr, box=list(BOX)),
                                             'data': {'addresses': csvp}}))
            old = os.environ.get('O2C_CONFIG')
            os.environ['O2C_CONFIG'] = cfg
            try:
                self.assertEqual([r['num'] for r in addr_csv.addresses()], ['12'])
                self.assertEqual(addr_csv.towns(), {40100: 'JYVÄSKYLÄ'})
            finally:
                if old is None:
                    del os.environ['O2C_CONFIG']
                else:
                    os.environ['O2C_CONFIG'] = old


class TestSource(unittest.TestCase):
    def test_new_keys(self):
        src = addr_sources.source
        self.assertEqual(src({'source': 'osm'}), ('osm', None))
        self.assertEqual(src({'source': 'register', 'register': 'ryhti'}), ('register', 'ryhti'))
        self.assertEqual(src({'source': 'register', 'register': 'stadfangaskra'}), ('register', 'stadfangaskra'))
        self.assertEqual(src({'source': 'register', 'register': 'kartverket'}), ('register', 'kartverket'))
        self.assertEqual(src({'source': 'register', 'register': 'dar'}), ('register', 'dar'))

    def test_old_format_key_still_reads(self):
        src = addr_sources.source
        self.assertEqual(src({'format': 'osm'}), ('osm', None))
        self.assertEqual(src({'format': 'ryhti'}), ('register', 'ryhti'))
        self.assertEqual(src({'format': 'stadfangaskra'}), ('register', 'stadfangaskra'))
        self.assertEqual(src({}, default='stadfangaskra'), ('register', 'stadfangaskra'))
        self.assertEqual(addr_sources.layout({'source': 'osm'}), 'osm')
        self.assertEqual(addr_sources.layout({'format': 'ryhti'}), 'ryhti')

    def test_refuses_what_it_cannot_read(self):
        src = addr_sources.source
        for cfg in ({}, {'source': 'register'}, {'source': 'register', 'register': 'dvv'}, {'source': 'csv'},
                    {'format': 'dvv'}, {'source': 'osm', 'format': 'osm'}):
            with self.assertRaises(SystemExit, msg=cfg):
                src(cfg)


class TestProfiles(unittest.TestCase):
    def raw(self, name):
        import tomllib
        return tomllib.loads((ROOT / name).read_text(encoding='utf-8'))

    def test_finland_reads_the_ryhti_register(self):
        raw = self.raw('profiles/finland.toml')
        self.assertEqual(addr_sources.source(raw['addr']), ('register', 'ryhti'))
        self.assertTrue(raw['data']['addresses'].startswith('build/'))
        self.assertNotIn('municipality', raw['addr'])
        # both areas place addresses by the factory street file
        self.assertNotIn('municipality', raw['areas']['jyvaskyla'])
        self.assertNotIn('municipality', raw['areas']['finland'])
        local = self.raw('examples/finland.local.toml')
        self.assertEqual(addr_sources.source(local['addr']), ('osm', None))

    def test_norway_and_denmark_read_their_registers(self):
        for name, reg in (('norway', 'kartverket'), ('denmark', 'dar')):
            raw = self.raw('profiles/%s.toml' % name)
            self.assertEqual(addr_sources.source(raw['addr']), ('register', reg))
            self.assertTrue(raw['data']['addresses'].startswith('build/'))
            self.assertNotIn('municipality', raw['areas'][name])

    def test_iceland_reads_as_before(self):
        # same register as the old format = "stadfangaskra", so the same rows
        raw = self.raw('profiles/iceland.toml')
        self.assertEqual(addr_sources.source(raw['addr']), ('register', 'stadfangaskra'))
        self.assertEqual(addr_sources.layout(raw['addr']), 'stadfangaskra')


if __name__ == '__main__':
    unittest.main()
