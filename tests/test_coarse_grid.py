# SPDX-License-Identifier: GPL-3.0-or-later
"""The grid of levels 4 and 5 follows the coarse file: 88 meshes a side in Europe, 120 in North America."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import clarion_profile
import lev_graph
import lev_roads
import road_strip

USA_BOUNDS = (4800, 0, -10320, -3120)


class TestCoarseGrid(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lev_roads.use_grid, (88, 88))

    def test_the_box_gives_the_grid(self):
        self.assertEqual(clarion_profile.coarse_meshes(clarion_profile.EUROPE_BOUNDS), (88, 88))
        self.assertEqual(clarion_profile.coarse_meshes(USA_BOUNDS), (120, 120))
        self.assertEqual(clarion_profile.mesh_origin(USA_BOUNDS), (0, 752))

    def test_strip_finds_a_cell_in_a_120_mesh_directory(self):
        # the USA level-4 directory: 60 by 60 parcels of 2 meshes from mesh (0, 752), x stored less 1024
        D = dict(box=(120, 0, 752, 872), cols=60, rows=[None] * 60)
        oahu = road_strip.cell_squares(['B20R108R'])        # meshes y 32..40, x 760..768
        hit = {(r, c) for r in range(60) for c in range(60) if road_strip.parcel_in_cells(4, D, r, c, oahu, 0)}
        self.assertEqual(hit, {(r, c) for r in range(16, 20) for c in range(4, 8)})
        D5 = dict(box=(120, 0, 752, 872), cols=15, rows=[None] * 15)
        self.assertEqual({(r, c) for r in range(15) for c in range(15) if road_strip.parcel_in_cells(5, D5, r, c, oahu, 0)}, {(4, 1)})

    def test_strip_still_finds_a_cell_in_an_88_mesh_directory(self):
        D = dict(box=(120, 32, 904, 992), cols=44, rows=[None] * 44)
        cell = road_strip.cell_squares(['B58R050R'])        # meshes y 88..96, x 944..952
        hit = {(r, c) for r in range(44) for c in range(44) if road_strip.parcel_in_cells(4, D, r, c, cell, 0)}
        self.assertEqual(hit, {(r, c) for r in range(28, 32) for c in range(20, 24)})

    def test_a_road_past_row_44_keeps_its_row(self):
        lev_roads.use_grid((120, 120))
        # Anchorage, 61.2 N 149.9 W: level-4 row 45, column 11 from mesh (0, 752)
        runs = lev_roads.parcel_runs([(-149.9, 61.2), (-149.8, 61.25)], 4, (0, 752))
        self.assertEqual({k for k, _ in runs}, {(0, 752, 45, 11)})
        lev_roads.use_grid((88, 88))
        self.assertEqual(lev_roads.GRID[4], (44, 44))

    def test_the_graph_directory_is_as_large_as_its_box(self):
        usa = lev_graph.directory(4, {}, (0, 752), (120, 0, 752, 872))
        self.assertEqual((len(usa['rows']), usa['cols'], usa['x']), (60, 60, 65264))
        eur = lev_graph.directory(5, {}, (32, 904), (120, 32, 904, 992))
        self.assertEqual((len(eur['rows']), eur['cols']), (11, 11))


if __name__ == '__main__':
    unittest.main()
