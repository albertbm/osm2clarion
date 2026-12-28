#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A card is made under a .partial name: a new run clears a stale one, never a finished card,
and the cards log is made when missing."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import build
import cardcopy
import clarion_format
import cards_log
import clarion_profile

LOCAL = {'poicap': {'addr_only_default': 'X'}, 'addr': {'poc_streets': {'X': 101}, 'poc_anchor': {'X': 1}}}


class TestStale(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cards = os.path.join(self.tmp.name, 'cards')
        os.makedirs(os.path.join(cards, 'builds'))
        self.out = os.path.join(cards, 'builds', 'IS-200-ZE1-test.img')
        P = clarion_profile.load('iceland')
        work = os.path.join(self.tmp.name, 'work')
        self.plan, self.before = build.generate_steps(P, P.path, '/b.img', self.out, work, None, None, LOCAL, {})

    def tearDown(self):
        self.tmp.cleanup()

    def names(self):
        return [n for n, _ in self.plan]

    def test_a_stale_partial_is_removed(self):
        open(self.out + '.partial', 'w').close()
        open(self.out[:-4] + '.manifest.json.partial', 'w').close()
        self.before(self.names())
        self.assertFalse(os.path.exists(self.out + '.partial'))
        self.assertFalse(os.path.exists(self.out[:-4] + '.manifest.json.partial'))

    def test_a_finished_card_is_refused(self):
        open(self.out, 'w').close()
        with self.assertRaises(SystemExit):
            self.before(self.names())
        self.assertTrue(os.path.exists(self.out))

    def test_a_later_step_needs_the_card_in_progress(self):
        with self.assertRaises(SystemExit):
            self.before(['check'])
        open(self.out + '.partial', 'w').close()
        self.before(['check'])
        self.assertTrue(os.path.exists(self.out + '.partial'))


class TestChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cards = os.path.join(self.tmp.name, 'cards')
        os.makedirs(os.path.join(cards, 'builds'))
        self.out = os.path.join(cards, 'builds', 'IS-200-ZE1-test.img')
        P = clarion_profile.load('iceland')
        plan, _ = build.generate_steps(P, P.path, '/b.img', self.out, os.path.join(self.tmp.name, 'work'),
                                       None, None, LOCAL, {})
        self.plan = plan
        self.check = dict(plan)['check']
        with open(self.out + '.partial', 'wb') as f:
            f.write(b'card')
        self.sha = cardcopy.sha256(self.out + '.partial')

    def tearDown(self):
        self.tmp.cleanup()

    def manifest(self, names, sha=None):
        m = dict(post_steps=[dict(name=n, args='', image_sha256=sha or self.sha) for n in names])
        with open(self.out[:-4] + '.manifest.json.partial', 'w') as f:
            json.dump(m, f)

    def test_a_card_without_the_addr_step_fails(self):
        self.manifest(['poi_apply', 'build_poicap-icons'])
        with self.assertRaises(SystemExit) as e:
            self.check()
        self.assertIn('build_poicap-addr never finished', str(e.exception))
        self.assertFalse(os.path.exists(self.out))

    def test_a_card_the_last_step_did_not_write_fails(self):
        self.manifest(list(build.CHAIN), sha='0' * 64)
        with self.assertRaises(SystemExit) as e:
            self.check()
        self.assertIn('not the image build_poicap-addr wrote', str(e.exception))

    def test_me0_without_consent_fails(self):
        P = clarion_profile.load('iceland')
        out = self.out.replace('ZE1', 'ME0')
        plan, _ = build.generate_steps(P, P.path, '/b.img', out, os.path.join(self.tmp.name, 'work'),
                                       None, None, LOCAL, {})
        with self.assertRaises(SystemExit) as e:
            dict(plan)['consent']()
        self.assertIn('consent_cmd', str(e.exception))
        os.replace(self.out + '.partial', out + '.partial')
        with open(out[:-4] + '.manifest.json.partial', 'w') as f:
            json.dump(dict(post_steps=[dict(name=n, image_sha256=self.sha) for n in build.CHAIN]), f)
        with self.assertRaises(SystemExit) as e:
            dict(plan)['check']()
        self.assertIn('needs the consent step', str(e.exception))

    def test_a_unit_with_no_consent_records_none(self):
        self.manifest([])
        dict(self.plan)['consent']()
        with open(self.out[:-4] + '.manifest.json.partial') as f:
            self.assertEqual(json.load(f)['consent'], 'none')

    def test_the_chain_needs_every_step_that_is_turned_on(self):
        need = build.chain_needed
        self.assertEqual(need(True, '', None, False, False), list(build.CHAIN))
        self.assertEqual(need(True, 'water', 'patch {img}', True, True),
                         [*build.CHAIN, 'bg_osm', 'me0_consent', 'cws_sys', 'version_label'])
        # a card made from another card's map has that card's POI, address and background steps
        self.assertEqual(need(False, 'water', 'patch {img}', True, True), ['me0_consent', 'cws_sys', 'version_label'])
        m = dict(post_steps=[dict(name=n, image_sha256=self.sha) for n in build.CHAIN])
        self.assertEqual(build.chain_problems(m, self.sha, build.CHAIN), [])
        self.assertEqual(build.chain_problems(dict(post_steps=[]), self.sha, []), [])
        self.assertEqual(build.chain_problems(m, self.sha, [*build.CHAIN, 'bg_osm', 'version_label']),
                         ['bg_osm never finished (the background step)', 'version_label never finished (the label step)'])

    def test_the_check_needs_the_background_and_the_label_of_the_profile(self):
        # Iceland sets background and version_label; the test unit has no consent command and no cws_url
        self.manifest(list(build.CHAIN))
        with self.assertRaises(SystemExit) as e:
            self.check()
        self.assertEqual(str(e.exception), 'check failed: bg_osm never finished (the background step); '
                                           'version_label never finished (the label step)')
        self.assertFalse(os.path.exists(self.out))


class TestFinish(TestChain):
    def log(self):
        p = os.path.join(os.path.dirname(os.path.dirname(self.out)), 'CARDS.md')
        with open(p) as f:
            return [l for l in f.read().split('\n') if l.startswith('| 200')]

    def test_a_half_done_rename_is_finished(self):
        with open(self.out[:-4] + '.manifest.json', 'w') as f:
            json.dump({}, f)
        self.check()
        self.assertTrue(os.path.exists(self.out))
        self.assertFalse(os.path.exists(self.out + '.partial'))
        self.assertEqual(len(self.log()), 1)

    def test_a_missing_row_is_added_once(self):
        os.replace(self.out + '.partial', self.out)
        with open(self.out[:-4] + '.manifest.json', 'w') as f:
            json.dump({}, f)
        self.check()
        self.check()
        self.assertEqual(len(self.log()), 1)

    def test_an_existing_card_is_never_replaced(self):
        with open(self.out, 'wb') as f:
            f.write(b'done')
        with self.assertRaises(SystemExit):
            self.check()
        with open(self.out, 'rb') as f:
            self.assertEqual(f.read(), b'done')


class TestCardsLog(unittest.TestCase):
    def test_missing_log_gets_a_header_and_twins_share_a_row(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'CARDS.md')
            cards_log.add(p, 7, 'ZE1', 'x', 'what', os.path.join(d, 'bases', 'b.img'), d)
            cards_log.add(p, 7, 'ZE0', 'x', 'what', os.path.join(d, 'bases', 'b.img'), d)
            with open(p) as f:
                rows = [l for l in f.read().split('\n') if l.startswith('| 007')]
            self.assertEqual(len(rows), 1)
            self.assertIn('| ZE0, ZE1 |', rows[0])
            self.assertIn('Base `bases/b.img`', rows[0])


class TestPointSkip(unittest.TestCase):
    def test_a_qy8_profile_keeps_the_cards_poi_files_when_point_is_off(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            P = clarion_profile.load('finland')
            P.fmt = clarion_format.get('x08-03')
            P.build['point'] = False
            plan = dict(build.area_steps(P, P.path, '/b.img', os.path.join(d, 'o.img'), d, 'finland', None))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                plan['point']()
            self.assertIn('keeps its POI files', buf.getvalue())

    def test_a_qy8_europe_profile_dispatches_poi_point_rebuild_by_country(self):
        import unittest.mock
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, 'b.img')
            osm = os.path.join(d, 'x.osm.pbf')
            Path(base).write_bytes(b'x')
            Path(osm).write_bytes(b'x')
            st = os.stat(base)
            os.makedirs(os.path.join(d, 'factory'))
            Path(d, 'factory', '.base').write_text('%s %d %d' % (base, st.st_size, st.st_mtime_ns))
            P = clarion_profile.load('finland')
            P.fmt = clarion_format.get('x08-03')
            P.build['point'] = True
            plan = dict(build.area_steps(P, P.path, base, os.path.join(d, 'o.img'), d, 'finland', osm))
            seen = []
            with unittest.mock.patch.object(build, 'run', lambda *a, **kw: seen.append([str(x) for x in a])):
                plan['point']()
            self.assertEqual(len(seen), 2)
            self.assertTrue(seen[0][0].endswith('extract_pois.py'))
            self.assertTrue(seen[1][0].endswith('poi_point.py'))
            self.assertEqual(seen[1][1], 'rebuild')
            self.assertIn('--country', seen[1])
            self.assertIn(str(P.country), seen[1])
            self.assertNotIn('--file', seen[1])


class TestAreaFinished(unittest.TestCase):
    def steps(self, d, **kw):
        P = clarion_profile.load('finland')
        out = os.path.join(d, 'o.img')
        Path(out).write_bytes(b'done')
        Path(out + '.partial').write_bytes(b'new')
        return dict(build.area_steps(P, P.path, os.path.join(d, 'b.img'), out, d, 'finland', None, **kw)), out

    def test_the_check_does_not_write_over_a_finished_card(self):
        with tempfile.TemporaryDirectory() as d:
            plan, out = self.steps(d)
            for step in ('card', 'check'):
                Path(d, 'b.img').write_bytes(b'x')
                with self.assertRaises(SystemExit) as e:
                    plan[step]()
                self.assertIn('already exists; pass --replace', str(e.exception))
            self.assertEqual(Path(out).read_bytes(), b'done')

    def test_replace_lets_the_steps_go_on(self):
        with tempfile.TemporaryDirectory() as d:
            plan, out = self.steps(d, replace=True)
            for step in ('card', 'check'):
                Path(d, 'b.img').write_bytes(b'x')
                Path(out + '.partial').write_bytes(b'new')
                # stopped further on, by the files no step of this test made
                with self.assertRaises((SystemExit, OSError)) as e:
                    plan[step]()
                self.assertNotIn('already exists', str(e.exception))


class TestAreaStripScope(unittest.TestCase):
    def test_tiles_outside_the_cells_are_copied_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            P = clarion_profile.load('finland')
            P.fmt = clarion_format.get('x08-03')
            base = os.path.join(d, 'b.img')
            Path(base).write_bytes(b'x')
            cells = P.areas['finland']['cells']
            fac = os.path.join(d, 'factory')
            os.makedirs(fac)
            for n in ('B28R070R', cells[0], 'LEV3456R'):
                Path(fac, n + '.DAT').write_bytes(n.encode())
            st = os.stat(base)
            Path(fac, '.base').write_text('%s %d %d' % (base, st.st_size, st.st_mtime_ns))
            os.makedirs(os.path.join(d, 'MAPAL001'))
            plan = dict(build.area_steps(P, P.path, base, os.path.join(d, 'o.img'), d, 'finland', None))
            seen = []
            old = build.run
            build.run = lambda *a: seen.append(a)
            try:
                plan['strip']()
            finally:
                build.run = old
            args = seen[0]
            self.assertEqual(Path(d, 'MAPAL001', 'B28R070R.DAT').read_bytes(), b'B28R070R')
            self.assertFalse(Path(d, 'MAPAL001', cells[0] + '.DAT').exists())
            self.assertEqual(args[args.index('--cells') + 1], ','.join(cells))
            tiles = [a for a in args if a.startswith(fac)]
            self.assertEqual(sorted(os.path.basename(t) for t in tiles), sorted([cells[0] + '.DAT', 'LEV3456R.DAT']))


class TestProfileCopyPaths(unittest.TestCase):
    def test_the_copy_reads_relative_paths_where_the_profile_did(self):
        P = clarion_profile.load('finland')
        self.assertFalse(P.cells, 'the copy is only made for a profile that lists no cells')
        old = build.card_tiles
        build.card_tiles = lambda base: list(P.areas['finland']['cells'])
        self.addCleanup(setattr, build, 'card_tiles', old)
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            P2, prof = build.profile_with_cells(P, P.path, '/b.img', d)
            self.assertTrue(prof.startswith(d))
            self.assertEqual(P2.cells, P.areas['finland']['cells'])
            self.assertEqual(P2.osm, P.osm)
            self.assertEqual(P2.resolve(P2.raw['data']['addresses']), P.resolve(P.raw['data']['addresses']))
            self.assertEqual(clarion_profile.load(prof).resolve('build/x.csv'), P.resolve('build/x.csv'))
            with self.assertRaises(SystemExit) as e:
                build.load_local(P2, 'local/none.toml')
            self.assertIn(P.resolve('local/none.toml'), str(e.exception))


class TestAreaCoarseScope(unittest.TestCase):
    def test_the_coarse_step_names_the_areas_cells(self):
        with tempfile.TemporaryDirectory() as d:
            P = clarion_profile.load('finland')
            plan = dict(build.area_steps(P, P.path, '/b.img', os.path.join(d, 'o.img'), d, 'jyvaskyla', None))
            seen = []
            old = build.run
            def run(*args):
                seen.append(args)
                Path(args[-2]).write_bytes(b'coarse roads')
            build.run = run
            Path(d, 'MAPAL001').mkdir()
            try:
                plan['coarse']()
            finally:
                build.run = old
            args = seen[0]
            self.assertIn('lev_add_roads.py', args[0])
            self.assertEqual(args[args.index('--cells') + 1], ','.join(P.areas['jyvaskyla']['cells']))

            self.assertEqual(Path(d, 'MAPAL001', 'LEV3456R.DAT').read_bytes(), b'coarse roads')

class TestCloneMakesFolder(unittest.TestCase):
    def test_parent_folder_is_created(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, 'a.img')
            Path(src).write_bytes(b'x')
            dst = os.path.join(d, 'new', 'deeper', 'b.img')
            cardcopy.clone(src, dst)
            self.assertEqual(Path(dst).read_bytes(), b'x')


class TestAreaRoadsStep(unittest.TestCase):
    def test_the_road_set_is_split_once_and_each_cell_reads_its_own_ways(self):
        with tempfile.TemporaryDirectory() as d:
            P = clarion_profile.load('finland')
            plan = dict(build.area_steps(P, P.path, '/b.img', os.path.join(d, 'o.img'), d, 'finland', None))
            cells = P.areas['finland']['cells']
            one, many = [], []

            def run(*args, **_kw):
                one.append(args)
                # --split DIR CELL,CELL roads.json leaves each cell its ways
                for c in args[args.index('--split') + 2].split(','):
                    Path(args[args.index('--split') + 1], c + '.ways.json').write_text('{}')

            def run_many(cmds, jobs, gb=None):
                many.extend(cmds)
                for c in cmds:
                    self.assertTrue(os.path.exists(c[-1]), c[-1])
            old = build.run, build.run_many
            build.run, build.run_many = run, run_many
            try:
                plan['roads']()
            finally:
                build.run, build.run_many = old
            self.assertEqual(len(one), 1)
            self.assertEqual(one[0][one[0].index('--split') + 2], ','.join(cells))
            self.assertEqual([c[-2] for c in many], cells)
            self.assertEqual([os.path.basename(c[-1]) for c in many], [c + '.ways.json' for c in cells])
            # the flags of the split and of the cells are the same but for what a cell alone writes
            flags = lambda a: [x for x in a[1:a.index('--split')]]
            for c in many:
                self.assertEqual([x for x in c[1:len(flags(one[0])) + 1]], flags(one[0]))
            self.assertEqual([n for n in os.listdir(d) if n.endswith('.ways.json')], [])


if __name__ == '__main__':
    unittest.main()


class TestLocalBuildTable(unittest.TestCase):
    def test_the_local_files_signposts_reaches_the_cards_step(self):
        from unittest import mock
        P = clarion_profile.load('iceland')
        seen = {}
        for flag in (True, False):
            with tempfile.TemporaryDirectory() as t:
                out = os.path.join(t, 'cards', 'builds', 'IS-200-ZE1-test.img')
                local = dict(LOCAL, build={'signposts': flag})
                plan, _ = build.generate_steps(P, P.path, '/b.img', out, os.path.join(t, 'work'), None, None, local, {})
                with mock.patch.object(build, 'run', lambda *a, **k: seen.update(cmd=a)), \
                        contextlib.suppress(SystemExit):
                    dict(plan)['cards']()
                seen[flag] = '--signposts' in seen['cmd']
        self.assertEqual((seen[True], seen[False]), (True, False))
