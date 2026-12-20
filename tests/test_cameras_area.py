# SPDX-License-Identifier: GPL-3.0-or-later
"""camera_write.write_cameras_area: cameras on the tiles of a QY7 card (x08-02)."""
import os
import sys
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build
import camera_write
import clarion_bg as cb
import clarion_format
import clarion_profile
import clarion_tile
import extract_cameras

try:
    import bg_osm
    from test_bg_osm import record, tile
except (ImportError, unittest.SkipTest):
    raise unittest.SkipTest('needs shapely')


class TestArea(unittest.TestCase):
    def setUp(self):
        self.fmt = clarion_format.X08_02
        self.geo = cb.parcel_geo(1, 76, 941, 3, 4)

    def cam(self, i, fx, fy, speed=50, bearing=90.0):
        lon0, lat0, w, h = self.geo
        return dict(id='n%d' % i, lon=lon0 + fx * w, lat=lat0 + fy * h, speed_limit_kmh=speed, direction_bearing_deg=bearing)

    def run_on(self, plain, cams):
        with tempfile.TemporaryDirectory() as d:
            src, out = os.path.join(d, 'in'), os.path.join(d, 'out')
            os.makedirs(src)
            Path(src, 'B4CR03A.DAT').write_bytes(tile({(3, 4): plain, (3, 5): record({})}))
            report, missing = camera_write.write_cameras_area(cams, src, out, self.fmt)
            written = Path(out, 'B4CR03A.DAT').read_bytes() if os.path.exists(os.path.join(out, 'B4CR03A.DAT')) else None
        return report, missing, written

    def points(self, written):
        got = {}
        for _level, geo, plain, _store in bg_osm.tile_parcels(clarion_tile.read_tile(written), self.fmt):
            rec = cb.parse_record(plain)
            sec = rec['sections'].get('points', b'')
            group = rec['layers'].get(25)
            got[geo[0]] = [(s['type'], s['pts'][0], sec[2 * s.get('idx', 0):2 * s.get('idx', 0) + 20] if s['type'] == camera_write.CAMERA else None)
                           for s in (group.get('shapes', []) if group else [])]
        return got

    def test_camera_lands_in_its_parcel_with_its_record(self):
        report, missing, written = self.run_on(record({}), [self.cam(1, 0.25, 0.5), self.cam(2, 5.0, 5.0)])
        self.assertEqual(missing, ['n2'], 'a camera outside the tiles is reported')
        self.assertEqual([(h['level'], h['x'], h['y']) for h in report['n1']], [(1, 512, 1024)])
        (west, pts), (_east, none) = sorted(self.points(written).items())
        self.assertAlmostEqual(west, self.geo[0])
        self.assertEqual(none, [], 'the parcel beside it is untouched')
        side = cb.camera_service_record(camera_write.direction_byte(90.0), camera_write.speed_code(50), 1)
        self.assertEqual(pts, [(camera_write.CAMERA, (512, 1024), side)])

    def test_layer_25_keeps_the_factory_order(self):
        """Points in order of the type's low byte: a place marker, the cameras, an icon."""
        rec = cb.parse_record(record({}))
        cb.add_point(rec, 0xc00c, 100, 100)
        cb.add_point(rec, cb.ICON, 300, 300, side=cb.emblem_entry(0x391))
        _report, _missing, written = self.run_on(cb.build_record(rec), [self.cam(1, 0.25, 0.5), self.cam(2, 0.5, 0.25, speed=90)])
        pts = min(self.points(written).items())[1]
        self.assertEqual([t & 0xff for t, _xy, _side in pts], [0x0c, 0x50, 0x50, 0xff])
        self.assertEqual([xy for _t, xy, _side in pts], [(100, 100), (512, 1024), (1024, 512), (300, 300)])

    def test_a_tile_without_a_camera_is_not_written(self):
        _report, missing, written = self.run_on(record({}), [self.cam(1, 5.0, 5.0)])
        self.assertEqual(missing, ['n1'])
        self.assertIsNone(written)


PROFILE = ('name = "demo"\ncountry = 246\nformat = "x08-02"\n[build]\nmode = "area"\n%s'
           '[source]\nosm = "x.osm.pbf"\n[areas.demo]\nrelations = [7]\ncells = ["B4CR03A", "B4CR03B"]\n'
           'bbox = [25.0, 61.0, 26.0, 62.0]\n[grid]\ncells = ["B4CR03A", "B4CR03B"]\n')


class TestStep(unittest.TestCase):
    """The area build's cameras step: its tiles, from the background step's every time."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        self.geo = cb.parcel_geo(1, 76, 941, 3, 4)
        lon0, lat0, w, h = self.geo
        self.cams = [dict(id='n1', lon=lon0 + 0.25 * w, lat=lat0 + 0.5 * h, speed_limit_kmh=50, direction_bearing_deg=90.0)]
        self.asked = []

    def plan(self, build_lines=''):
        (self.d / 'profiles').mkdir(exist_ok=True)
        p = self.d / 'profiles' / 'demo.toml'
        p.write_text(PROFILE % build_lines)
        P = clarion_profile.load(str(p))
        work = self.d / 'w'
        (work / 'MAPAL001').mkdir(parents=True, exist_ok=True)
        (work / 'roads.json').write_text('[]')
        (self.d / 'x.osm.pbf').write_bytes(b'')
        return dict(build.area_steps(P, P.path, '/b.img', str(self.d / 'o.img'), str(work), 'demo', str(self.d / 'x.osm.pbf')))

    def background(self):
        """What the background step leaves: a tile with a parcel for the camera, one without."""
        bg = self.d / 'w' / 'bg'
        bg.mkdir(parents=True, exist_ok=True)
        (bg / 'B4CR03A.DAT').write_bytes(tile({(3, 4): record({})}))
        (bg / 'B4CR03B.DAT').write_bytes(tile({(3, 5): record({})}))      # no camera falls in it
        return {n: (bg / n).read_bytes() for n in ('B4CR03A.DAT', 'B4CR03B.DAT')}

    def step(self, plan):
        def run(*args, **kw):
            self.asked.append(args)
            Path(args[2]).write_text(json.dumps(self.cams))       # extract_cameras.py PBF OUT ...
        with mock.patch.object(build, 'run', run), mock.patch('builtins.print'), \
                mock.patch.object(camera_write, 'load_cameras', lambda path, roads, unit='km/h': (json.load(open(path)), {})):
            plan['cameras']()
        out = self.d / 'w' / 'cam'        # of which the icons step makes the finished tiles
        return {n: (out / n).read_bytes() for n in ('B4CR03A.DAT', 'B4CR03B.DAT')}

    def cameras_in(self, data):
        n = 0
        for _level, _geo, plain, _store in bg_osm.tile_parcels(clarion_tile.read_tile(data), clarion_format.X08_02):
            group = cb.parse_record(plain)['layers'].get(25)
            n += sum(1 for s in (group.get('shapes', []) if group else []) if s['type'] == camera_write.CAMERA)
        return n

    def test_a_second_run_does_not_add_the_cameras_again(self):
        plan = self.plan('cameras = true\n')
        bg = self.background()
        once = self.step(plan)
        self.assertEqual(self.cameras_in(once['B4CR03A.DAT']), 1)
        self.assertEqual(once['B4CR03B.DAT'], bg['B4CR03B.DAT'], 'a tile without a camera is the background step\'s')
        self.assertEqual(self.step(plan), once)
        self.assertEqual(self.background(), bg, 'the background step\'s files are only read')

    def test_turned_off_and_resumed_the_cameras_are_gone(self):
        bg = self.background()
        self.step(self.plan('cameras = true\n'))
        self.assertEqual(self.step(self.plan()), bg)
        self.assertEqual(self.asked.count(self.asked[0]), 1, 'nothing is read from OSM with the option off')

    def test_the_cameras_are_asked_for_inside_the_boundary(self):
        self.background()
        self.step(self.plan('cameras = true\n'))
        args = self.asked[0]
        self.assertEqual(args[args.index('--relations') + 1], '7')

    def test_without_the_background_steps_tiles_it_says_so(self):
        plan = self.plan('cameras = true\n')
        with self.assertRaisesRegex(SystemExit, 'background step'):
            plan['cameras']()


class TestInside(unittest.TestCase):
    def test_cameras_beyond_the_boundary_are_left_out(self):
        import shapely
        region = shapely.Polygon([(0, 0), (2, 0), (0, 2)])      # a border cutting the bounding box in two
        cams = [dict(id='in', lon=0.5, lat=0.5), dict(id='out', lon=1.5, lat=1.5), dict(id='far', lon=5, lat=5)]
        kept, outside = extract_cameras.inside(cams, region)
        self.assertEqual(([c['id'] for c in kept], outside), (['in'], 2))


if __name__ == '__main__':
    unittest.main()
