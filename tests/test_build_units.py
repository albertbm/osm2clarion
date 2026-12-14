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

    def test_help_exits_zero_and_names_units(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'build.py'), '--help'], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        self.assertIn('--units', r.stdout)


if __name__ == '__main__':
    unittest.main()
