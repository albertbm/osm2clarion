# SPDX-License-Identifier: GPL-3.0-or-later
"""build.run_many and build.jobs_for: commands side by side, output whole and in order."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build


def py(code, *args):
    return (sys.executable, '-c', code, *args)


class TestRunMany(unittest.TestCase):
    def run_many(self, cmds, jobs, gb=None):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            build.run_many(cmds, jobs, gb)
        return buf.getvalue()

    def test_output_is_whole_and_in_the_order_given(self):
        # the first command ends last; its lines still come first and are not mixed with the others'
        slow = py('import time; print("a1"); time.sleep(0.4); print("a2")')
        out = self.run_many([slow, py('print("b")'), py('print("c")')], 3)
        self.assertEqual([l for l in out.split('\n') if l and not l.startswith('$')], ['a1', 'a2', 'b', 'c'])
        self.assertEqual(out.count('\n$ '), 3)

    def test_env_reaches_the_commands_and_names_their_encoding(self):
        env = dict(os.environ, PYTHONIOENCODING='utf-8', O2C_TEST='\u00de\u00f3r \u0142')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            build.run_many([py('import os; print(os.environ["O2C_TEST"])')], 1, env=env)
        self.assertIn('\u00de\u00f3r \u0142', buf.getvalue())

    def test_a_failure_is_raised_after_all_have_ended(self):
        with tempfile.TemporaryDirectory() as d:
            mark = os.path.join(d, 'done')
            late = py('import sys, time; time.sleep(0.3); open(sys.argv[1], "w").close()', mark)
            with self.assertRaises(subprocess.CalledProcessError) as e:
                self.run_many([py('import sys; print("bad"); sys.exit(3)'), late], 2)
            self.assertEqual(e.exception.returncode, 3)
            self.assertTrue(os.path.exists(mark))

    def test_at_most_jobs_at_once(self):
        with tempfile.TemporaryDirectory() as d:
            # each command notes how many are running when it starts
            code = ('import os, sys, time; d = sys.argv[1]; n = len(os.listdir(d)); p = os.path.join(d, sys.argv[2]); '
                    'open(p, "w").close(); print(n); time.sleep(0.3); os.remove(p)')
            out = self.run_many([py(code, d, str(i)) for i in range(4)], 2)
            seen = [int(l) for l in out.split('\n') if l.isdigit()]
            self.assertEqual(len(seen), 4)
            self.assertLessEqual(max(seen), 1)

    def test_commands_that_do_not_fit_the_memory_run_one_after_another(self):
        with tempfile.TemporaryDirectory() as d:
            # each large command notes how many large ones are running when it starts
            code = ('import os, sys, time; d = sys.argv[1]; n = len(os.listdir(d)); p = os.path.join(d, sys.argv[2]); '
                    'open(p, "w").close(); print(n); time.sleep(0.3); os.remove(p)')
            with mock.patch.object(build, 'free_gb', lambda: 10.0):
                out = self.run_many([py(code, d, 'a'), py(code, d, 'b'), py('print("small")')], 3, [8, 8, 1])
            # 8 + 8 does not fit 10 GB: the second large one waits for the first
            self.assertEqual([l for l in out.split('\n') if l and not l.startswith('$')], ['0', '0', 'small'])

    def test_a_program_that_cannot_start_fails_the_build_and_does_not_hang(self):
        with tempfile.TemporaryDirectory() as d:
            mark = os.path.join(d, 'done')
            late = py('import sys, time; time.sleep(0.2); open(sys.argv[1], "w").close()', mark)
            with self.assertRaises(subprocess.CalledProcessError) as e:
                # one job at a time: the command after the broken one must still get its turn
                self.run_many([(os.path.join(d, 'no-such-program'),), late], 1)
            self.assertEqual(e.exception.returncode, 127)
            self.assertTrue(os.path.exists(mark))

    def test_one_larger_than_the_memory_still_runs(self):
        with mock.patch.object(build, 'free_gb', lambda: 1.0):
            self.assertIn('ok', self.run_many([py('print("ok")')], 4, [50]))


class TestFreeGb(unittest.TestCase):
    VM = ('Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free:    1000.\nPages active:    9999.\n'
          'Pages inactive:    3000.\nPages speculative:    500.\nPages purgeable:    500.\n')

    def test_macos_counts_free_inactive_speculative_and_purgeable_pages(self):
        done = mock.Mock(stdout=self.VM)
        with mock.patch.object(build.sys, 'platform', 'darwin'), mock.patch.object(build.subprocess, 'run', return_value=done), \
                mock.patch('builtins.open', side_effect=OSError):
            self.assertAlmostEqual(build.free_gb() or 0, 5000 * 16384 / 1e9)


class TestJobsFor(unittest.TestCase):
    def test_the_profile_says(self):
        self.assertEqual(build.jobs_for({'jobs': 3}, 8, 6), 3)
        self.assertEqual(build.jobs_for({'jobs': 0}, 8, 6), 1)

    def test_cores_memory_and_the_number_of_runs_bound_it(self):
        with mock.patch.object(build, 'free_gb', lambda: 14.0), mock.patch.object(os, 'cpu_count', lambda: 4):
            self.assertEqual(build.jobs_for({}, 8, 6), 2)      # 14 GB hold two of 6 GB
            self.assertEqual(build.jobs_for({}, 8, 1), 4)      # the cores
            self.assertEqual(build.jobs_for({}, 3, 1), 3)      # no more than there are runs
            self.assertEqual(build.jobs_for({}, 8, 20), 1)     # always one

    def test_one_where_the_system_does_not_say_its_memory(self):
        with mock.patch.object(build, 'free_gb', lambda: None):
            self.assertEqual(build.jobs_for({}, 8, 6), 1)
            self.assertEqual(build.jobs_for({}, 8), 1)
            self.assertEqual(build.jobs_for({'jobs': 3}, 8), 3)     # unless the profile says

    def test_without_a_size_the_cores_and_the_runs_bound_it(self):
        with mock.patch.object(build, 'free_gb', lambda: 14.0), mock.patch.object(os, 'cpu_count', lambda: 4):
            self.assertEqual(build.jobs_for({}, 8), 4)
            self.assertEqual(build.jobs_for({}, 3), 3)


if __name__ == '__main__':
    unittest.main()
