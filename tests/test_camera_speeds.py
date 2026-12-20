# SPDX-License-Identifier: GPL-3.0-or-later
"""camera_write.load_cameras: a camera without a speed takes its road's."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import camera_write


def way(i, hw, pts, maxspeed=None):
    return dict(id=i, hw=hw, nodes=pts, maxspeed=maxspeed, name='W%d' % i)


class TestSpeeds(unittest.TestCase):
    ROADS = [way(1, 'primary', [(17.000, 51.000), (17.010, 51.000)], '70'),
             way(2, 'residential', [(17.000, 51.002), (17.010, 51.002)]),
             way(3, 'motorway', [(19.000, 52.000), (19.300, 52.000)], '140'),      # one long way across many cells
             way(4, 'tertiary', [(21.000, 50.000), (21.001, 50.000)], '40')]

    def load(self, cams):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'cameras.json')
            with open(path, 'w') as f:
                json.dump(cams, f)
            return camera_write.load_cameras(path, self.ROADS)

    def cam(self, i, lon, lat, speed=None):
        return dict(id='n%d' % i, lon=lon, lat=lat, speed_limit_kmh=speed)

    def test_the_nearest_road_gives_the_speed(self):
        cams, filled = self.load([self.cam(1, 17.005, 51.0002), self.cam(2, 17.005, 51.0019),
                                  self.cam(3, 19.150, 52.0001), self.cam(4, 17.005, 51.0002, speed=30)])
        self.assertEqual([c['speed_limit_kmh'] for c in cams][:1] + [cams[2]['speed_limit_kmh'], cams[3]['speed_limit_kmh']],
                         [70, 140, 30])
        self.assertEqual({k: (v['way'], v['source']) for k, v in filled.items()},
                         {'n1': (1, 'posted'), 'n2': (2, 'class default'), 'n3': (3, 'posted')})
        self.assertNotIn('n4', filled, 'a tagged speed stays')

    def test_same_road_as_a_scan_of_every_way(self):
        """The cell index picks the way a scan of all the roads picks, wherever a camera within
        a kilometre of a road stands."""
        for k in range(40):
            lon, lat = 17.0 + 0.00031 * k, 50.9985 + 0.00017 * k
            (c,), filled = self.load([self.cam(k, lon, lat)])
            want, _d = camera_write.nearest_road(self.ROADS, lon, lat)
            assert want is not None
            self.assertEqual(filled[c['id']]['way'], want['id'], (lon, lat))

    def test_a_camera_far_from_every_road_still_gets_one(self):
        (c,), filled = self.load([self.cam(9, 20.0, 51.0)])
        want, _d = camera_write.nearest_road(self.ROADS, 20.0, 51.0)
        assert want is not None
        self.assertEqual(filled['n9']['way'], want['id'])
        self.assertIsNotNone(c['speed_limit_kmh'])


if __name__ == '__main__':
    unittest.main()
