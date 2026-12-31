# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate mode with [build] background: bg_osm is the one background source, the label comes last."""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import build
import clarion_profile

LOCAL = {'poicap': {'addr_only_default': 'X'}, 'addr': {'poc_streets': {'X': 101}, 'poc_anchor': {'X': 1}}}


class Chain(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        (self.d / 'cards' / 'builds').mkdir(parents=True)
        self.out = str(self.d / 'cards' / 'builds' / 'IS-150-ZE1-x.img')
        self.work = str(self.d / 'work')
        os.makedirs(self.work + '/config')
        self.osm = str(self.d / 'x.osm.pbf')
        Path(self.osm).write_bytes(b'')

    def steps(self, build_opts=None, args=None):
        P = clarion_profile.load('iceland')
        local = dict(LOCAL, build=build_opts or {})
        plan, _ = build.generate_steps(P, P.path, '/b.img', self.out, self.work, None, self.osm, local, args or {})
        return dict(plan)

    def test_order(self):
        names = list(self.steps())
        self.assertEqual(names[-6:], ['addr', 'background', 'consent', 'cws', 'label', 'check'])
        self.assertEqual(names, build.GENERATE_STEPS)

    def test_restamp_and_map_carry_the_label_not_the_background(self):
        for key in ('restamp-from', 'map-from'):
            names = list(self.steps(args={key: '/s.img'}))
            self.assertNotIn('background', names)
            self.assertEqual(names[-2:], ['label', 'check'])

    def test_cards_step_draws_no_landuse_with_a_background(self):
        steps = self.steps()
        with mock.patch.object(build, 'run') as run, mock.patch.object(os.path, 'exists', return_value=True):
            steps['cards']()
        cmd = run.call_args.args
        self.assertIn('--no-landuse-draw', cmd)
        self.assertIn('--landuse', cmd)      # the box stays for --house

    def test_cards_step_without_a_background_is_as_before(self):
        steps = self.steps({'background': ''})
        with mock.patch.object(build, 'run') as run, mock.patch.object(os.path, 'exists', return_value=True):
            steps['cards']()
        self.assertNotIn('--no-landuse-draw', run.call_args.args)

    def test_no_background_step_does_nothing(self):
        with mock.patch.object(build, 'background_apply') as ap:
            self.steps({'background': ''})['background']()
        ap.assert_not_called()

    def test_background_then_label(self):
        calls = []
        P = clarion_profile.load('iceland')
        roads = P.raw['build']['road_tiles']
        os.makedirs(self.work + '/bg', exist_ok=True)

        def apply(prof, areas, B, pairs, detail=()):
            self.assertEqual([Path(s).stem for s, _ in pairs], [*roads, 'LEV3456R'])
            self.assertEqual(B['background'], 'green,water,built,rail,sites,borders,names')
            for _, dest in pairs:
                Path(dest).write_bytes(b'bg')
            calls.append('apply')

        fake = types.SimpleNamespace(extract=lambda img, path, dest: Path(dest).write_bytes(b'in'),
                                     assemble=lambda img, exp, g: calls.append('assemble'))
        steps = self.steps()
        with mock.patch.object(build, 'run'), \
                mock.patch.object(build, 'background_extract', lambda *a: calls.append('extract') or 'bg.pickle'), \
                mock.patch.object(build, 'background_apply', apply), \
                mock.patch.object(build, 'label_card', lambda part, out: calls.append('label') or 'IS-150-'), \
                mock.patch.dict(sys.modules, build_gen_lev=fake), mock.patch.dict(os.environ):
            steps['background']()
            steps['label']()
        self.assertEqual(calls, ['extract', 'apply', 'assemble', 'label'])

    def test_with_the_background_off_the_folder_counts_as_full(self):
        build.note_detail(self.work, 'light')
        self.background_runs()
        fake = types.SimpleNamespace(assemble=lambda img, exp, g: None)
        with mock.patch.object(build, 'run'), mock.patch.dict(sys.modules, build_gen_lev=fake), mock.patch.dict(os.environ):
            self.steps({'background': ''})['background']()
        self.assertEqual(build.drawn_detail(self.work), 'full')

    def background_runs(self, build_opts=None, card=b'in', post=()):
        """The background step run once on a card whose tiles read `card`; returns what it drew
        from and what it wrote onto the card."""
        import json
        seen = {}
        mpart = self.out[:-4] + '.manifest.json.partial'
        Path(mpart).write_text(json.dumps(dict(post_steps=[dict(name=n, image_sha256='') for n in post])))

        def apply(prof, areas, B, pairs, detail=()):
            seen['from'] = Path(pairs[0][0]).read_bytes()
            for _, dest in pairs:
                Path(dest).write_bytes(b'drawn')

        fake = types.SimpleNamespace(extract=lambda img, path, dest: Path(dest).write_bytes(card),
                                     assemble=lambda img, exp, g: seen.update(card=next(iter(exp.values()))[0]))
        with mock.patch.object(build, 'run'), mock.patch.object(build, 'background_extract', lambda *a: 'bg.pickle'), \
                mock.patch.object(build, 'background_apply', apply), \
                mock.patch.dict(sys.modules, build_gen_lev=fake), mock.patch.dict(os.environ):
            self.steps(build_opts)['background']()
        with open(mpart) as f:
            seen['post'] = [s['name'] for s in json.load(f)['post_steps']]
        return seen

    def test_a_change_of_coarse_detail_draws_again(self):
        drawn = []
        fake = types.SimpleNamespace(extract=lambda img, path, dest: Path(dest).write_bytes(b'in'),
                                     assemble=lambda img, exp, g: None)
        mpart = self.out[:-4] + '.manifest.json.partial'
        Path(mpart).write_text('{"post_steps": []}')

        def apply(prof, areas, B, pairs, detail=()):
            drawn.append(list(detail))
            for _, dest in pairs:
                Path(dest).write_bytes(b'drawn')

        with mock.patch.object(build, 'run'), mock.patch.object(build, 'background_extract', lambda *a: 'bg.pickle'), \
                mock.patch.object(build, 'background_apply', apply), \
                mock.patch.dict(sys.modules, build_gen_lev=fake), mock.patch.dict(os.environ):
            for detail in ('light', 'full'):
                self.steps({'coarse_detail': detail})['background']()
                self.assertEqual(build.drawn_detail(self.work), detail)
        self.assertEqual(drawn, [['--coarse-detail', 'light'], []])

    def test_a_second_run_draws_from_the_tiles_before_the_first(self):
        self.assertEqual(self.background_runs()['from'], b'in')
        # the card now holds the first run's drawing, and its label
        seen = self.background_runs(card=b'drawn', post=('build_poicap-addr', 'bg_osm', 'cws_sys', 'version_label'))
        self.assertEqual((seen['from'], seen['card']), (b'in', b'drawn'))
        # what the files written over carried is forgotten; the stamp itself is run()'s, mocked here
        self.assertEqual(seen['post'], ['build_poicap-addr', 'cws_sys'])

    def test_a_run_without_the_setting_puts_the_first_tiles_back(self):
        self.background_runs()
        seen = self.background_runs({'background': ''}, card=b'drawn', post=('bg_osm', 'version_label'))
        self.assertEqual((seen.get('from'), seen['card'], seen['post']), (None, b'in', []))

    def test_a_card_with_a_background_and_no_kept_tiles_is_refused(self):
        with self.assertRaises(SystemExit) as e:
            self.background_runs(card=b'drawn', post=('bg_osm',))
        self.assertIn('run from the cards step', str(e.exception))

    def test_a_new_card_forgets_the_kept_tiles(self):
        self.background_runs()
        with mock.patch.object(build, 'run'):
            try:
                self.steps()['cards']()
            except SystemExit:      # run() is mocked, so no card is made
                pass
        self.assertEqual(self.background_runs(card=b'new')['from'], b'new')

    def test_poi_refuses_a_card_that_has_its_background(self):
        import json
        Path(self.out[:-4] + '.manifest.json.partial').write_text(json.dumps(dict(post_steps=[dict(name='bg_osm')])))
        with self.assertRaises(SystemExit) as e:
            self.steps()['poi']()
        self.assertIn('run from the cards step', str(e.exception))

    def test_the_check_holds_the_names_against_the_extract(self):
        tiles = ['B58R080R', 'B60R080R']
        self.assertEqual(build.generate_label_check(self.work, tiles, 'green,water'), [])
        with self.assertRaises(SystemExit) as e:
            build.generate_label_check(self.work, tiles, 'water,names')
        self.assertIn('run from the background step', str(e.exception))
        os.makedirs(self.work + '/bg')
        Path(self.work, 'bg', 'bg.pickle').write_bytes(b'')
        cmd = build.generate_label_check(self.work, tiles, 'water,names')
        at = lambda *p: os.path.join(self.work, *p)
        self.assertEqual(cmd, ['--names', at('bg', 'bg.pickle'), '--tiles', at('check', 'B58R080R.DAT'), at('check', 'B60R080R.DAT'),
                               '--lev', at('check', 'LEV3456R.DAT'), '--before-tiles', at('bg', 'in', 'B58R080R.DAT'),
                               at('bg', 'in', 'B60R080R.DAT'), '--before-lev', at('bg', 'in', 'LEV3456R.DAT')])

    def test_a_name_that_gives_no_label_stops_the_build_at_the_start(self):
        P = clarion_profile.load('iceland')
        out = self.out.replace('IS-150', 'ISL-150')
        naming = dict(P.raw['card_naming'], prefix='ISL')
        for label, stops in ((True, True), (False, False)):
            local = dict(LOCAL, card_naming=naming, build={'version_label': label})
            if stops:
                with self.assertRaises(SystemExit) as e:
                    build.generate_steps(P, P.path, '/b.img', out, self.work, None, self.osm, local, {})
                self.assertIn('no label to derive', str(e.exception))
            else:
                build.generate_steps(P, P.path, '/b.img', out, self.work, None, self.osm, local, {})

    def test_an_area_card_with_a_label_needs_a_name_for_it(self):
        P = clarion_profile.load('finland')
        with self.assertRaises(SystemExit) as e:
            build.area_steps(P, P.path, '/b.img', str(self.d / 'finland.img'), self.work, 'finland', None,
                             local={'build': {'version_label': True}})
        self.assertIn('no label to derive', str(e.exception))
        build.area_steps(P, P.path, '/b.img', str(self.d / 'FI-031-x.img'), self.work, 'finland', None,
                         local={'build': {'version_label': True}})

    def test_label_off_writes_nothing(self):
        with mock.patch.object(build, 'label_card') as lab:
            self.steps({'version_label': False})['label']()
        lab.assert_not_called()


if __name__ == '__main__':
    unittest.main()
