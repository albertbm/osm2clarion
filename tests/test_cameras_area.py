# SPDX-License-Identifier: GPL-3.0-or-later
"""camera_write.write_cameras_area: cameras on the tiles of a QY7 card (x08-02)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import camera_write
import clarion_bg as cb
import clarion_format
import clarion_tile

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


if __name__ == '__main__':
    unittest.main()
