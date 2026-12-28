# SPDX-License-Identifier: GPL-3.0-or-later
"""The speed assumed on a road with no posted limit: by country, zone and surface.

    python3 -m unittest tests.test_assumed_speeds -v
"""
import contextlib, io, json, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import assumed_speeds, camera_write, clarion_profile, fa_encode, osm_roads, rd_build, rd_encode

try:
    import osmium, shapely
except ImportError:
    osmium = shapely = None

TABLE = dict(town=50, paved=90, unpaved=80, untagged_unpaved=['tertiary'])
CELL = 'B60R080R'


def extract(path, ways, landuse=()):
    """An .osm file. ways: (id, tags, [(lon, lat)]); landuse: closed rings."""
    nodes, body = [], []
    ways = list(ways) + [(900 + i, {'landuse': 'residential'}, r) for i, r in enumerate(landuse)]
    for wid, tags, pts in ways:
        refs = []
        for p in pts:
            if p not in nodes: nodes.append(p)
            refs.append(nodes.index(p) + 1)
        body.append('<way id="%d">%s%s</way>' % (wid, ''.join('<nd ref="%d"/>' % r for r in refs),
                    ''.join('<tag k="%s" v="%s"/>' % kv for kv in tags.items())))
    head = ''.join('<node id="%d" lon="%.6f" lat="%.6f"/>' % (i + 1, *p) for i, p in enumerate(nodes))
    Path(path).write_text('<?xml version="1.0"?>\n<osm version="0.6">%s%s</osm>' % (head, ''.join(body)))


def line(lat, lon=-21.0):
    return [(lon, lat), (lon + 0.004, lat)]


def streets(lat, n, first=100):
    """n residential streets, 100 m or so north of a road at `lat`."""
    return [(first + i, {'highway': 'residential'}, line(lat + 0.001 + 0.0001 * i)) for i in range(n)]


ROADS = [
    (1, {'highway': 'secondary', 'surface': 'asphalt'}, line(64.00)),
    (2, {'highway': 'secondary', 'surface': 'gravel'}, line(64.02)),
    (3, {'highway': 'tertiary'}, line(64.04)),
    (4, {'highway': 'primary'}, line(64.06)),
    (5, {'highway': 'primary', 'surface': 'asphalt'}, line(64.08)),             # four streets: town
    (6, {'highway': 'primary', 'surface': 'asphalt'}, line(64.10)),             # three: not
    (7, {'highway': 'trunk'}, line(64.12)),                                     # in a landuse polygon
    (8, {'highway': 'secondary', 'maxspeed:type': 'IS:urban'}, line(64.14)),
    (9, {'highway': 'secondary', 'source:maxspeed': 'IS:rural', 'surface': 'gravel'}, line(64.16)),
    (10, {'highway': 'trunk', 'maxspeed': '70'}, line(64.18)),
    (11, {'highway': 'residential'}, line(64.20)),
    (12, {'highway': 'primary_link'}, line(64.22)),
    (13, {'highway': 'unclassified', 'zone:maxspeed': 'IS:zone30'}, line(64.24)),
]
WAYS = ROADS + streets(64.08, 4, 100) + streets(64.10, 3, 200) + streets(64.16, 6, 300)
LANDUSE = [[(-21.01, 64.115), (-20.99, 64.115), (-20.99, 64.125), (-21.01, 64.125), (-21.01, 64.115)]]
ASSUMED = {1: 90, 2: 80, 3: 80, 4: 90, 5: 50, 6: 90, 7: 50, 8: 50, 9: 80, 13: 30}


def road_set(pbf, *extra):
    """osm_roads.py's output for the extract, as bytes."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d, 'roads.json')
        with contextlib.redirect_stdout(io.StringIO()):
            osm_roads.main([str(pbf), str(out), '--public', *extra])
        return out.read_bytes()


def profile(path, table='', country=352):
    Path(path).write_text('name = "t"\ncountry = %d\n[roads]\nsimplify_metres = 0\n%s' % (country, table))
    return str(path)


def toml(**over):
    t = dict(TABLE, **over)
    return '[roads.assumed_speeds]\n' + ''.join('%s = %s\n' % (k, json.dumps(v)) for k, v in t.items())


@unittest.skipUnless(osmium and shapely, 'needs osmium and shapely')
class TestRoadSet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.pbf = Path(cls.tmp.name, 'a.osm')
        extract(cls.pbf, WAYS, LANDUSE)
        cls.prof = profile(Path(cls.tmp.name, 'is.toml'), toml())

    def ways(self, *extra):
        return {w['id']: w for w in json.loads(road_set(self.pbf, *extra))}

    def test_town_surface_and_zone(self):
        got = self.ways('--profile', self.prof)
        self.assertEqual({i: w['assumed'] for i, w in got.items() if 'assumed' in w}, ASSUMED)

    def test_a_posted_speed_wins(self):
        w = self.ways('--profile', self.prof)[10]
        self.assertNotIn('assumed', w)
        self.assertEqual(rd_encode.speed_of(w['hw'], w['maxspeed'], assumed=50), 70)

    def test_a_profile_without_the_table_changes_nothing(self):
        bare = profile(Path(self.tmp.name, 'bare.toml'))
        self.assertEqual(road_set(self.pbf, '--profile', bare), road_set(self.pbf))
        self.assertNotIn(b'assumed', road_set(self.pbf))

    def test_each_country_takes_its_own_speeds(self):
        other = profile(Path(self.tmp.name, 'other.toml'), toml(town=40, paved=100, unpaved=60), 578)
        a = self.ways('--profile', self.prof, '--country', '352')
        b = self.ways('--profile', other, '--country', '578')
        self.assertEqual([(w[1]['assumed'], w[2]['assumed'], w[5]['assumed']) for w in (a, b)],
                         [(90, 80, 50), (100, 60, 40)])

    def test_class_overrides(self):
        table = dict(TABLE, **{'class': {'residential': 25, 'primary': {'paved': 70}}})
        got = assumed_speeds.speeds(str(self.pbf), table, {4: 'primary', 5: 'primary', 11: 'residential'})
        self.assertEqual(got, {4: 70, 5: 50, 11: 25})

    def test_the_class_comes_from_the_road_set(self):
        """A way the road set downgraded (--all-drivable) keeps its new class's speed."""
        ways = [dict(id=1, hw='service_minor', maxspeed=None)]
        self.assertEqual(assumed_speeds.assign(str(self.pbf), ways, TABLE), 0)


class TestLinks(unittest.TestCase):
    """rd_build reads the assumed speed for time and never for the sign."""
    PTS = [(-21.9000, 64.1270), (-21.8990, 64.1270), (-21.8980, 64.1270)]

    def way(self, **kw):
        return dict(dict(id=1, hw='secondary', name='A', ref=None, maxspeed=None, dir=0, nodes=self.PTS), **kw)

    def record(self, way, level=1):
        speeds, real = [], rd_encode.build_record_edges
        def spy(*a, **kw):
            speeds.extend(kw['speeds'])
            return real(*a, **kw)
        was = rd_build.COUNTRY
        rd_build.COUNTRY, rd_encode.build_record_edges = 352, spy
        try: recs = rd_build.encode_parcels(rd_build.build_graphs([way], CELL, level, True), level)
        finally: rd_build.COUNTRY, rd_encode.build_record_edges = was, real
        (rec,) = recs.values()
        if level != 1: return speeds, None
        _, _, shapes = fa_encode.parse_record(rec[2])
        return speeds, [fa_encode.limit_of(v) for s in shapes for v in s['styles']]

    def test_time_uses_it_and_the_sign_does_not(self):
        self.assertEqual(self.record(self.way(assumed=80)), ([rd_encode.travel_kmh('secondary', '80')], [None]))
        self.assertEqual(self.record(self.way()), ([rd_encode.travel_kmh('secondary')], [None]))
        self.assertEqual(self.record(self.way(maxspeed='30', assumed=80))[1], [30])

    def test_an_avoided_road_is_slow_at_both_levels_and_keeps_its_sign(self):
        way = self.way(maxspeed='80', avoid=True)
        self.assertEqual(self.record(way), ([30], [80]))
        self.assertEqual(self.record(way, 2)[0], [30])

    def test_an_avoided_way_does_not_join_another(self):
        a = self.way(nodes=self.PTS[:2], maxspeed='80', avoid=True)
        b = self.way(id=2, nodes=self.PTS[1:], maxspeed='80')
        self.assertEqual(len(rd_build.join_ways([a, b])), 2)
        self.assertEqual(len(rd_build.join_ways([a, dict(b, avoid=True)])), 1)

    def test_ways_of_different_assumed_speed_stay_apart(self):
        a = self.way(nodes=self.PTS[:2], assumed=80)
        b = self.way(id=2, nodes=self.PTS[1:], assumed=90)
        self.assertEqual(len(rd_build.join_ways([a, b])), 2)
        self.assertEqual(len(rd_build.join_ways([a, dict(b, assumed=80)])), 1)


@unittest.skipUnless(osmium and shapely, 'needs osmium and shapely')
class TestAvoid4wd(unittest.TestCase):
    ROADS = [(1, {'highway': 'primary', 'maxspeed': '80', '4wd_only': 'yes'}, line(64.00)),
             (2, {'highway': 'tertiary', '4wd_only': 'recommended'}, line(64.02)),
             (3, {'highway': 'tertiary', '4wd_only': 'no'}, line(64.04))]

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.pbf = Path(cls.tmp.name, 'a.osm')
        extract(cls.pbf, cls.ROADS)
        cls.on = profile(Path(cls.tmp.name, 'on.toml'), 'avoid_4wd_roads = true\n')
        cls.off = profile(Path(cls.tmp.name, 'off.toml'), 'avoid_4wd_roads = false\n')

    def marked(self, *extra):
        return [w['id'] for w in json.loads(road_set(self.pbf, *extra)) if w.get('avoid')]

    def test_marks_the_tagged_ways_without_a_speed_table(self):
        self.assertEqual(self.marked('--profile', self.on), [1, 2])
        both = profile(Path(self.tmp.name, 'both.toml'), 'avoid_4wd_roads = true\n' + toml())
        self.assertEqual(self.marked('--profile', both), [1, 2])

    def test_off_changes_nothing(self):
        self.assertEqual(road_set(self.pbf, '--profile', self.off), road_set(self.pbf))

    def test_each_country_follows_its_own_flag(self):
        self.assertEqual((self.marked('--profile', self.on, '--country', '352'),
                          self.marked('--profile', self.off, '--country', '578')), ([1, 2], []))

    def test_time_is_slow_and_never_faster(self):
        kmh = rd_encode.travel_kmh
        self.assertEqual(kmh('primary', '80', avoid=True), rd_encode.AVOID_KMH)
        self.assertEqual(kmh('tertiary', None, assumed=80, avoid=True), 30)
        self.assertEqual(kmh('service_minor', None, avoid=True), kmh('service_minor'))
        self.assertEqual(kmh('primary', '80'), 80)
        self.assertEqual(rd_encode.speed_of('primary', '80'), 80)

    def test_the_flag_must_be_true_or_false(self):
        for bad in ('1', '"yes"'):
            path = profile(Path(self.tmp.name, 'bad.toml'), 'avoid_4wd_roads = %s\n' % bad)
            with self.assertRaisesRegex(SystemExit, 'true or false'):
                clarion_profile.load(path)


class TestCameras(unittest.TestCase):
    def test_a_camera_takes_the_assumed_speed(self):
        roads = [dict(id=1, hw='secondary', nodes=[(-21.0, 64.0), (-20.99, 64.0)], maxspeed=None, assumed=80)]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, 'cameras.json')
            path.write_text(json.dumps([dict(id='c', lon=-20.995, lat=64.0, speed_limit_kmh=None)]))
            (cam,), filled = camera_write.load_cameras(str(path), roads)
        self.assertEqual((cam['speed_limit_kmh'], filled['c']['source']), (80, 'assumed'))


class TestTable(unittest.TestCase):
    def test_iceland_has_one_and_others_none(self):
        got = {p.stem: bool(clarion_profile.load(str(p)).assumed_speeds) for p in (ROOT / 'profiles').glob('*.toml')}
        self.assertEqual({k for k, v in got.items() if v}, {'iceland'})

    def test_a_bad_table_is_refused(self):
        for bad, why in ((dict(town=50, paved=90), 'needs unpaved'),
                         (dict(TABLE, town='50'), 'town must be a whole number'),
                         (dict(TABLE, paved=0), 'paved must be'),
                         (dict(TABLE, gravel=80), 'has no key gravel'),
                         (dict(TABLE, untagged_unpaved='tertiary'), 'untagged_unpaved must be'),
                         (dict(TABLE, **{'class': {'motorwy': 90}}), 'no road class'),
                         (dict(TABLE, **{'class': {'primary': {'city': 40}}}), 'town, paved and unpaved only')):
            with self.assertRaisesRegex(SystemExit, why):
                assumed_speeds.check(bad)


if __name__ == '__main__':
    unittest.main()
