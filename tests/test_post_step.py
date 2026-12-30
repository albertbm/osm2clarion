#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""buildstamp.py post-step: the card is read for its hash once, and the manifest records it."""
import contextlib
import hashlib
import io
import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / 'tools'
sys.path.insert(0, str(TOOLS))


class TestPostStep(unittest.TestCase):
    def test_one_hash_for_the_manifest_and_the_output(self):
        with tempfile.TemporaryDirectory() as d:
            image, manifest = Path(d, 'card.img'), Path(d, 'card.json')
            image.write_bytes(b'card' * 1000)
            manifest.write_text('{}')
            want = hashlib.sha256(image.read_bytes()).hexdigest()
            argv = [str(TOOLS / 'buildstamp.py'), 'post-step', str(manifest), 'step', 'args', str(image)]
            out = io.StringIO()
            with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stdout(out), \
                    mock.patch('hashlib.sha256', wraps=hashlib.sha256) as sha:
                runpy.run_path(argv[0], run_name='__main__')
            self.assertEqual(sha.call_count, 1)
            self.assertEqual(out.getvalue(), '%s %s\n' % (want, manifest))
            self.assertEqual(json.loads(manifest.read_text())['post_steps'],
                             [dict(name='step', args='args', image_sha256=want)])


if __name__ == '__main__':
    unittest.main()
