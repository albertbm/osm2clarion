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
import fatedit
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

    def card(self, files, chain=None, others=(), folder='MAPAL001'):
        """An image with one folder holding `files` ({name: bytes}); `chain` names the folder's
        clusters and `others` are (cluster, bytes) files of the root."""
        im = fatimg.Img()
        root = im.take(1)
        d = im.take(len(chain), chain) if chain else im.take(1)
        top = [fatimg.entry(folder, d[0], folder=True)]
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


class TestFateditNames(Card):
    def test_a_legal_short_name_keeps_its_underscore(self):
        self.card({'OLD.TXT': b'x'}, folder='VER_INFO')
        ed = fatedit.Editor(self.img)
        self.assertEqual(ed.short_alias('VER_INFO', 'DB_INFO.TXT'), (b'DB_INFO TXT', False))
        self.assertEqual(ed.short_alias('VER_INFO', 'MKR-OPNG.DAT'), (b'MKR-OPNGDAT', False))
        ed.write('VER_INFO', 'DB_INFO.TXT', b'GEURX-30-105-100\r\n')
        ed.close()
        self.assertEqual(listing(self.img)['/VER_INFO/DB_INFO.TXT'], b'GEURX-30-105-100\r\n')

    def test_a_name_that_is_not_8_3_gets_a_long_name(self):
        self.card({'OLD.TXT': b'x'})
        ed = fatedit.Editor(self.img)
        for name in ('lower.dat', 'A B.TXT', 'LONGERTHAN8.DAT', 'A.DATA', 'Þórsmörk.dat'):
            alias, long_name = ed.short_alias('MAPAL001', name)
            self.assertTrue(long_name, name)
            self.assertEqual(len(alias), 11, name)
            ed.write('MAPAL001', name, name.encode('utf-8'))
        ed.close()
        got = listing(self.img)
        for name in ('lower.dat', 'A B.TXT', 'LONGERTHAN8.DAT', 'A.DATA', 'Þórsmörk.dat'):
            self.assertEqual(got['/MAPAL001/' + name], name.encode('utf-8'))


class TestFateditFailsWhole(Card):
    """A run that cannot finish leaves the files it had already taken up as they were."""
    OLD, NEW = b'OLD-A' * 300, b'NEW-A' * 400

    def test_a_missing_source_stops_the_run_before_it_writes(self):
        self.card({'A.DAT': self.OLD, 'B.DAT': b'b' * 100})
        new = self.source('new_a.dat', self.NEW)
        with self.assertRaises(SystemExit) as stop, contextlib.redirect_stdout(io.StringIO()):
            fatedit.main([self.img, '--write', 'MAPAL001:A.DAT=' + new,
                          'MAPAL001:B.DAT=' + os.path.join(self.dir, 'no_such_file.dat')])
        self.assertIn('no_such_file.dat', str(stop.exception))
        self.assertEqual(listing(self.img), {'/MAPAL001/A.DAT': self.OLD, '/MAPAL001/B.DAT': b'b' * 100})

    def test_a_full_folder_refuses_the_new_name_and_keeps_the_replaced_file(self):
        # 2 dot entries, A.DAT and 12 more: 15 of the cluster's 16 slots, the last is the end mark
        files = dict({'A.DAT': self.OLD}, **{'F%02d.DAT' % k: b'x' * 100 for k in range(12)})
        self.card(files)
        ed = fatedit.Editor(self.img)
        ed.write('MAPAL001', 'A.DAT', self.NEW)
        with self.assertRaises(AssertionError):
            ed.write('MAPAL001', 'NEW.DAT', b'y' * 100)
        ed.fs.f.close()         # the tool dies here, before close() writes the directory and the FATs
        self.assertEqual(listing(self.img), {'/MAPAL001/' + n: d for n, d in files.items()})

    def test_a_folder_is_not_written_as_a_file(self):
        self.card({'KEEP.DAT': b'k' * 100})
        ed = fatedit.Editor(self.img)
        with self.assertRaises(AssertionError):
            ed.write('', 'MAPAL001', b'oops')
        ed.close()
        self.assertEqual(listing(self.img), {'/MAPAL001/KEEP.DAT': b'k' * 100})

    def test_a_card_with_no_room_keeps_the_file(self):
        self.card({'A.DAT': self.OLD})
        ed = fatedit.Editor(self.img)
        with self.assertRaises(AssertionError):
            ed.write('MAPAL001', 'A.DAT', bytes(fatimg.NCLUS * fatimg.CSZ))
        ed.close()
        self.assertEqual(listing(self.img), {'/MAPAL001/A.DAT': self.OLD})


class TestFateditZeroes(Card):

    def test_freed_clusters_are_zero_after_close(self):
        self.card({'A.DAT': b'A' * 1500, 'B.DAT': b'B' * 700, 'C.DAT': b'C' * 100})
        ed = fatedit.Editor(self.img)
        a, b = ed.find('MAPAL001', 'A.DAT').first, ed.find('MAPAL001', 'B.DAT').first
        ed.write('MAPAL001', 'A.DAT', b'a' * 3000)      # 6 clusters: does not fit where the 3 old ones are
        ed.delete('MAPAL001', 'B.DAT')
        ed.close()
        self.assertEqual(ed.zeroed, 3 + 2)
        self.assertEqual(listing(self.img), {'/MAPAL001/A.DAT': b'a' * 3000, '/MAPAL001/C.DAT': b'C' * 100})
        rw = fatwrite.Fat32RW(self.img)
        for c in (a, a + 1, a + 2, b, b + 1):
            self.assertEqual(rw.get(c), 0, c)
            self.assertEqual(rw.rd(rw.coff(c), rw.csz), bytes(rw.csz), c)
        rw.f.close()


if __name__ == '__main__':
    unittest.main()
