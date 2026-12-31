# SPDX-License-Identifier: GPL-3.0-or-later
"""[build] coarse_detail: what light leaves out of the coarse file, and how build.py passes it on."""
import os
import pickle
import sys
import tempfile
import unittest
from unittest import mock

from shapely.geometry import LineString, box

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import bg_osm
import build


def unit_square(level, units2, x, y):
    """A square of so many square parcel units."""
    w, h = bg_osm.PARCEL[level]
    side = units2 ** 0.5
    return box(x, y, x + side * w / bg_osm.UNITS, y + side * h / bg_osm.UNITS)


class TestLight(unittest.TestCase):
    def areas(self, light=True, no_woods=None):
        items = [('lake', unit_square(3, 3000, 17.0, 51.0)), ('lake', unit_square(3, 5000, 17.5, 51.0)),
                 ('lake', unit_square(4, 7000, 18.0, 51.0)), ('lake', unit_square(4, 9000, 18.5, 51.0)),
                 ('canal', LineString([(17, 51.5), (18, 51.5)])),
                 ('forest', box(17.0, 51.6, 17.4, 51.9)), ('forest', box(17.8, 51.6, 18.2, 51.9)),
                 ('forest', box(19.0, 51.6, 19.4, 51.9))]
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=box(16, 50, 20, 52).wkb, items=[(k, g.wkb) for k, g in items]), f)
        self.addCleanup(os.unlink, f.name)
        a = bg_osm.Areas(f.name)
        a.light, a.no_woods = light, no_woods
        return a

    def shapes(self, a, kind, level):
        return a.tree(kind, level)[0]

    def test_full_keeps_them(self):
        a = self.areas(light=False, no_woods=True)
        self.assertEqual([len(self.shapes(a, k, 3)) for k in ('lake', 'canal', 'forest')], [4, 1, 3])

    def test_small_lakes(self):
        light, full = self.areas(), self.areas(light=False)
        # level 3: the one of 3000 units goes, the others are larger
        self.assertEqual(len(self.shapes(light, 'lake', 3)), 3)
        smallest = min(g.area for g in self.shapes(light, 'lake', 4))
        self.assertGreater(smallest, unit_square(4, 8192, 0, 0).area)
        self.assertLess(len(self.shapes(light, 'lake', 4)), len(self.shapes(full, 'lake', 4)))

    def test_canals_go_on_level_3_alone(self):
        a = self.areas()
        self.assertEqual(self.shapes(a, 'canal', 3), [])
        self.assertEqual(self.shapes(a, 'canal', 2), self.shapes(self.areas(light=False), 'canal', 2))

    def test_woods_stay_without_a_listed_country(self):
        self.assertEqual(len(self.shapes(self.areas(), 'forest', 3)), 3)

    def test_woods_go_everywhere(self):
        a = self.areas(no_woods=True)
        self.assertEqual([self.shapes(a, 'forest', v) for v in (3, 4)], [[], []])
        self.assertEqual(len(self.shapes(a, 'forest', 2)), 3)

    def test_woods_are_cut_at_a_border(self):
        got = self.shapes(self.areas(no_woods=box(16, 50, 18, 52)), 'forest', 3)
        # the first is inside and goes, the second is cut at 18, the third stays whole
        self.assertEqual([tuple(round(v, 3) for v in g.bounds) for g in got],
                         [(18.0, 51.6, 18.2, 51.9), (19.0, 51.6, 19.4, 51.9)])

    def test_a_bad_value(self):
        for argv in (['--coarse-detail', 'thin'], ['--coarse-detail'], ['--no-woods', 'all']):
            with self.assertRaisesRegex(SystemExit, 'coarse-detail'):
                bg_osm.main(['apply', '--profile', 'finland', *argv, 'a.pickle', 'LEV.DAT', 'out.DAT'])


class TestBuild(unittest.TestCase):
    def test_the_default_adds_nothing(self):
        for detail in (None, 'full'):
            self.assertEqual(build.detail_args(detail, [(246, 'fi.wkb')]), [])

    def test_woods_by_country(self):
        light = ['--coarse-detail', 'light']
        self.assertEqual(build.detail_args('light', [(246, None), (578, None), (752, None)]), light + ['--no-woods', 'all'])
        self.assertEqual(build.detail_args('light', [(208, None)]), light)
        self.assertEqual(build.detail_args('light', [(246, 'fi.wkb'), (208, 'dk.wkb'), (752, 'se.wkb')]),
                         light + ['--no-woods', 'fi.wkb', '--no-woods', 'se.wkb'])
        with mock.patch('builtins.print') as said:
            self.assertEqual(build.detail_args('light', [(246, None), (208, None)]), light)
        self.assertIn('woods stay', said.call_args.args[0])

    def test_the_setting(self):
        self.assertEqual(build.coarse_detail({'background': 'water'}), 'light')
        self.assertEqual(build.coarse_detail({'coarse_detail': 'full', 'background': 'water'}), 'full')
        self.assertEqual(build.coarse_detail({'coarse_detail': 'light', 'background': 'water'}), 'light')

    def test_nothing_set_and_no_background_is_fine(self):
        for B in ({}, {'background': ''}, {'coarse_detail': 'full'}):
            self.assertEqual(build.coarse_detail(B), 'full')

    def test_every_profile_in_the_repo_is_accepted(self):
        import glob
        import tomllib
        paths = glob.glob(os.path.join(os.path.dirname(__file__), '..', 'profiles', '*.toml'))
        self.assertGreater(len(paths), 5)
        for path in paths:
            with open(path, 'rb') as f:
                B = tomllib.load(f).get('build', {})
            self.assertEqual(build.coarse_detail(B), 'light' if B.get('background') else 'full', path)

    def test_a_folder_from_before_the_setting_was_drawn_full(self):
        plan = [(n, None) for n in ('coarse', 'background', 'cameras')]
        light = build.coarse_detail({'background': 'water'})
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaisesRegex(SystemExit, 'before this setting, "full".*run from the background step'):
                build.check_detail(work, light, plan, {'from': 'cameras'})
            build.check_detail(work, light, plan, {'from': 'background'})
            build.check_detail(work, 'full', plan, {'from': 'cameras'})

    def test_an_unknown_value_stops_the_build(self):
        for value in ('thin', 'Light', '', 1, True):
            with self.assertRaisesRegex(SystemExit, 'coarse_detail is "full" or "light"'):
                build.coarse_detail({'coarse_detail': value, 'background': 'water'})

    def test_light_without_a_background_stops(self):
        with self.assertRaisesRegex(SystemExit, 'needs .build. background'):
            build.coarse_detail({'coarse_detail': 'light'})

    def test_a_card_of_several_countries_has_the_first_ones(self):
        self.assertEqual(build.lead_settings(('finland', {'coarse_detail': 'light'}), [('sweden', {})]), [])
        notes = build.lead_settings(('finland', {'coarse_detail': 'full'}), [('sweden', {})])
        self.assertIn('sweden sets [build] coarse_detail to "light"', notes[0])

    def test_another_detail_needs_the_background_step_again(self):
        plan = [(n, None) for n in ('coarse', 'background', 'cameras', 'check')]
        with tempfile.TemporaryDirectory() as work:
            build.note_detail(work, 'light')
            for args in ({'from': 'cameras'}, {'only': 'check'}):
                with self.assertRaisesRegex(SystemExit, 'background step'):
                    build.check_detail(work, 'full', plan, args)
                build.check_detail(work, 'light', plan, args)
            for args in ({}, {'from': 'background'}, {'only': 'coarse'}):
                build.check_detail(work, 'full', plan, args)      # these draw it again, or come before it
            build.note_detail(work, 'full')
            with self.assertRaises(SystemExit):
                build.check_detail(work, 'light', plan, {'from': 'cameras'})


if __name__ == '__main__':
    unittest.main()
