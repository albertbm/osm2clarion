# SPDX-License-Identifier: GPL-3.0-or-later
"""--units: per-unit names, bases from the local file, and one build.py per card."""
import os, subprocess, sys, tempfile, unittest, unittest.mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import build
import clarion_profile

LOCAL = '''
[units.ZE0]
base = "%(d)s/ze0.img"
[units.ZE1]
icode = "%(d)s/svc.img"
[units.ME0]
base = "%(d)s/me0.img"
'''


class TestUnits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        for n in ('ze0', 'ze1', 'me0'):
            open(os.path.join(self.d, n + '.img'), 'wb').close()
        self.local = os.path.join(self.d, 'local.toml')
        with open(self.local, 'w') as f:
            f.write(LOCAL % {'d': self.d})
        self.P = clarion_profile.load('iceland')
        self.out = os.path.join(self.d, 'builds', 'IS-139-{unit}-x.img')
        self.args = {'local': self.local, 'out': self.out, 'base': os.path.join(self.d, 'ze1.img')}

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, units, **kw):
        return build.unit_plan(self.P, dict(self.args, **kw), units)

    def test_placeholder_and_bases(self):
        p = self.plan(['ZE1', 'ZE0', 'ME0'])
        self.assertEqual([x[0] for x in p], ['ZE1', 'ZE0', 'ME0'])
        self.assertEqual([os.path.basename(x[2]) for x in p],
                         ['IS-139-ZE1-x.img', 'IS-139-ZE0-x.img', 'IS-139-ME0-x.img'])
        self.assertEqual([os.path.basename(x[1]) for x in p], ['ze1.img', 'ze0.img', 'me0.img'])

    def test_name_derived_without_placeholder(self):
        p = self.plan(['ZE1', 'ME0'], out=os.path.join(self.d, 'builds', 'IS-139-ZE0-x.img'))
        self.assertEqual([os.path.basename(x[2]) for x in p], ['IS-139-ZE1-x.img', 'IS-139-ME0-x.img'])

    def test_work_is_a_parent_per_card(self):
        p = self.plan(['ZE1', 'ZE0'], work='/w')
        self.assertEqual([x[3] for x in p], ['/w/IS-139-ZE1-x', '/w/IS-139-ZE0-x'])

    def test_refusals(self):
        no_base = {k: v for k, v in self.args.items() if k != 'base'}
        for units, args in ((['ZE0', 'ZE0'], {}), (['XX'], {}), ([], {}), (['ZE1'], no_base),
                            (['ZE1'], {'out': os.path.join(self.d, 'IS-1-x.img')})):
            with self.assertRaises(SystemExit, msg=units):
                build.unit_plan(self.P, dict(self.args, **args) if args is not no_base else no_base, units)

    def test_existing_card_is_refused(self):
        os.makedirs(os.path.join(self.d, 'builds'))
        open(os.path.join(self.d, 'builds', 'IS-139-ME0-x.img'), 'wb').close()
        with self.assertRaises(SystemExit):
            self.plan(['ZE1', 'ME0'])

    def test_one_build_per_unit_first_in_full(self):
        calls = []
        argv = ['build.py', '--profile', 'iceland', '--units', 'ZE1,ZE0,ME0', '--out', self.out, '--local', self.local,
                '--base', self.args['base'], '--work', '/w', '--what', 'w']
        with unittest.mock.patch.object(sys, 'argv', argv), \
                unittest.mock.patch.object(subprocess, 'run', lambda c: calls.append(c) or subprocess.CompletedProcess(c, 0)):
            build.main()
        self.assertEqual(len(calls), 3)
        first = calls[0][calls[0].index('--out') + 1]
        self.assertNotIn('--restamp-from', calls[0])
        for c in calls[1:]:
            self.assertEqual(c[c.index('--restamp-from') + 1], first)
            self.assertNotIn('--units', c)
        self.assertEqual([c[c.index('--base') + 1] for c in calls[1:]],
                         [os.path.join(self.d, 'ze0.img'), os.path.join(self.d, 'me0.img')])

    def test_restamp_from_puts_an_earlier_card_on_every_unit(self):
        calls = []
        src = os.path.join(self.d, 'IS-138-ZE1-x.img')
        open(src, 'wb').close()
        argv = ['build.py', '--profile', 'iceland', '--units', 'ZE0,ME0', '--out', self.out, '--local', self.local,
                '--restamp-from', src]
        with unittest.mock.patch.object(sys, 'argv', argv), \
                unittest.mock.patch.object(subprocess, 'run', lambda c: calls.append(c) or subprocess.CompletedProcess(c, 0)):
            build.main()
        self.assertEqual([c[c.index('--restamp-from') + 1] for c in calls], [src, src])
        self.assertEqual([c[c.index('--base') + 1] for c in calls],
                         [os.path.join(self.d, 'ze0.img'), os.path.join(self.d, 'me0.img')])

    def test_restamp_from_a_missing_card_is_refused_before_any_card(self):
        calls = []
        argv = ['build.py', '--profile', 'iceland', '--units', 'ZE0', '--out', self.out, '--local', self.local,
                '--restamp-from', os.path.join(self.d, 'none.img')]
        with unittest.mock.patch.object(sys, 'argv', argv), \
                unittest.mock.patch.object(subprocess, 'run', lambda c: calls.append(c) or subprocess.CompletedProcess(c, 0)), \
                self.assertRaises(SystemExit):
            build.main()
        self.assertEqual(calls, [])

    def test_stops_at_a_failed_unit(self):
        calls = []
        argv = ['build.py', '--profile', 'iceland', '--units', 'ZE1,ZE0', '--out', self.out, '--local', self.local,
                '--base', self.args['base']]
        with unittest.mock.patch.object(sys, 'argv', argv), \
                unittest.mock.patch.object(subprocess, 'run', lambda c: calls.append(c) or subprocess.CompletedProcess(c, 3)), \
                self.assertRaises(SystemExit):
            build.main()
        self.assertEqual(len(calls), 1)

    def test_per_card_flags_are_refused(self):
        argv = ['build.py', '--profile', 'iceland', '--units', 'ZE1', '--out', self.out, '--only', 'check']
        with unittest.mock.patch.object(sys, 'argv', argv), self.assertRaises(SystemExit):
            build.main()

    def test_a_flag_generate_mode_does_not_read_is_refused_before_any_card(self):
        calls = []
        argv = ['build.py', '--profile', 'iceland', '--units', 'ZE1,ZE0', '--out', self.out, '--local', self.local,
                '--base', self.args['base'], '--addresses', 'a.csv']
        with unittest.mock.patch.object(sys, 'argv', argv), \
                unittest.mock.patch.object(subprocess, 'run', lambda c: calls.append(c) or subprocess.CompletedProcess(c, 0)), \
                self.assertRaises(SystemExit) as e:
            build.main()
        self.assertEqual(calls, [])
        self.assertIn('--addresses', str(e.exception))

    def test_help_exits_zero_and_names_units(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'build.py'), '--help'], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        self.assertIn('--units', r.stdout)


class TestModeFlags(unittest.TestCase):
    """A flag the profile's mode does not read stops the build instead of being ignored."""

    def run_main(self, *argv):
        with unittest.mock.patch.object(sys, 'argv', ['build.py', *argv]), \
                unittest.mock.patch.object(build, 'need_deps', lambda: self.fail('the build went on')):
            build.main()

    def test_area_mode_refuses_the_generate_flags(self):
        for flag in ('--what', '--prev', '--stage', '--write', '--map-from', '--restamp-from'):
            with self.assertRaises(SystemExit, msg=flag) as e:
                self.run_main('--profile', 'finland', '--base', 'b.img', '--out', 'o.img', flag, 'x')
            self.assertIn(flag, str(e.exception))
            self.assertIn('area', str(e.exception))

    def test_generate_mode_refuses_the_area_flags(self):
        for flag in ('--addresses', '--addr-area'):
            with self.assertRaises(SystemExit, msg=flag) as e:
                self.run_main('--profile', 'iceland', '--base', 'b.img', '--out', 'o.img', flag, 'x')
            self.assertIn(flag, str(e.exception))

    def test_settings_a_build_kind_does_not_read_are_listed(self):
        ice, fin = clarion_profile.load('iceland'), clarion_profile.load('finland')
        self.assertEqual(build.unread_settings('generate', ice.raw, {'data': {'pbf': 'x'}, 'roads': {'speed_unit': 'mph'}}), [])
        self.assertEqual(build.unread_settings('generate', ice.raw, {'grid': {}, 'roads': {'speed_unit': 'mph', 'coarse_classes': []},
                                                                    'build': {'keep_names': True, 'map_letters': 'pl'}}),
                         ["the local file's [grid], [roads] coarse_classes, [build] map_letters: not read in generate mode, "
                          'which takes them from the profile file alone',
                          '[build] keep_names: read in area mode only; this generate build does nothing with it'])
        self.assertEqual(build.unread_settings('area', fin.raw, {'cws_url': 'x', 'build': {'background': 'water'}}), [])
        self.assertEqual(build.unread_settings('area', fin.raw, {'addr': {'source': 'osm'}, 'build': {'landuse': 'x'},
                                                                 'units': {'ME0': {'consent_cmd': 'x'}}}),
                         ["the local file's [addr]: not read in area mode, which takes it from the profile file alone",
                          '[build] landuse: read in generate mode only; this area build does nothing with it',
                          '[units.ME0] consent: area mode has no consent step'])

    def test_the_shipped_profiles_set_nothing_their_kind_ignores(self):
        for name in ('iceland', 'finland', 'sweden', 'norway', 'denmark', 'poland'):
            P = clarion_profile.load(name)
            self.assertEqual(build.unread_settings(build.build_mode(P), P.raw, {}), [], name)

    def test_a_joined_country_is_told_whose_settings_its_cells_get(self):
        notes = build.lead_settings(('finland', {'keep_names': True, 'sec4': True}),
                                    [('sweden', {'keep_names': False, 'sec4': True, 'background': 'water', 'jobs': 4})])
        self.assertEqual(notes, ["sweden sets [build] keep_names to false; the cells are built with finland's, true",
                                 "sweden sets [build] background to \"water\"; the cells are built with finland's, nothing"])

    def test_a_missing_local_file_of_the_profile_is_said(self):
        import contextlib, io
        P = clarion_profile.load('iceland')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), unittest.mock.patch.object(os.path, 'exists', lambda p: False):
            build.setting_notes('generate', P, {}, None)
        self.assertEqual(buf.getvalue(), "note: the profile's local file local/iceland.toml is not there; the build goes on without it\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), unittest.mock.patch.object(os.path, 'exists', lambda p: False):
            build.setting_notes('generate', P, {}, 'given.toml')
        self.assertEqual(buf.getvalue(), '')

    def test_replace_is_for_area_mode(self):
        for extra in ((), ('--units', 'ZE1')):
            with self.assertRaises(SystemExit) as e:
                self.run_main('--profile', 'iceland', '--base', 'b.img', '--out', 'o.img', '--replace', *extra)
            self.assertIn('--replace', str(e.exception))

    def test_flags_both_modes_read_pass(self):
        build.check_flags('area', {'base': 'b', 'out': 'o', 'work': 'w', 'osm': 'x', 'area': 'a', 'local': 'l',
                                   'addresses': 'c', 'addr-area': 't', 'from': 's', 'only': 's'})
        build.check_flags('generate', {'base': 'b', 'out': 'o', 'work': 'w', 'osm': 'x', 'area': 'a', 'local': 'l',
                                       'what': 'w', 'prev': 'p', 'stage': 's', 'write': 'lev', 'map-from': 'm',
                                       'restamp-from': 'r', 'from': 's', 'only': 's'})


if __name__ == '__main__':
    unittest.main()
