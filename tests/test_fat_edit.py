# SPDX-License-Identifier: GPL-3.0-or-later
"""fatwrite and fatedit on a small FAT32 image built in a temp dir, read back through fatread."""
import calendar
import contextlib
import hashlib
import io
import os
import shutil
import struct
import subprocess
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


def entry_of(img, folder, name):
    """The raw 32-byte 8.3 entry of a file."""
    rw = fatwrite.Fat32RW(img)
    try:
        return rw.find(folder, name)[1]
    finally:
        rw.f.close()


def stamp(e, at):
    """(year, month, day, hour, minute, second) of the time word at `at` and the date word after it."""
    t, d = struct.unpack_from('<HH', e, at)
    return (d >> 9) + 1980, d >> 5 & 15, d & 31, t >> 11, t >> 5 & 63, (t & 31) * 2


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

    def check_volume(self):
        """The FAT copies agree, FSInfo counts the free clusters, and fsck_msdos finds nothing."""
        rw = fatwrite.Fat32RW(self.img)     # refuses FAT copies that differ
        info = rw.rd(rw.base + rw.fsinfo_sec * rw.bps, 512)
        self.assertEqual(struct.unpack_from('<I', info, 488)[0], rw.nfree())
        rw.f.close()
        if shutil.which('fsck_msdos'):
            out = subprocess.run(['fsck_msdos', '-n', fatimg.volume(self.img, self.img + '.vol')],
                                 capture_output=True, text=True).stdout
            self.assertNotIn('Found orphan', out)
            self.assertNotIn('Fix?', out)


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


class TestFatwrite(Card):
    WHEN = calendar.timegm((2021, 3, 4, 5, 6, 8))     # every field differs from the others

    def setUp(self):
        super().setUp()
        old = os.environ.get('SOURCE_DATE_EPOCH')
        os.environ['SOURCE_DATE_EPOCH'] = str(self.WHEN)
        self.addCleanup(lambda: os.environ.pop('SOURCE_DATE_EPOCH') if old is None
                        else os.environ.update(SOURCE_DATE_EPOCH=old))
        self.card({'A.DAT': b'A' * 700, 'B.DAT': b'B' * 100, 'C.DAT': b'C' * 100})

    def test_replace_create_and_delete_in_one_run(self):
        a, n = self.source('a', b'a' * 1500), self.source('n', b'n' * 513)
        run_fatwrite(self.img, '--write', 'MAPAL001:A.DAT=' + a, 'MAPAL001:+NEW.DAT=' + n, 'MAPAL001:-B.DAT')
        self.assertEqual(listing(self.img), {'/MAPAL001/A.DAT': b'a' * 1500, '/MAPAL001/C.DAT': b'C' * 100,
                                             '/MAPAL001/NEW.DAT': b'n' * 513})
        self.check_volume()

    def test_a_smaller_file_gives_its_clusters_back(self):
        rw = fatwrite.Fat32RW(self.img); before = rw.nfree(); rw.f.close()
        run_fatwrite(self.img, '--write', 'MAPAL001:A.DAT=' + self.source('a', b'a' * 10))
        rw = fatwrite.Fat32RW(self.img); after = rw.nfree(); rw.f.close()
        self.assertEqual(after, before + 1)
        self.assertEqual(listing(self.img)['/MAPAL001/A.DAT'], b'a' * 10)
        self.check_volume()

    def test_the_entry_carries_the_write_time(self):
        run_fatwrite(self.img, '--write', 'MAPAL001:A.DAT=' + self.source('a', b'a' * 10),
                     'MAPAL001:+NEW.DAT=' + self.source('n', b'n'))
        for name in ('A.DAT', 'NEW.DAT'):
            self.assertEqual(stamp(entry_of(self.img, 'MAPAL001', name), 22), (2021, 3, 4, 5, 6, 8), name)
        self.assertEqual(stamp(entry_of(self.img, 'MAPAL001', 'NEW.DAT'), 14), (2021, 3, 4, 5, 6, 8))
        self.assertEqual(stamp(entry_of(self.img, 'MAPAL001', 'C.DAT'), 22)[:3], (2020, 1, 1))

    def test_a_dry_run_writes_nothing(self):
        with open(self.img, 'rb') as f:
            before = hashlib.sha256(f.read()).digest()
        out = run_fatwrite(self.img, '--dry-run', 'MAPAL001:A.DAT=' + self.source('a', b'a' * 1500), 'MAPAL001:-B.DAT')
        self.assertIn('nothing written', out)
        with open(self.img, 'rb') as f:
            self.assertEqual(hashlib.sha256(f.read()).digest(), before)

    def test_a_replace_never_creates(self):
        with self.assertRaises(KeyError):
            run_fatwrite(self.img, '--write', 'MAPAL001:NEW.DAT=' + self.source('n', b'n'))
        self.assertNotIn('/MAPAL001/NEW.DAT', listing(self.img))

    def test_a_create_never_replaces(self):
        with self.assertRaises(AssertionError):
            run_fatwrite(self.img, '--write', 'MAPAL001:+A.DAT=' + self.source('a', b'a'))
        self.assertEqual(listing(self.img)['/MAPAL001/A.DAT'], b'A' * 700)


class TestFatedit(Card):
    LONG = 'a long name for a tile.dat'

    def long_card(self):
        """A folder with one 8.3 file and one that has a long name."""
        im = fatimg.Img()
        root, d = im.take(1), im.take(2)
        alias = fatimg.short11('ALONGN~1.DAT')
        im.directory([fatimg.entry('A.DAT', im.file(b'A' * 700), 700)] + fatimg.long_entries(self.LONG, alias)
                     + [fatimg.entry(alias, im.file(b'L' * 600), 600)], d)
        im.directory([fatimg.entry('MAPAL001', d[0], folder=True)], root, root=True)
        im.write(self.img)

    def test_a_long_name_is_found_and_kept(self):
        self.long_card()
        ed = fatedit.Editor(self.img)
        self.assertEqual(ed.find('MAPAL001', self.LONG).size, 600)
        ed.write('MAPAL001', self.LONG, b'l' * 1200)
        ed.write('MAPAL001', 'A.DAT', b'a')
        ed.close()
        self.assertEqual(listing(self.img), {'/MAPAL001/A.DAT': b'a', '/MAPAL001/' + self.LONG: b'l' * 1200})
        self.check_volume()

    def test_a_new_long_name_carries_its_alias_checksum(self):
        self.long_card()
        ed = fatedit.Editor(self.img)
        g = ed.write('MAPAL001', 'made by the editor.cmp', b'm' * 100)
        ed.close()
        self.assertEqual({e[13] for e in g.lfn}, {fatimg.checksum(bytes(g.short[0:11]))})
        self.assertEqual(listing(self.img)['/MAPAL001/made by the editor.cmp'], b'm' * 100)
        self.check_volume()

    def test_delete_and_zero_free(self):
        self.long_card()
        ed = fatedit.Editor(self.img)
        ed.delete('MAPAL001', self.LONG)
        ed.zero_free()
        free = ed.close()
        self.assertEqual(listing(self.img), {'/MAPAL001/A.DAT': b'A' * 700})
        self.assertEqual(free, fatimg.NCLUS - 1 - 2 - 2)     # the root, the folder's two clusters, A.DAT's two
        self.check_volume()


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
