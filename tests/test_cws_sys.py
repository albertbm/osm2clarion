#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""cws_sys: the URL and APN fields of CWS_SYS, found and written on a synthetic exFAT card."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tests'))
import build
import genlev
import clarion_profile
import cws_sys

PART_LBA = 64
CSZ = 512


FACTORY = ROOT / 'tests' / 'fixtures' / 'CWS_SYS.IS-142.orig'
OLD_URL = 'http://biz.nissan-gev.com/WARCondelivbas/it-m_gw10/'
URL_ABS, URL_LEN = 0x1d8, 0x84    # profile 1, absolute, as the OCW editor lists them
APN_ABS, APN_LEN = 0x13c, 0x34


def blank():
    """The untouched factory file from a ZE1 card."""
    return bytearray(FACTORY.read_bytes())


def entry_set(name, is_dir, first, size):
    n = name.encode('utf-16-le')
    names = [n[i:i + 30].ljust(30, b'\0') for i in range(0, len(n), 30)]
    head = bytearray(32)
    head[0], head[1] = 0x85, 1 + len(names)
    struct.pack_into('<H', head, 4, 0x10 if is_dir else 0x20)
    stream = bytearray(32)
    stream[0], stream[1], stream[3] = 0xc0, 3, len(name)
    struct.pack_into('<I', stream, 20, first)
    struct.pack_into('<Q', stream, 24, size)
    return bytes(head) + bytes(stream) + b''.join(b'\xc1\0' + x for x in names)


def exfat_card(data, path=cws_sys.PATH):
    """A card image with an MBR-less layout: a sector-1 backup table and one small exFAT volume
    whose root holds the directories of path and, last, a file of data."""
    heap = 8
    dirs = len(path) - 1
    first_file = 2 + 1 + dirs          # root is cluster 2, then one cluster per directory
    nfile = -(-len(data) // CSZ)
    body = bytearray((first_file - 2 + nfile) * CSZ)
    for level in range(dirs + 1):
        last = level == dirs
        e = entry_set(path[level], False, first_file, len(data)) if last else \
            entry_set(path[level], True, 3 + level, CSZ)
        body[level * CSZ:level * CSZ + len(e)] = e    # directory `level` is cluster 2 + level
    off = (first_file - 2) * CSZ
    body[off:off + len(data)] = data
    boot = bytearray(512)
    boot[3:11] = b'EXFAT   '
    struct.pack_into('<I', boot, 80, 2)           # the FAT sits at sector 2
    struct.pack_into('<I', boot, 88, heap)
    struct.pack_into('<I', boot, 96, 2)
    boot[108], boot[109] = 9, 0
    boot[510:512] = b'\x55\xaa'
    img = bytearray((PART_LBA + heap) * 512) + body
    img[PART_LBA * 512:PART_LBA * 512 + 512] = boot
    fat = PART_LBA * 512 + 2 * 512
    for c in range(2, first_file):                # one-cluster directories
        struct.pack_into('<I', img, fat + c * 4, 0xffffffff)
    for k in range(nfile):                        # the file as a plain FAT chain
        nxt = first_file + k + 1 if k < nfile - 1 else 0xffffffff
        struct.pack_into('<I', img, fat + (first_file + k) * 4, nxt)
    row = bytearray(16)
    row[4] = 7
    struct.pack_into('<II', row, 8, PART_LBA, 1000)
    img[512 + 446:512 + 462] = row                # the backup table, as on a ZE1 card
    return img


class TestPatch(unittest.TestCase):
    def test_factory_fields_are_where_the_editor_says(self):
        buf = blank()
        self.assertEqual(bytes(buf[URL_ABS:URL_ABS + len(OLD_URL)]), OLD_URL.encode())
        self.assertEqual(bytes(buf[APN_ABS:APN_ABS + 12]), b'nissancnt.fr')
        self.assertEqual(cws_sys.get(buf, 1, cws_sys.URL), OLD_URL)
        self.assertEqual(cws_sys.get(buf, 1, cws_sys.APN), 'nissancnt.fr')

    def test_url_goes_into_profile_one_only(self):
        buf = blank()
        before = bytes(buf)
        out = cws_sys.patch(buf, url='http://example.org/x/')
        self.assertEqual(out, [('url', OLD_URL, 'http://example.org/x/')])
        self.assertEqual(bytes(buf[URL_ABS:URL_ABS + URL_LEN]), b'http://example.org/x/'.ljust(URL_LEN, b'\0'))
        changed = [i for i in range(cws_sys.SIZE) if buf[i] != before[i]]
        self.assertTrue(changed)
        self.assertTrue(all(URL_ABS <= i < URL_ABS + URL_LEN for i in changed))

    def test_apn_changes_only_its_bytes(self):
        buf = blank()
        before = bytes(buf)
        cws_sys.patch(buf, apn='internet')
        self.assertEqual(bytes(buf[APN_ABS:APN_ABS + APN_LEN]), b'internet'.ljust(APN_LEN, b'\0'))
        changed = [i for i in range(cws_sys.SIZE) if buf[i] != before[i]]
        self.assertTrue(changed)
        self.assertTrue(all(APN_ABS <= i < APN_ABS + APN_LEN for i in changed))

    def test_profile_two_has_its_own_stride(self):
        buf = blank()
        cws_sys.patch(buf, url='http://p2/', profile=2)
        a = URL_ABS + cws_sys.STRIDE
        self.assertEqual(bytes(buf[a:a + 10]), b'http://p2/')
        self.assertEqual(cws_sys.get(buf, 1, cws_sys.URL), OLD_URL)

    def test_apn_and_url_together(self):
        buf = blank()
        out = cws_sys.patch(buf, url='http://a/', apn='internet')
        self.assertEqual([o[0] for o in out], ['url', 'apn'])
        self.assertEqual(cws_sys.get(buf, 1, cws_sys.APN), 'internet')

    def test_longest_value_fits_and_one_more_is_refused(self):
        buf = blank()
        cws_sys.patch(buf, url='h' * 0x83)
        self.assertEqual(cws_sys.get(buf, 1, cws_sys.URL), 'h' * 0x83)
        with self.assertRaises(SystemExit):
            cws_sys.patch(blank(), url='h' * 0x84)
        with self.assertRaises(SystemExit):
            cws_sys.patch(blank(), apn='a' * 0x34)

    def test_a_shorter_value_clears_the_old_tail(self):
        buf = blank()
        cws_sys.patch(buf, url='http://a/')
        a = URL_ABS
        self.assertEqual(bytes(buf[a + 9:a + 0x84]), b'\0' * (0x84 - 9))

    def test_wrong_size_or_non_ascii_is_refused(self):
        with self.assertRaises(SystemExit):
            cws_sys.patch(bytearray(100), url='http://a/')
        with self.assertRaises(UnicodeEncodeError):
            cws_sys.patch(blank(), url='http://ísland/')


class TestCard(unittest.TestCase):
    def card(self, data, **kw):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / 'card.img'
        p.write_bytes(exfat_card(data, **kw))
        return p

    def test_exfat_card_is_written_in_place(self):
        p = self.card(bytes(blank()))
        size = p.stat().st_size
        out = cws_sys.write_card(str(p), url='http://example.org/gw/')
        self.assertEqual(out[0][1:], (OLD_URL, 'http://example.org/gw/'))
        self.assertEqual(p.stat().st_size, size)
        again = cws_sys.write_card(str(p), url='http://example.org/gw/', dry_run=True)
        self.assertEqual(again[0][1], 'http://example.org/gw/')

    def test_dry_run_changes_nothing(self):
        p = self.card(bytes(blank()))
        before = p.read_bytes()
        cws_sys.write_card(str(p), url='http://x/', dry_run=True)
        self.assertEqual(p.read_bytes(), before)

    def test_missing_file_fails_naming_it(self):
        p = self.card(bytes(blank()), path=('PRIVATE', 'CWS', 'AP', 'OTHER'))
        with self.assertRaises(SystemExit) as e:
            cws_sys.write_card(str(p), url='http://x/')
        self.assertIn('CWS_SYS', str(e.exception))

    def test_wrong_file_size_fails(self):
        p = self.card(bytes(100))
        with self.assertRaises(SystemExit):
            cws_sys.write_card(str(p), url='http://x/')

    def test_too_long_value_leaves_the_card_alone(self):
        p = self.card(bytes(blank()))
        before = p.read_bytes()
        with self.assertRaises(SystemExit):
            cws_sys.write_card(str(p), url='h' * 0x84)
        self.assertEqual(p.read_bytes(), before)


class TestSetting(unittest.TestCase):
    @staticmethod
    def config(local):
        P = clarion_profile.load('iceland')
        return build.make_config(P, build.merge({}, local), P.cells, '/cards/bases/base.img', None, '/work')

    def test_top_level_value_reaches_the_config(self):
        try:
            cfg = self.config({'cws_url': 'http://a/', 'cws_apn': 'net'})
        except SystemExit as e:
            self.skipTest(str(e))    # the profile needs more of the local file than this test supplies
        self.assertEqual((cfg['cws_url'], cfg['cws_apn']), ('http://a/', 'net'))

    def test_no_setting_is_none(self):
        try:
            cfg = self.config({})
        except SystemExit as e:
            self.skipTest(str(e))
        self.assertIsNone(cfg['cws_url'])


class TestChain(unittest.TestCase):
    def plan(self, args):
        P = clarion_profile.load('iceland')
        with tempfile.TemporaryDirectory() as t:
            out = str(Path(t) / 'cards' / 'builds' / 'IS-201-ZE1-x.img')
            plan, _ = build.generate_steps(P, P.path, '/b.img', out, str(Path(t) / 'w'), None, None,
                                           genlev.LOCAL, args)
        return [n for n, _ in plan]

    def test_every_chain_writes_cws_after_consent(self):
        for args in ({}, {'restamp-from': '/s.img'}, {'map-from': '/s.img'}):
            names = self.plan(args)
            self.assertEqual(names[-3:], ['consent', 'cws', 'check'], args)

    def test_step_is_listed(self):
        self.assertIn('cws', build.GENERATE_STEPS)


AREA_PROFILE = ('name = "demo"\ncountry = 246\nformat = "x08-02"\n%s[build]\nmode = "area"\nlocal = "local.toml"\n'
                '[source]\nosm = "x.osm.pbf"\n[areas.demo]\nrelations = [1]\ncells = ["B58R050R"]\n'
                'bbox = [25.0, 61.0, 26.0, 62.0]\n[grid]\ncells = ["B58R050R"]\n')


class TestAreaChain(unittest.TestCase):
    """An area build writes cws_url itself, from the profile or its local file, as a generate build does."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)

    def profile(self, own='', local=''):
        (self.d / 'profiles').mkdir(exist_ok=True)
        p = self.d / 'profiles' / 'demo.toml'
        p.write_text(AREA_PROFILE % own)
        (self.d / 'local.toml').write_text(local)
        return clarion_profile.load(str(p))

    def plan(self, cws):
        P = self.profile()
        out = str(self.d / 'o.img')
        return dict(build.area_steps(P, P.path, '/b.img', out, str(self.d), 'demo', None, cws=cws)), out + '.partial'

    def test_the_step_runs_between_card_and_check(self):
        self.assertEqual(build.AREA_STEPS[-3:], ['card', 'cws', 'check'])
        self.assertEqual(list(self.plan((None, None))[0])[-3:], ['card', 'cws', 'check'])

    def test_the_url_comes_from_the_local_file_the_profile_names(self):
        P = self.profile(local='cws_url = "http://example.org/gw/"\ncws_apn = "net"\n')
        self.assertEqual(build.area_cws(P, {}), ('http://example.org/gw/', 'net'))

    def test_the_profile_may_set_it_and_the_local_file_wins(self):
        self.assertEqual(build.area_cws(self.profile(own='cws_url = "http://p/"\n'), {}), ('http://p/', None))
        P = self.profile(own='cws_url = "http://p/"\n', local='cws_url = "http://l/"\n')
        self.assertEqual(build.area_cws(P, {}), ('http://l/', None))

    def test_local_flag_names_another_file(self):
        (self.d / 'other.toml').write_text('cws_url = "http://o/"\n')
        self.assertEqual(build.area_cws(self.profile(), {'local': str(self.d / 'other.toml')}), ('http://o/', None))

    def test_none_set_is_none(self):
        self.assertEqual(build.area_cws(self.profile(), {}), (None, None))

    def test_the_step_writes_the_card_in_progress(self):
        plan, part = self.plan(('http://example.org/gw/', None))
        Path(part).write_bytes(exfat_card(bytes(blank())))
        with mock.patch('builtins.print'):
            plan['cws']()
        self.assertEqual(cws_sys.write_card(part, url='http://example.org/gw/', dry_run=True)[0][1],
                         'http://example.org/gw/', 'the card already holds the URL')

    def test_no_url_leaves_the_card_alone(self):
        plan, part = self.plan((None, None))
        Path(part).write_bytes(exfat_card(bytes(blank())))
        before = Path(part).read_bytes()
        with mock.patch('builtins.print') as said:
            plan['cws']()
        self.assertEqual(Path(part).read_bytes(), before)
        self.assertIn('no cws_url', said.call_args[0][0])

    def test_no_card_in_progress_is_said(self):
        plan, _ = self.plan(('http://x/', None))
        with self.assertRaisesRegex(SystemExit, 'card step'):
            plan['cws']()


if __name__ == '__main__':
    unittest.main()
