# SPDX-License-Identifier: GPL-3.0-or-later
"""wizard: `build.py init` on scripted answers, with the card, the network and the checks faked."""
import json
import os
import sys
import tempfile
import tomllib
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'addr'))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cardinfo
import clarion_profile
import doctor
import geofab
import osm_cover
import wizard
from test_doctor import pbf
from test_gen_profile import TILES, card

INDEX = os.path.join(ROOT, 'tests', 'fixtures', 'geofabrik-index.json')
FI_BOX = (19.0, 59.7, 31.6, 70.1)


class Run:
    """One wizard run in a temp dir. `answers` feeds the prompts; `log` is the transcript."""

    def __init__(self, test, argv, answers=(), info=None, bbox=FI_BOX, cover=osm_cover.Cover(1000, 600), reuse=None,
                 **over):
        self.test = test
        self.answers = list(answers)
        self.log = []
        self.downloads = []
        if reuse:
            self.d, self.card = reuse.d, reuse.card
        else:
            self.tmp = tempfile.TemporaryDirectory()
            test.addCleanup(self.tmp.cleanup)
            self.d = self.tmp.name
            self.card = os.path.join(self.d, 'FI-029-QY7-rings.img')
            open(self.card, 'wb').close()
        self.argv = ['--card', self.card, '--index', INDEX, '--local-dir', os.path.join(self.d, 'local'),
                     '--data-dir', os.path.join(self.d, 'data')] + list(argv)
        info = info or card()

        def ask(prompt):
            if not self.answers:
                raise EOFError
            a = self.answers.pop(0)
            self.log.append('%s%s' % (prompt, a))
            return a

        def download(url, dest, progress=None):
            self.downloads.append(url)
            pbf(dest, bbox=bbox)
            progress and progress(50)
            return dest

        hooks = dict(
            ask=ask, say=lambda *t: self.log.append(' '.join(str(x) for x in t)),
            read_card=lambda p: info, card_tiles=lambda p: TILES, remote_size=lambda u: 900_000_000,
            download=download, count=lambda p: cover, find_relation=lambda p, iso: 54224,
            free_bytes=lambda p: 50 * 10**9, checks=lambda args: [doctor.Result(doctor.OK, 'tools', 'fine')])
        env = wizard.Env(**dict(hooks, **over))
        self.env = env
        self.code = wizard.main_env(self.argv, env)

    @property
    def text(self):
        return '\n'.join(self.log)

    def local_file(self, name):
        with open(os.path.join(self.d, 'local', name), 'rb') as f:
            return tomllib.load(f)


ALLOW = ['--allow-neighbour', 'EE,NO,RU,SE']
FI = ['--country', 'FI']


class TestFinlandQY7(unittest.TestCase):
    def test_prompts_then_files_then_command(self):
        r = Run(self, ALLOW, ['FI', 'y', 'https://cws.example/x'])
        self.assertEqual(r.code, 0, r.text)
        prof = r.local_file('finland.profile.toml')
        self.assertEqual((prof['country'], prof['format'], prof['areas']['finland']['relations']), (246, 'x08-02', [54224]))
        self.assertNotIn('untested', prof['build'])
        loc = r.local_file('finland.toml')
        self.assertEqual(loc['cws_url'], 'https://cws.example/x')
        self.assertEqual(loc['init']['country'], 'FI')
        lines = r.text.splitlines()
        build_at = next(i for i, l in enumerate(lines) if l.startswith('  ./build.py --profile'))
        # the country build has no step that writes the URL, so the command to do it follows
        self.assertIn('does not write the CARWINGS URL', lines[build_at + 1])
        self.assertIn('cws_sys.py', lines[build_at + 2])
        self.assertIn('--url https://cws.example/x', lines[build_at + 2])
        self.assertEqual(r.downloads, ['https://download.geofabrik.de/europe/finland/finland-latest.osm.pbf'])
        self.assertTrue(os.path.exists(os.path.join(r.d, 'data', 'finland-latest.osm.pbf')))

    def test_the_generated_profile_loads(self):
        r = Run(self, ALLOW + FI + ['--yes'])
        P = clarion_profile.load(os.path.join(r.d, 'local', 'finland.profile.toml'))
        self.assertEqual(P.name, 'finland')
        self.assertEqual(r.code, 0, r.text)

    def test_size_is_shown_before_the_download(self):
        r = Run(self, ALLOW, ['FI', 'n'])
        self.assertEqual(r.code, 1)
        self.assertIn('(900 MB)', r.text)
        self.assertEqual(r.downloads, [])
        self.assertIn('--osm FILE', r.text)

    def test_an_existing_extract_is_not_downloaded_again(self):
        pre = os.path.join(tempfile.mkdtemp(), 'my.osm.pbf')
        pbf(pre, bbox=FI_BOX)
        r = Run(self, ALLOW + FI + ['--yes', '--osm', pre])
        self.assertEqual((r.code, r.downloads), (0, []), r.text)


class TestNeighbours(unittest.TestCase):
    def test_refused_before_the_download_with_the_overlap_named(self):
        r = Run(self, ['--yes'] + FI)
        self.assertEqual(r.code, 1)
        self.assertEqual(r.downloads, [])
        self.assertIn('Estonia (EE)', r.text)
        self.assertIn('areas, not roads', r.text)
        self.assertIn('--allow-neighbour', r.text)
        self.assertFalse(os.path.exists(os.path.join(r.d, 'local')))

    def test_a_partial_allow_still_refuses_the_rest(self):
        r = Run(self, ['--yes', '--allow-neighbour', 'SE'] + FI)
        self.assertEqual(r.code, 1)
        self.assertIn('areas of Estonia (EE)', r.text)

    def test_allowed_neighbours_are_warned_about(self):
        r = Run(self, ['--yes'] + ALLOW + FI)
        self.assertIn('Allowed:', r.text)
        self.assertIn('gaps', r.text)

    def test_cells_with_no_land_of_the_country_are_left_out(self):
        r = Run(self, ['--yes'] + ALLOW + FI)
        self.assertIn('Left out, no land of Finland: B60R058R B68R058R', r.text)
        self.assertEqual(len(r.local_file('finland.profile.toml')['grid']['cells']), 7)


class TestRegionalNeighbours(unittest.TestCase):
    """Geofabrik lists Norway's regions beside Norway; one allowance for the country covers them."""

    def index(self):
        with open(INDEX, encoding='utf-8') as f:
            d = json.load(f)
        no = next(x for x in d['features'] if x['properties']['id'] == 'norway')
        d['features'].append({'type': 'Feature', 'geometry': no['geometry'], 'properties': {
            'id': 'nord-norge', 'name': 'Nord-Norge<br />(Northern Norway)', 'parent': 'norway'}})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'index.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(d, f)
        return path

    def test_allowing_the_country_allows_its_regions(self):
        r = Run(self, ['--yes'] + ALLOW + FI + ['--index', self.index()])
        self.assertEqual(r.code, 0, r.text)
        self.assertNotIn('<br', r.text)

    def test_a_refusal_names_the_country_and_not_its_regions(self):
        r = Run(self, ['--yes', '--allow-neighbour', 'EE,RU,SE'] + FI + ['--index', self.index()])
        self.assertEqual(r.code, 1)
        self.assertIn('Norway (NO)', r.text)
        self.assertNotIn('Nord-Norge', r.text)
        self.assertNotIn('<br', r.text)


class TestRefusals(unittest.TestCase):
    def test_iceland_is_refused_before_any_download(self):
        r = Run(self, ['--yes', '--country', 'IS'], bbox=(-25.0, 63.0, -12.5, 67.0))
        self.assertEqual((r.code, r.downloads), (1, []))
        self.assertIn('database box', r.text)
        self.assertIn('profiles/iceland.toml', r.text)

    def test_a_regional_extract_is_refused(self):
        r = Run(self, ['--yes', '--country', 'britain-and-ireland'])
        self.assertEqual(r.code, 1)
        self.assertIn('no ISO code', r.text)

    def test_japanese_card(self):
        r = Run(self, ['--yes', '--country', 'FI'], info=card(japanese=True))
        self.assertIn('Japanese', r.text)
        self.assertEqual(r.code, 1)

    def test_not_a_file(self):
        r = Run(self, ['--yes', '--country', 'FI', '--card', '/nonexistent/x.img'])
        self.assertIn('is not a file', r.text)

    def test_unreadable_card(self):
        def bad(p):
            raise cardinfo.CardError('no FAT volume')
        r = Run(self, ['--yes', '--country', 'FI'], read_card=bad)
        self.assertIn('no FAT volume', r.text)

    def test_yes_without_a_country_says_which_flag(self):
        r = Run(self, ['--yes'])
        self.assertEqual(r.code, 1)
        self.assertIn('--country is needed', r.text)

    def test_input_ending_early_is_a_refusal_not_a_traceback(self):
        r = Run(self, [], [])
        self.assertEqual(r.code, 1)
        self.assertIn('Input ended', r.text)

    def test_no_tile_in_the_country(self):
        r = Run(self, ['--yes', '--country', 'FI'] + ALLOW, card_tiles=lambda p: ['B28R030R'])
        self.assertIn('no map tile in Finland', r.text)

    def test_low_disk_stops_before_the_download(self):
        r = Run(self, ['--yes'] + ALLOW + ['--country', 'FI'], free_bytes=lambda p: 10**9)
        self.assertEqual((r.code, r.downloads), (1, []))
        self.assertIn('free', r.text)

    def test_failed_download_says_it_resumes(self):
        def boom(url, dest, progress=None):
            raise geofab.GeofabError('md5 mismatch')
        r = Run(self, ['--yes', '--country', 'FI'] + ALLOW, download=boom)
        self.assertIn('md5 mismatch', r.text)
        self.assertIn('resume', r.text)


class TestQY8(unittest.TestCase):
    def test_marked_untested_and_confirmed(self):
        r = Run(self, ALLOW + ['--country', 'FI'], ['y', 'y', ''], info=card('QY8'))
        self.assertEqual(r.code, 0, r.text)
        self.assertIn('untested on QY8', r.text)
        self.assertTrue(r.local_file('finland.profile.toml')['build']['untested'])
        self.assertEqual(r.local_file('finland.toml')['units']['ZE1']['base'], r.card)

    def test_declining_stops_before_anything_is_written(self):
        r = Run(self, ALLOW + ['--country', 'FI'], ['n'], info=card('QY8'))
        self.assertEqual(r.code, 1)
        self.assertFalse(os.path.exists(os.path.join(r.d, 'local')))


ME0 = dict(generation=214, db_year=2017, data_version='17/09/01/01')


class TestConsent(unittest.TestCase):
    def test_me0_is_asked_and_the_command_is_written(self):
        r = Run(self, ALLOW + FI, ['y', 'y', '/opt/nnt', ''], info=card('QY8', **ME0))
        self.assertEqual(r.code, 0, r.text)
        self.assertIn('consent tool', r.text)
        u = r.local_file('finland.toml')['units']['ME0']
        self.assertEqual(u['consent_cmd'], '/opt/nnt consent -in {img} -in-place')
        self.assertEqual(r.local_file('finland.toml')['init']['consent_tool'], '/opt/nnt')
        self.assertIn('consent -in out/finland-qy8.img -in-place', r.text)

    def test_flag_answers_it(self):
        r = Run(self, ALLOW + FI + ['--yes', '--consent-tool', '/opt/nnt'], info=card('QY8', **ME0))
        self.assertEqual(r.local_file('finland.toml')['units']['ME0']['consent_cmd'],
                         '/opt/nnt consent -in {img} -in-place')

    def test_skipping_leaves_no_key_and_says_what_follows(self):
        r = Run(self, ALLOW + FI + ['--yes'], info=card('QY8', **ME0))
        self.assertNotIn('consent_cmd', r.local_file('finland.toml')['units']['ME0'])
        self.assertIn('setup check will fail', r.text)

    def test_other_units_are_not_asked(self):
        for info in (card(), card('QY8')):
            r = Run(self, ALLOW + FI, ['y', 'y', ''] if info.series == 'QY8' else ['y', ''], info=info)
            self.assertEqual(r.code, 0, r.text)
            self.assertNotIn('consent', r.text)
            self.assertNotIn('consent_cmd', str(r.local_file('finland.toml')))

    def test_doctor_is_told_the_unit(self):
        seen = []
        Run(self, ALLOW + FI + ['--yes'], info=card('QY8', **ME0),
            checks=lambda args: seen.append(args) or [])
        self.assertEqual(seen[0]['unit'], 'ME0')


class TestCwsWording(unittest.TestCase):
    def test_server_is_gone_line_only_without_a_url(self):
        given = Run(self, ALLOW + ['--yes', '--country', 'FI', '--cws-url', 'https://cws.example/x'])
        self.assertNotIn('CARWINGS server is gone', given.text)
        none = Run(self, ALLOW + ['--yes', '--country', 'FI'])
        self.assertIn('CARWINGS server is gone', none.text)

class TestRerun(unittest.TestCase):
    def test_answers_come_back_as_defaults(self):
        first = Run(self, ALLOW + ['--yes', '--country', 'FI', '--cws-url', 'https://cws.example/x'])
        self.assertEqual(first.code, 0, first.text)
        again = Run(self, ALLOW + ['--yes'], reuse=first)
        self.assertEqual(again.code, 0, again.text)
        self.assertEqual(again.downloads, [])
        self.assertEqual(again.local_file('finland.toml')['cws_url'], 'https://cws.example/x')

    def test_an_interactive_rerun_offers_the_old_answer(self):
        first = Run(self, ALLOW + ['--yes', '--country', 'FI'])
        again = Run(self, ALLOW, ['', 'y', '', 'y'], reuse=first)
        self.assertIn('Country to update (ISO code or name) [FI]: ', again.text)
        self.assertEqual(again.code, 0, again.text)

    def test_a_flag_beats_the_old_answer(self):
        first = Run(self, ALLOW + ['--yes', '--country', 'FI', '--cws-url', 'https://a.example/'])
        again = Run(self, ALLOW + ['--yes', '--cws-url', ''], reuse=first)
        self.assertNotIn('cws_url', again.local_file('finland.toml'))


class TestDoctor(unittest.TestCase):
    def test_a_failure_gives_exit_one_and_still_prints_the_command(self):
        bad = lambda args: [doctor.Result(doctor.FAIL, 'base card', 'not there', 'Pass the right image.')]
        r = Run(self, ALLOW + FI + ['--yes'], checks=bad)
        self.assertEqual(r.code, 1)
        self.assertIn('Fix: Pass the right image.', r.text)
        self.assertIn('Fix the failures above, then build with:', r.text)
        self.assertTrue(os.path.exists(os.path.join(r.d, 'local', 'finland.profile.toml')))

    def test_it_checks_the_generated_files(self):
        seen = []
        Run(self, ALLOW + FI + ['--yes'], checks=lambda a: seen.append(a) or [])
        self.assertTrue(seen[0]['profile'].endswith('finland.profile.toml'))
        self.assertTrue(seen[0]['local'].endswith('finland.toml'))

    def test_no_doctor_skips_it(self):
        def boom(args):
            raise AssertionError('doctor ran')
        r = Run(self, ALLOW + FI + ['--yes', '--no-doctor'], checks=boom)
        self.assertEqual(r.code, 0, r.text)
        self.assertNotIn('Checking the setup', r.text)


class TestPieces(unittest.TestCase):
    def test_numeric_table_is_unique_and_right_for_known_codes(self):
        t = wizard.ISO_NUMERIC
        self.assertEqual(len(set(t.values())), len(t))
        self.assertEqual((t['FI'], t['IS'], t['GB'], t['DE']), (246, 352, 826, 276))

    def test_every_index_country_in_europe_has_a_number_or_is_named(self):
        feats = geofab.load_index(INDEX)
        missing = [wizard.code_of(f) for f in feats if f['properties'].get('iso3166-1:alpha2')
                   and wizard.code_of(f) not in wizard.ISO_NUMERIC]
        self.assertEqual(missing, ['GL'])     # Greenland is not in a European database

    def test_relation_lookup_on_a_real_file(self):
        try:
            import osmium
        except ImportError:
            self.skipTest('pyosmium not installed')
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'a.osm.pbf')
            with osmium.SimpleWriter(p) as w:
                w.add_relation(osmium.osm.mutable.Relation(id=7, members=[], tags={
                    'boundary': 'administrative', 'admin_level': '2', 'ISO3166-1': 'FI'}))
                w.add_relation(osmium.osm.mutable.Relation(id=8, members=[], tags={
                    'boundary': 'administrative', 'admin_level': '4', 'ISO3166-1': 'FI'}))
            self.assertEqual(wizard.find_relation(p, 'FI'), 7)
            self.assertIsNone(wizard.find_relation(p, 'SE'))


if __name__ == '__main__':
    unittest.main()
