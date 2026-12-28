# SPDX-License-Identifier: GPL-3.0-or-later
"""gen_profile: a generated profile loads, matches profiles/finland.toml where it can, and flags QY8."""
import contextlib
import copy
import io
import os
import sys
import tempfile
import tomllib
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build
import cardinfo
import cells as cellmod
import clarion_profile
import fakecard
import gen_profile
from test_doctor import pbf

TILES = ['B%02XR%03XR' % (b, r) for b in range(0x28, 0x78, 8) for r in range(0x30, 0x88, 8)]
FI_BOX = (19.0, 59.7, 31.6, 70.1)


def card(series='QY7', **kw):
    base = dict(path='c.img', size=1, series=series, market='Europe', db_year=2014, db_code='QSD-357-101',
                data_version='14/04/12/01', tiles=100)
    if series == 'QY8':
        base.update(generation=218, db_code='GEURX-30-105-100', db_year=2017, data_version='17/09/01/01')
    base.update(kw)
    return cardinfo.CardInfo(**base)


def finland(info=None, boxes=None, **kw):
    P = clarion_profile.load('finland')
    boxes = P.boxes if boxes is None else boxes
    cells = cellmod.cells_for_bbox(FI_BOX, TILES, boxes)
    return gen_profile.profile_data(info or card(), 'Finland', 246, [54224], cells, FI_BOX,
                                    'build/finland-latest.osm.pbf', boxes=boxes, **kw)


def parsed(data):
    return tomllib.loads(gen_profile.render(data))


class TestRoundTrip(unittest.TestCase):
    def test_rendered_text_parses_back_to_the_same_data(self):
        d = finland(local='local/finland.toml')
        self.assertEqual(parsed(d), d)

    def test_finland_matches_the_hand_profile_on_the_generated_keys(self):
        with open(os.path.join(ROOT, 'profiles', 'finland.toml'), 'rb') as f:
            hand = tomllib.load(f)
        got = parsed(finland())
        hand['roads'].pop('level5_routes')      # read off the card country by country, not generated
        hand['roads'].pop('cut_off_named')      # looked up in OSM part by part
        for key in ('frway', 'frway_refs', 'frway_names'):      # the routes a card lists differ by country
            hand['build'].pop(key)
        for key in ('name', 'description', 'country', 'format', 'build', 'source', 'roads', 'targets'):
            self.assertEqual(got[key], hand[key], key)
        # the hand profile derives the grid cells from its boxes; the generated one lists them
        self.assertEqual({k: v for k, v in got['grid'].items() if k != 'cells'}, hand['grid'])
        self.assertEqual(got['grid']['cells'], hand['areas']['finland']['cells'])
        self.assertEqual(got['areas']['finland'], hand['areas']['finland'])

    def test_the_known_differences(self):
        # Kept by hand in profiles/finland.toml and not generated: the Jyvaskyla test area, the Ryhti
        # register (a generated profile reads OSM addr tags over the extract's box), its CSV path.
        with open(os.path.join(ROOT, 'profiles', 'finland.toml'), 'rb') as f:
            hand = tomllib.load(f)
        got = parsed(finland())
        self.assertEqual(set(hand) - set(got), {'data'})
        self.assertEqual(set(hand['areas']) - set(got['areas']), {'jyvaskyla'})
        self.assertEqual(hand['addr']['register'], 'ryhti')
        self.assertEqual(got['addr']['source'], 'osm')
        self.assertEqual(got['addr']['box'], [59.7, 70.1, 19.0, 31.6])

    def test_without_boxes_the_whole_bbox_gives_two_extra_sea_cells(self):
        hand = clarion_profile.load('finland').raw['areas']['finland']['cells']
        d = finland(boxes=[])
        d2 = parsed(d)
        self.assertEqual(sorted(set(d2['areas']['finland']['cells']) - set(hand)), ['B60R058R', 'B68R058R'])
        self.assertNotIn('boxes', d2['grid'])

    def test_the_profile_loads_through_clarion_profile(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'finland.profile.toml')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(gen_profile.render(finland()))
            P = clarion_profile.load(path)
        self.assertEqual((P.name, P.country, P.format), ('finland', 246, 'x08-02'))
        self.assertEqual(P.cells, P.areas['finland']['cells'])
        self.assertEqual(P.build['mode'], 'area')
        self.assertEqual(clarion_profile.cells_for(P.boxes, TILES), P.areas['finland']['cells'])


class TestSeries(unittest.TestCase):
    def test_qy7_has_no_untested_note_and_no_units(self):
        d = finland()
        self.assertNotIn('untested', d['build'])
        self.assertNotIn('units', d)

    def test_qy8_update_is_marked_untested_and_names_its_unit(self):
        d = finland(card('QY8'))
        self.assertIs(d['build']['untested'], True)
        self.assertEqual(d['format'], 'x08-03')
        self.assertEqual(d['units'], {'ZE1': {'version': '17/09/01/01'}})
        self.assertEqual(parsed(d)['targets']['default'], 'v2017')

    def test_qy8_update_enables_poi_search(self):
        qy8 = finland(card('QY8'))['build']
        self.assertIs(qy8['point'], True)
        self.assertEqual(qy8['poi_genres'], 'eu2011')
        self.assertIs(finland()['build']['point'], True)

    def test_units_from_generation_and_year(self):
        self.assertEqual(gen_profile.unit_for(card('QY8', generation=214, db_year=2014)), 'ZE0')
        self.assertEqual(gen_profile.unit_for(card('QY8', generation=214, db_year=2017)), 'ME0')
        with self.assertRaises(gen_profile.ProfileError):
            gen_profile.unit_for(card('QY8', generation=200))

    def test_me0_needs_a_consent_command(self):
        info = card('QY8', generation=214, db_year=2017)
        self.assertEqual(finland(info)['units']['ME0']['consent'], 'required')
        self.assertNotIn('consent_cmd', gen_profile.local_data(info, '/x/card.img')['units']['ME0'])
        self.assertEqual(gen_profile.local_data(info, '/x/card.img', '/t/nnt')['units']['ME0']['consent_cmd'],
                         '/t/nnt consent -in {img} -in-place')

    def test_consent_command_quotes_a_path_with_spaces(self):
        self.assertEqual(gen_profile.consent_cmd('/a b/nnt'), "'/a b/nnt' consent -in {img} -in-place")

    def test_local_file_holds_the_base_for_qy8_only(self):
        self.assertEqual(gen_profile.local_data(card('QY8'), '/x/c.img'), {'units': {'ZE1': {'base': '/x/c.img'}}})
        self.assertEqual(gen_profile.local_data(card(), '/x/c.img'), {})

    def test_build_prints_the_untested_note(self):
        P = clarion_profile.Profile(finland(card('QY8')))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build.untested_note(P)
        self.assertIn('untested', out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build.untested_note(clarion_profile.Profile(finland()))
        self.assertEqual(out.getvalue(), '')


class TestRefusals(unittest.TestCase):
    def test_a_country_past_the_database_box_is_refused(self):
        with self.assertRaises(gen_profile.ProfileError) as e:
            gen_profile.profile_data(card('QY8'), 'Iceland', 352, [299133], ['B58R078R'],
                                     (-25.0, 63.0, -12.5, 67.0), 'build/i.osm.pbf')
        self.assertIn('database box', str(e.exception))

    def test_japanese_card_is_refused(self):
        with self.assertRaises(gen_profile.ProfileError):
            finland(card(japanese=True))

    def test_no_cells_is_refused(self):
        with self.assertRaises(gen_profile.ProfileError):
            gen_profile.profile_data(card(), 'Finland', 246, [1], [], FI_BOX, 'build/f.osm.pbf')

    def test_mph_for_the_uk(self):
        d = gen_profile.profile_data(card(), 'United Kingdom', 826, [1], ['B48R070R'], (-8.0, 50.0, 1.8, 58.0),
                                     'build/u.osm.pbf')
        self.assertEqual(d['roads']['speed_unit'], 'mph')
        self.assertEqual(finland()['roads']['speed_unit'], 'km/h')

    def test_names_are_made_safe_for_files(self):
        self.assertEqual(gen_profile.slug('Åland Islands'), 'aland-islands')
        self.assertEqual(gen_profile.slug('Côte d\'Ivoire'), 'cote-d-ivoire')


class TestWrite(unittest.TestCase):
    def test_writes_two_files_under_the_out_dir_and_the_profile_loads(self):
        with tempfile.TemporaryDirectory() as d:
            paths = gen_profile.write(finland(local='local/finland.toml'), {}, os.path.join(d, 'local'))
            self.assertEqual([os.path.basename(p) for p in paths], ['finland.profile.toml', 'finland.toml'])
            self.assertEqual(clarion_profile.load(paths[0]).name, 'finland')
            with open(paths[1], 'rb') as f:
                self.assertEqual(tomllib.load(f), {})

    def test_default_folder_is_the_ignored_local_dir(self):
        self.assertEqual(os.path.basename(os.path.join(gen_profile.ROOT, 'local')), 'local')
        with open(os.path.join(ROOT, '.gitignore')) as f:
            self.assertIn('local/', f.read().split())

    def test_command_line_on_a_synthetic_card_and_extract(self):
        with tempfile.TemporaryDirectory() as d:
            img = os.path.join(d, 'c.img')
            fakecard.make(img, fakecard.qy7())
            p = os.path.join(d, 'finland-latest.osm.pbf')
            pbf(p, bbox=FI_BOX)
            tiles = os.path.join(d, 'tiles.txt')
            with open(tiles, 'w') as f:
                f.write('\n'.join(TILES))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                gen_profile.main([img, '--country', 'Finland', '--iso', '246', '--relation', '54224', '--osm', p,
                                  '--tiles', tiles, '--out', os.path.join(d, 'o')])
            with open(os.path.join(d, 'o', 'finland.profile.toml'), 'rb') as f:
                got = tomllib.load(f)
            self.assertEqual(got['build']['local'], 'local/finland.toml')
            self.assertEqual(len(got['areas']['finland']['cells']), 9)
            self.assertIn('finland.profile.toml', out.getvalue())


if __name__ == '__main__':
    unittest.main()
