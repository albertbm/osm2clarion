# SPDX-License-Identifier: GPL-3.0-or-later
"""osm_cover: the address share of a small extract, the warning and the register lookup."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools', 'addr'))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import osm_cover
import addr_sources

try:
    import osmium
except ImportError:
    osmium = None

ADDR = {'addr:street': 'Testitie', 'addr:housenumber': '1'}


def write(path, houses):
    """houses: tag dicts, one closed building way each; plus a lone address node and a road."""
    with osmium.SimpleWriter(path) as w:
        n = 1
        for tags in houses:
            ids = []
            for dx, dy in ((0, 0), (0, 1), (1, 1), (1, 0)):
                w.add_node(osmium.osm.mutable.Node(id=n, location=(25.0 + dx * 1e-4 * n, 62.0 + dy * 1e-4)))
                ids.append(n)
                n += 1
            w.add_way(osmium.osm.mutable.Way(id=n, nodes=ids + ids[:1], tags=tags))
            n += 1
        w.add_node(osmium.osm.mutable.Node(id=n, location=(25.5, 62.5), tags={'entrance': 'yes', **ADDR}))


@unittest.skipIf(osmium is None, 'pyosmium not installed')
class TestCount(unittest.TestCase):
    def count(self, houses):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'a.osm.pbf')
            write(p, houses)
            return osm_cover.count(p)

    def test_counts_buildings_and_addressed_ones(self):
        c = self.count([{'building': 'yes', **ADDR}, {'building': 'house'}, {'building': 'yes', 'addr:housenumber': '3'},
                        {'building': 'no'}, {'highway': 'service', **ADDR}])
        # three buildings; the first way and the entrance node have both tags; the highway way does not count
        self.assertEqual((c.buildings, c.addressed), (3, 2))

    def test_share_is_capped_at_one(self):
        self.assertEqual(osm_cover.share(osm_cover.Cover(1, 4)), 1.0)
        self.assertEqual(osm_cover.share(osm_cover.Cover(0, 0)), 0.0)


class TestReport(unittest.TestCase):
    def test_low_share_warns(self):
        pct, warn = osm_cover.report(osm_cover.Cover(100, 19))
        self.assertEqual(pct, '19 %')
        self.assertIn('register', warn)

    def test_enough_does_not_warn(self):
        self.assertEqual(osm_cover.report(osm_cover.Cover(100, 20)), ('20 %', None))

    def test_empty_extract_says_so(self):
        self.assertIn('no buildings', osm_cover.report(osm_cover.Cover(0, 0))[1])


class TestRegisters(unittest.TestCase):
    def test_iceland_is_registered_and_names_a_known_reader(self):
        reader, text, licence = osm_cover.register_for('is')
        self.assertEqual(reader, 'stadfangaskra')
        self.assertIn(reader, addr_sources.REGISTERS)

    def test_every_register_has_a_reader_build_knows(self):
        for k, (reader, _, _) in osm_cover.REGISTERS.items():
            self.assertIn(reader, addr_sources.REGISTERS, k)

    def test_country_without_one(self):
        self.assertIsNone(osm_cover.register_for('DE'))
        self.assertIsNone(osm_cover.register_for(None))


if __name__ == '__main__':
    unittest.main()
