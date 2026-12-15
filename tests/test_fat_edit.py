# SPDX-License-Identifier: GPL-3.0-or-later
"""fatwrite and fatedit on a small FAT32 image built in a temp dir, read back through fatread."""
import contextlib
import io
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fatimg
import fatread
import fatwrite


def listing(img):
    """{path: bytes} of every file on the image."""
    with fatread.Fat32(img) as fs:
        return {p: fs.read(p) for p, size, _, _ in fs.walk() if size is not None}


def run_fatwrite(*args):
    old = sys.argv
    sys.argv = ['fatwrite.py', *args]
    try:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            fatwrite.main()
    finally:
        sys.argv = old
    return out.getvalue()


class Card(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.img = os.path.join(self.dir, 'card.img')

    def source(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def card(self, files, chain=None, others=()):
        """An image with MAPAL001 holding `files` ({name: bytes}); `chain` names the folder's
        clusters and `others` are (cluster, bytes) files of the root."""
        im = fatimg.Img()
        root = im.take(1)
        d = im.take(len(chain), chain) if chain else im.take(1)
        top = [fatimg.entry('MAPAL001', d[0], folder=True)]
        for k, (cluster, data) in enumerate(others):
            top.append(fatimg.entry('OTHER%d.BIN' % k, im.file(data, at=[cluster]), len(data)))
        im.next = max(im.fat) + 1
        im.directory([fatimg.entry(n, im.file(data), len(data)) for n, data in files.items()], d)
        im.directory(top, root, root=True)
        return im.write(self.img)


class TestFatwriteCreate(Card):
    def test_new_entries_follow_the_folder_into_its_next_cluster(self):
        # 2 dot entries and 13 files: the end mark is the last slot of cluster 3, and the folder
        # goes on in cluster 10. Cluster 4, next on disk, belongs to a file that starts with zeros.
        files = {'F%02d.DAT' % k: b'x' * 100 for k in range(13)}
        other = b'\0' * 64 + b'not a directory'
        self.card(files, chain=[3, 10], others=[(4, other)])
        a, b = self.source('a', b'A' * 600), self.source('b', b'B' * 600)
        run_fatwrite(self.img, '--write', 'MAPAL001:+B60R078R.DAT=' + a, 'MAPAL001:+B60R080R.DAT=' + b)
        got = listing(self.img)
        self.assertEqual(got['/MAPAL001/B60R078R.DAT'], b'A' * 600)
        self.assertEqual(got['/MAPAL001/B60R080R.DAT'], b'B' * 600)
        self.assertEqual(got['/OTHER0.BIN'], other)
        self.assertEqual(len(got), 13 + 2 + 1)


if __name__ == '__main__':
    unittest.main()
