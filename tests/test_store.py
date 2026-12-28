import errno
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import fa_encode
import store
import store_build


class StepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, 'countries', '246')
        self.runs = 0

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, text='roads'):
        def fn(part):
            self.runs += 1
            with open(os.path.join(part, 'roads.json'), 'w') as f:
                f.write(text)
        return fn

    def test_same_key_reuses(self):
        store.step(self.dir, 'roads', 'k1', ['roads.json'], self.make(), say=lambda *_: None)
        store.step(self.dir, 'roads', 'k1', ['roads.json'], self.make(), say=lambda *_: None)
        self.assertEqual(self.runs, 1)
        self.assertFalse(os.path.exists(os.path.join(self.dir, '.part-roads')))

    def test_new_key_runs_again(self):
        store.step(self.dir, 'roads', 'k1', ['roads.json'], self.make('a'))
        store.step(self.dir, 'roads', 'k2', ['roads.json'], self.make('b'))
        self.assertEqual(self.runs, 2)
        with open(os.path.join(self.dir, 'roads.json')) as f:
            self.assertEqual(f.read(), 'b')
        self.assertEqual(store.read_stamp(self.dir, 'roads')['key'], 'k2')

    def test_killed_step_leaves_no_stamp(self):
        def dies(part):
            with open(os.path.join(part, 'roads.json'), 'w') as f:
                f.write('half')
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            store.step(self.dir, 'roads', 'k1', ['roads.json'], dies)
        self.assertFalse(store.done(self.dir, 'roads', 'k1'))
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'roads.json')))
        store.step(self.dir, 'roads', 'k1', ['roads.json'], self.make())
        self.assertEqual(self.runs, 1)
        self.assertTrue(store.done(self.dir, 'roads', 'k1'))

    def test_failed_rerun_drops_the_old_stamp(self):
        store.step(self.dir, 'roads', 'k1', ['roads.json'], self.make())
        with self.assertRaises(RuntimeError):
            store.step(self.dir, 'roads', 'k2', ['roads.json'], lambda part: (_ for _ in ()).throw(RuntimeError()))
        self.assertFalse(store.done(self.dir, 'roads', 'k1'))
        self.assertFalse(store.done(self.dir, 'roads', 'k2'))

    def test_changed_file_is_not_done(self):
        store.step(self.dir, 'roads', 'k1', ['roads.json'], self.make('abc'))
        with open(os.path.join(self.dir, 'roads.json'), 'w') as f:
            f.write('ab')
        self.assertFalse(store.done(self.dir, 'roads', 'k1'))

    def test_missing_output_stops(self):
        with self.assertRaises(SystemExit):
            store.step(self.dir, 'roads', 'k1', ['roads.json', 'turns.json'], self.make())
        self.assertIsNone(store.read_stamp(self.dir, 'roads'))


class ReplaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.a, self.b = (os.path.join(self.tmp.name, n) for n in 'ab')

    def tearDown(self):
        self.tmp.cleanup()

    def busy(self, n):
        """os.replace that says EBUSY n times, then works."""
        real = os.replace
        left = [n]
        def fake(src, dst):
            if left[0]:
                left[0] -= 1
                raise OSError(errno.EBUSY, 'busy')
            return real(src, dst)
        return fake

    def test_busy_then_works(self):
        for p, t in ((self.a, 'new'), (self.b, 'old')):
            with open(p, 'w') as f: f.write(t)
        with mock.patch('os.replace', self.busy(2)), mock.patch('time.sleep'):
            store.replace(self.a, self.b)
        with open(self.b) as f:
            self.assertEqual(f.read(), 'new')

    def test_busy_but_same_bytes(self):
        for p in (self.a, self.b):
            with open(p, 'w') as f: f.write('same')
        with mock.patch('os.replace', self.busy(99)), mock.patch('time.sleep'):
            store.replace(self.a, self.b)
        self.assertFalse(os.path.exists(self.a))

    def test_busy_for_good_raises(self):
        for p, t in ((self.a, 'new'), (self.b, 'old')):
            with open(p, 'w') as f: f.write(t)
        with mock.patch('os.replace', self.busy(99)), mock.patch('time.sleep'):
            with self.assertRaises(OSError):
                store.replace(self.a, self.b)

    def test_publish_skips_identical(self):
        for p in (self.a, self.b):
            with open(p, 'w') as f: f.write('same')
        t = os.stat(self.b).st_mtime_ns
        with mock.patch('shutil.copyfile') as cp:
            store.publish(self.a, self.b)
        cp.assert_not_called()
        self.assertEqual(os.stat(self.b).st_mtime_ns, t)


class KeyTest(unittest.TestCase):
    def test_key_is_order_free_for_tables(self):
        self.assertEqual(store.key({'a': 1, 'b': 2}), store.key({'b': 2, 'a': 1}))
        self.assertNotEqual(store.key([1, 2]), store.key([2, 1]))

    def test_a_key_holds_the_file_that_writes_the_command_lines(self):
        # a changed flag of osm_roads.py is an edit of store_build.py, and must make the roads again
        files = [os.path.basename(p) for p in store_build.code_files('osm_roads.py')]
        self.assertIn('osm_roads.py', files)
        self.assertIn('store_build.py', files)
        self.assertIn('store.py', files)

    def test_imports_follow_tools(self):
        files = [os.path.basename(p) for p in store_build.imports_of([store_build.tool('roads_join.py')])]
        self.assertIn('roads_join.py', files)
        files = [os.path.basename(p) for p in store_build.imports_of([store_build.tool('rd_build.py')])]
        self.assertIn('fa_encode.py', files)


class Profile:
    def __init__(self, name, iso, cells):
        self.name, self.country, self.cells = name, iso, cells
        self.areas = {name: dict(relations=[iso], cells=cells)}
        self.raw = {'build': {}}
        self.level5_share = None
        self.assumed_speeds, self.avoid_4wd_roads = None, False
        self.fmt = mock.Mock(refer_v5=True)
        self.fmt.name = 'x08-02'


CELL = dict(A='B58R050R', B='B60R050R', C='B68R050R')


class CellKeyTest(unittest.TestCase):
    """A cell's key holds the products of its own countries only."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pbf = {}
        for n in ('fi', 'se', 'no'):
            self.pbf[n] = os.path.join(self.tmp.name, n + '.osm.pbf')
            with open(self.pbf[n], 'w') as f: f.write(n)

    def tearDown(self):
        self.tmp.cleanup()

    def country(self, n, iso, cells):
        return store_build.Country(Profile(n, iso, [CELL[c] for c in cells]), 'p', self.pbf[n], None, {}, None, self.tmp.name)

    def cells(self, countries, plan=None):
        lead = dict(prof='p', B={}, cfg={}, iso=246, fmt=None)
        path = os.path.join(self.tmp.name, 'ferries.json')
        with open(path, 'w') as f: json.dump(plan or dict(water=[], gone=[]), f)
        return {c: store_build.Cell(CELL[c], countries, lead, self.tmp.name, self.tmp.name, 'base', path).key()
                for c in ('A', 'B', 'C') if any(CELL[c] in q.cells for q in countries)}

    def test_ferry_decision_touches_its_cells_only(self):
        fi, se = self.country('fi', 246, ['A', 'B']), self.country('se', 752, ['B', 'C'])
        before = self.cells([fi, se])
        # a dropped piece in the far north, near C (lat 69.3 up) and nowhere near A or B
        gone = [[1, [20.0, 72.0], [20.5, 72.2], [20.0, 72.0, 20.5, 72.2]]]
        after = self.cells([fi, se], dict(water=[], gone=gone))
        self.assertEqual(before['A'], after['A'])
        self.assertEqual(before['B'], after['B'])
        self.assertNotEqual(before['C'], after['C'])

    def test_cell_without_the_plan_is_refused(self):
        fi = self.country('fi', 246, ['A'])
        cell = store_build.Cell(CELL['A'], [fi], dict(prof='p', B={}, cfg={}, iso=246, fmt=None),
                                self.tmp.name, self.tmp.name, 'base', os.path.join(self.tmp.name, 'none.json'))
        with self.assertRaises(SystemExit):
            cell.key()

    def test_new_country_touches_its_cells_only(self):
        fi, se = self.country('fi', 246, ['A', 'B']), self.country('se', 752, ['B'])
        before = self.cells([fi, se])
        no = self.country('no', 578, ['C'])
        after = self.cells([fi, se, no])
        self.assertEqual(before['A'], after['A'])
        self.assertEqual(before['B'], after['B'])

    def test_changed_extract_touches_its_cells_only(self):
        fi, se = self.country('fi', 246, ['A', 'B']), self.country('se', 752, ['B', 'C'])
        before = self.cells([fi, se])
        with open(self.pbf['se'], 'w') as f: f.write('newer')
        se = self.country('se', 752, ['B', 'C'])
        after = self.cells([fi, se])
        self.assertEqual(before['A'], after['A'])
        self.assertNotEqual(before['B'], after['B'])
        self.assertNotEqual(before['C'], after['C'])

    def test_unbuilt_country_is_refused(self):
        fi = self.country('fi', 246, ['A'])
        with self.assertRaises(SystemExit):
            fi.need('roads')


class CutOffListTest(unittest.TestCase):
    def test_the_roads_product_keeps_the_extracts_cut_off_parts(self):
        # drive_check.py leaves an end on such a part to the parts rule, as in a one-country build
        with tempfile.TemporaryDirectory() as tmp:
            pbf = os.path.join(tmp, 'fi.osm.pbf')
            with open(pbf, 'w') as f: f.write('fi')
            q = store_build.Country(Profile('fi', 246, ['B58R050R']), 'p', pbf, None, {}, None, tmp)
            ran, steps = [], {}
            with mock.patch.object(store, 'step', lambda d, name, key, files, fn: steps.update({name: (files, fn)})), \
                 mock.patch.object(store, 'write'):
                q.steps(lambda *cmd: ran.append(cmd))()
            files, fn = steps['roads']
            self.assertIn('cut_off.json', files)
            fn('part')
            cmd = next(c for c in ran if c[0].endswith('osm_roads.py'))
            self.assertEqual(cmd[cmd.index('--cut-off') + 1], os.path.join('part', 'cut_off.json'))
            self.assertIn('--cut-at-border', cmd)


class CountryOnlyTest(unittest.TestCase):
    """--only country.NAME reads nothing of the recipe's other countries, nor the base card."""

    def test_one_country_without_the_others(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
        import build
        with tempfile.TemporaryDirectory() as tmp:
            pbf = os.path.join(tmp, 'dk.osm.pbf')
            with open(pbf, 'w') as f: f.write('dk')
            recipe = os.path.join(tmp, 'r.toml')
            with open(recipe, 'w') as f:
                f.write('base = "missing.img"\nstore = "store"\n'
                        '[[country]]\nprofile = "fi"\nosm = "missing.osm.pbf"\n'
                        '[[country]]\nprofile = "dk"\nosm = "dk.osm.pbf"\n')
            def load(name):
                Q = Profile(name, {'fi': 246, 'dk': 208}[name], ['A'])
                Q.path, Q.osm, Q.build = name + '.toml', None, {'mode': 'area'}
                return Q
            ran = []
            with mock.patch.object(build.clarion_profile, 'load', load), \
                 mock.patch.object(build, 'need_deps'), \
                 mock.patch.object(store_build.Country, 'steps', lambda q, run: lambda: ran.append(q.iso)):
                build.build_recipe(['--recipe', recipe, '--only', 'country.dk', '--work', os.path.join(tmp, 'w')])
            self.assertEqual(ran, [208])
            with self.assertRaises(SystemExit):
                with mock.patch.object(build.clarion_profile, 'load', load):
                    build.build_recipe(['--recipe', recipe, '--only', 'country.se', '--work', os.path.join(tmp, 'w')])


class RecipeChecksTest(unittest.TestCase):
    """The start checks of a recipe read a profile that is not in profiles/, as `build.py init` writes it."""

    def test_the_profile_file_is_passed(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
        import build
        class Stop(Exception):
            pass
        with tempfile.TemporaryDirectory() as tmp:
            recipe = os.path.join(tmp, 'r.toml')
            with open(recipe, 'w') as f:
                f.write('base = "missing.img"\nstore = "store"\n'
                        '[[country]]\nprofile = "nowhere.profile.toml"\nosm = "nowhere.osm.pbf"\n')
            path = os.path.join(tmp, 'nowhere.profile.toml')
            Q = Profile('nowhere', 208, ['A'])
            Q.path, Q.osm, Q.build, Q.raw = path, None, {'mode': 'area'}, {}
            seen = []
            def checks(profile, args):
                seen.append(profile)
                raise Stop
            with mock.patch.object(build.clarion_profile, 'load', lambda name: Q), \
                 mock.patch.object(build, 'profile_with_cells', lambda Q, p, base, work: (Q, path)), \
                 mock.patch.object(build, 'need_deps'), \
                 mock.patch.object(build, 'start_checks', checks), \
                 self.assertRaises(Stop):
                build.build_recipe(['--recipe', recipe, '--out', os.path.join(tmp, 'o.img'),
                                    '--work', os.path.join(tmp, 'w')])
            self.assertEqual(seen, [path])


class WayLevelsTest(unittest.TestCase):
    def tearDown(self):
        fa_encode.WAY_LEVELS = None

    def test_joined_takes_most_levels(self):
        got = fa_encode.joined_way_levels([[[1, [4]], [2, [5, 4]]], [[1, [5, 4]], [3, [4]]]])
        self.assertEqual(got, {1: (5, 4), 2: (5, 4), 3: (4,)})

    def test_way_levels_rule_over_the_pick(self):
        fa_encode.WAY_LEVELS = {7: (4,)}
        self.assertEqual(fa_encode.coarse_levels('motorway', 'E4', None, 7), (4,))
        self.assertEqual(fa_encode.coarse_levels('motorway', 'E4', None, 8), ())
        self.assertEqual(fa_encode.coarse_levels('loop:motorway_link', None, None, 7), ())

    def test_state_round_trip(self):
        fa_encode.WAY_LEVELS = {7: (5, 4)}
        state = json.loads(json.dumps(fa_encode.level5_state()))
        fa_encode.WAY_LEVELS = None
        fa_encode.level5_state(state)
        self.assertEqual(fa_encode.WAY_LEVELS, {7: (5, 4)})


if __name__ == '__main__':
    unittest.main()


class SideBySideTest(unittest.TestCase):
    def test_cells_become_one_step(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
        import build
        f = lambda: None
        plan = [('factory', f), ('country.fi', f), ('cell.A', f), ('cell.B', f), ('join', f), ('check', f)]
        got = build.cells_side_by_side(plan, None, ['b'], 2)
        self.assertEqual([n for n, _ in got], ['factory', 'country.fi', 'cells A,B', 'join', 'check'])
        got = build.cells_side_by_side(plan, 'cell.B', ['b'], 2)
        self.assertEqual([n for n, _ in got], ['cells B', 'join', 'check'])
        with mock.patch.object(build, 'run_many') as rm:
            got[0][1]()
        self.assertEqual(rm.call_args[0][0], [['b', '--only', 'cell.B']])
        with self.assertRaises(SystemExit):
            build.cells_side_by_side(plan, 'nope', ['b'], 2)
