#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A generate build's card checks run side by side, one at a time where only one job fits, and
card_verify, which writes the manifest, only once they have all passed."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import build
import cards_log
import clarion_profile

LOCAL = {'poicap': {'addr_only_default': 'X'}, 'addr': {'poc_streets': {'X': 101}, 'poc_anchor': {'X': 1}}}
TOOLS = ['card_check.py', 'drive_check.py', 'poi_check.py', 'label_check.py']


class TestChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cards = os.path.join(self.tmp.name, 'cards')
        os.makedirs(os.path.join(cards, 'builds'))
        self.out = os.path.join(cards, 'builds', 'IS-200-ZE1-test.img')
        P = clarion_profile.load('iceland')
        plan, _ = build.generate_steps(P, P.path, '/b.img', self.out, os.path.join(self.tmp.name, 'work'),
                                       None, None, LOCAL, {})
        self.check = dict(plan)['check']
        with open(self.out + '.partial', 'wb') as f:
            f.write(b'card')
        with open(self.out[:-4] + '.manifest.json.partial', 'w') as f:
            json.dump({}, f)
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, jobs, fail=False):
        def run(*args, env=None):
            self.calls.append(('run', os.path.basename(str(args[1]))))

        def run_many(cmds, jobs, gb=None, env=None):
            self.calls.append(('run_many', [os.path.basename(c[1]) for c in cmds], gb, env['PYTHONIOENCODING']))
            if fail:
                raise subprocess.CalledProcessError(1, cmds[1])

        with mock.patch.object(build, 'run', run), mock.patch.object(build, 'run_many', run_many), \
                mock.patch.object(build, 'jobs_for', lambda B, n, gb=None: jobs), \
                mock.patch.object(build, 'chain_problems', lambda *a: []), \
                mock.patch.object(build, 'card_files', lambda *a: None), \
                mock.patch.object(build, 'poi_check_args', lambda *a: []), \
                mock.patch.object(build, 'generate_label_check', lambda *a: ['--names', 'x']), \
                mock.patch.object(cards_log, 'add', lambda *a: None), \
                contextlib.redirect_stdout(io.StringIO()):
            self.check()

    def test_side_by_side_then_card_verify(self):
        self.run_check(4)
        self.assertEqual(self.calls, [('run_many', TOOLS, [1, 1, 1, 4], 'utf-8'), ('run', 'card_verify.py')])
        self.assertTrue(os.path.exists(self.out))

    def test_a_failed_check_leaves_the_card_unfinished(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_check(4, fail=True)
        self.assertEqual([c[0] for c in self.calls], ['run_many'])
        self.assertFalse(os.path.exists(self.out))

    def test_one_job_runs_them_in_turn(self):
        self.run_check(1)
        self.assertEqual(self.calls, [('run', n) for n in TOOLS + ['card_verify.py']])


if __name__ == '__main__':
    unittest.main()
