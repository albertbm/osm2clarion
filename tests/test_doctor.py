# SPDX-License-Identifier: GPL-3.0-or-later
"""doctor: each check on its own, then the command on a synthetic card and extract."""
import contextlib
import io
import os
import struct
import sys
import tempfile
import time
import unittest
import zlib
from collections import namedtuple

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build
import cardinfo
import doctor
import fakecard
from doctor import FAIL, OK, WARN

UNITS = {'ZE0': {'version': '14/11/17/01'}, 'ZE1': {'version': '17/09/01/01'},
         'ME0': {'version': '17/09/01/01', 'consent': 'required'}}
GIB = 1 << 30


def varint(n):
    out = b''
    while True:
        b = n & 0x7f
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def field(num, v):
    if isinstance(v, int):
        return varint(num << 3) + varint(v)
    return varint(num << 3 | 2) + varint(len(v)) + v


def zig(n):
    return (n << 1) ^ (n >> 63)


def pbf(path, bbox=None, timestamp=None, packed=False):
    """An OSM PBF holding only its header block; bbox is (lon_min, lat_min, lon_max, lat_max)."""
    block = b''
    if bbox:
        nano = [round(x * 1e9) for x in (bbox[0], bbox[2], bbox[3], bbox[1])]     # left, right, top, bottom
        block += field(1, b''.join(field(i + 1, zig(v)) for i, v in enumerate(nano)))
    block += field(4, b'OsmSchema-V0.6')
    if timestamp:
        block += field(32, timestamp)
    blob = field(2, len(block)) + field(3, zlib.compress(block)) if packed else field(1, block)
    head = field(1, b'OSMHeader') + field(3, len(blob))
    with open(path, 'wb') as f:
        f.write(struct.pack('>I', len(head)) + head + blob)


def levels(results):
    return [r.level for r in results]


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def card(self, name='c.img', **kw):
        p = os.path.join(self.d, name)
        fakecard.make(p, fakecard.qy8(**kw))
        os.chmod(p, 0o444)
        return p


class TestTools(unittest.TestCase):
    def which(self, *have):
        return lambda n: '/usr/bin/' + n if n in have else None

    def test_all_there(self):
        r = doctor.check_tools({}, self.which('uv', 'cp', 'git'), (3, 12, 4), '0.5.1')
        self.assertEqual(levels(r), [OK, OK, OK])

    def test_old_python_fails(self):
        r = doctor.check_tools({}, self.which('uv', 'cp', 'git'), (3, 10, 1), '0.5.1')
        self.assertEqual(r[0].level, FAIL)
        self.assertIn('uv run', r[0].fix)

    def test_missing_uv_warns_and_cp_fails(self):
        r = doctor.check_tools({}, self.which('git'), (3, 12, 0), None)
        by = {x.name: x for x in r}
        self.assertEqual((by['uv'].level, by['cp'].level), (WARN, FAIL))

    def test_wrong_library_version(self):
        self.assertEqual(doctor.dep_problems({'no_such_library_here': '1.0'}),
                         ['no_such_library_here missing (pinned 1.0)'])
        r = doctor.check_tools({'no_such_library_here': '1.0'}, self.which('uv', 'cp', 'git'), (3, 12, 0), '1')
        self.assertEqual(r[1].level, FAIL)
        self.assertIn('uv.lock', r[1].fix)

    def test_consent_tool(self):
        self.assertEqual(doctor.check_consent_cmd('ZE1', None, False), [])
        self.assertEqual(doctor.check_consent_cmd('ME0', None, True)[0].level, FAIL)
        self.assertEqual(doctor.check_consent_cmd('ME0', 'nnt consent {img}', True, self.which('nnt'))[0].level, OK)
        self.assertEqual(doctor.check_consent_cmd('ME0', 'nnt consent {img}', True, self.which())[0].level, FAIL)
        self.assertEqual(doctor.check_consent_cmd('ZE1', '/no/such/tool {img}', False)[0].level, WARN)

    def test_consent_tool_path_with_spaces(self):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, 'my tools', 'nnt')
            os.makedirs(os.path.dirname(exe))
            open(exe, 'w').close()
            os.chmod(exe, 0o755)
            r = doctor.check_consent_cmd('ME0', "'%s' consent -in {img} -in-place" % exe, True)
            self.assertEqual(r[0].level, OK)


Usage = namedtuple('Usage', 'total used free')


class TestDisk(unittest.TestCase):
    def test_needs(self):
        self.assertEqual(doctor.disk_needs('generate', 16 * GIB, False, 1.0), (GIB + 32 * GIB, 16 * GIB))
        self.assertEqual(doctor.disk_needs('generate', 16 * GIB, True, 1.0), (5 * GIB, 2 * GIB))
        self.assertEqual(doctor.disk_needs('area', 7 * GIB, False, 4.6, cards=1)[0], int(4.6 * GIB))

    def run_disk(self, free, same=True, shares=False):
        dev = (lambda p: 1) if same else (lambda p: len(p))
        return doctor.check_disk('generate', 16 * GIB, '/tmp', '/private', shares, 1.0,
                                 usage=lambda p: Usage(0, 0, free * GIB), device=dev)

    def test_levels(self):
        self.assertEqual(levels(self.run_disk(40)), [FAIL])        # needs 33 + 16 = 49
        self.assertEqual(levels(self.run_disk(49.5)), [WARN])
        self.assertEqual(levels(self.run_disk(80)), [OK])

    def test_two_drives_are_two_lines(self):
        self.assertEqual(len(self.run_disk(80, same=False)), 2)

    def test_shared_blocks_need_little(self):
        self.assertEqual(levels(self.run_disk(10, shares=True)), [OK])

    def test_fs_type_picks_longest_mount(self):
        mounts = doctor.mounts_from('/dev/disk3s1s1 on / (apfs, sealed, local, read-only)\n'
                                    '/dev/disk5s1 on /Volumes/ABM (exfat, local, nodev)\n', 'Darwin')
        self.assertEqual(doctor.fs_type('/Volumes/ABM/work', mounts), 'exfat')
        self.assertEqual(doctor.fs_type('/Users/x', mounts), 'apfs')
        linux = doctor.mounts_from('/dev/sda1 / ext4 rw 0 0\n/dev/sdb1 /mnt/big btrfs rw 0 0\n', 'Linux')
        self.assertEqual(doctor.fs_type('/mnt/big/cards', linux), 'btrfs')

    def test_nearest_existing_parent(self):
        self.assertTrue(os.path.isdir(doctor.nearest('/tmp/does/not/exist/yet')))


class TestBase(Tmp):
    def test_ze1_card_for_ze1(self):
        # root can write a read-only file, so say it outright
        r = doctor.check_base(self.card(), 'x08-03', UNITS, 'ZE1', writable=False)
        self.assertEqual(levels(r)[0], OK)
        self.assertIn('G218', r[0].text)
        self.assertEqual([x.name for x in r], ['base card', 'card size', 'card space'])   # a tiny image

    def test_unit_is_read_from_the_card(self):
        self.assertIn('for unit ZE1', doctor.check_base(self.card(), 'x08-03', UNITS)[0].text)

    def test_other_generation_fails(self):
        p = self.card(skin='SK14ELNI.062', version='14/11/17/01')
        r = doctor.check_base(p, 'x08-03', UNITS, 'ZE1')
        self.assertEqual(r[0].level, FAIL)
        self.assertIn('G214', r[0].text)

    def test_other_map_version_fails_with_a_fix(self):
        p = self.card(version='15/07/31/01')
        r = doctor.check_base(p, 'x08-03', UNITS, 'ZE1')
        self.assertEqual(r[0].level, FAIL)
        self.assertIn('15/07/31/01', r[0].text)
        self.assertIn('17/09/01/01', r[0].fix)

    def test_app_version_when_the_profile_names_one(self):
        units = {'ZE1': dict(UNITS['ZE1'], app='G218ENNI.161')}
        r = doctor.check_base(self.card(), 'x08-03', units, 'ZE1')
        self.assertEqual(r[0].level, FAIL)
        self.assertIn('G218ENNI.120', r[0].text)

    def test_japanese_card_fails(self):
        p = self.card(db='GJPNX-10-115-101', skin='SK18JNNI.271', tiles=())
        self.assertIn('Japanese', doctor.check_base(p, 'x08-03', UNITS, 'ZE1')[0].text)

    def test_card_without_tiles_fails(self):
        self.assertEqual(doctor.check_base(self.card(tiles=()), 'x08-03', UNITS, 'ZE1')[0].level, FAIL)

    def test_series_must_match_the_profile(self):
        r = doctor.check_base(self.card(), 'x08-02', {})
        self.assertEqual(r[0].level, FAIL)
        self.assertIn('QY7', r[0].text)

    def test_qy7_card_for_a_qy7_profile(self):
        p = os.path.join(self.d, 'q.img')
        fakecard.make(p, fakecard.qy7())
        self.assertEqual(doctor.check_base(p, 'x08-02', {})[0].level, OK)

    def test_missing_file_and_junk(self):
        self.assertEqual(doctor.check_base(None, 'x08-03', UNITS)[0].level, FAIL)
        self.assertEqual(doctor.check_base(os.path.join(self.d, 'no.img'), 'x08-03', UNITS)[0].level, FAIL)
        junk = os.path.join(self.d, 'j.img')
        with open(junk, 'wb') as f:
            f.write(b'x' * 2048)
        r = doctor.check_base(junk, 'x08-03', UNITS)
        self.assertEqual(r[0].level, FAIL)
        self.assertIn('whole device', r[0].fix)

    def test_writable_base_warns(self):
        p = self.card()
        os.chmod(p, 0o644)
        self.assertTrue(any('chmod a-w' in (x.fix or '') for x in doctor.check_base(p, 'x08-03', UNITS, 'ZE1')))

    def test_ambiguous_unit_asks(self):
        p = self.card(skin='SK14ELNI.017')       # G214 on the 2017 database: only ME0 fits
        self.assertIn('ME0', doctor.check_base(p, 'x08-03', UNITS)[0].text)
        r = doctor.check_base(p, 'x08-03', UNITS, 'NOPE')
        self.assertIn('--unit', r[0].fix)


class TestOsm(Tmp):
    BOX = (-25.0, 63.0, -12.5, 67.0)
    NOW = 1_800_000_000

    def make(self, **kw):
        p = os.path.join(self.d, 'x.osm.pbf')
        pbf(p, **kw)
        return p

    def test_header_with_and_without_compression(self):
        for packed in (False, True):
            h = doctor.pbf_header(self.make(bbox=self.BOX, timestamp=self.NOW, packed=packed))
            self.assertEqual(h['timestamp'], self.NOW)
            for a, b in zip(h['bbox'], self.BOX):
                self.assertAlmostEqual(a, b, 6)

    def test_fresh_and_covering(self):
        p = self.make(bbox=self.BOX, timestamp=self.NOW - 5 * 86400)
        r = doctor.check_osm(p, {'capital': (-22.1, 63.8, -21.4, 64.3)}, now=self.NOW)
        self.assertEqual(levels(r), [OK, OK])
        self.assertIn('5 days', r[0].text)

    def test_old_extract_warns(self):
        p = self.make(bbox=self.BOX, timestamp=self.NOW - 200 * 86400)
        r = doctor.check_osm(p, {}, now=self.NOW)
        self.assertEqual(r[0].level, WARN)
        self.assertIn('200 days', r[0].text)
        self.assertEqual(doctor.check_osm(p, {}, max_age=365, now=self.NOW)[0].level, OK)

    def test_age_falls_back_to_the_file_date(self):
        p = self.make(bbox=self.BOX)
        old = time.time() - 400 * 86400
        os.utime(p, (old, old))
        self.assertEqual(doctor.check_osm(p, {})[0].level, WARN)

    def test_area_outside_the_extract_fails(self):
        p = self.make(bbox=self.BOX, timestamp=self.NOW)
        r = doctor.check_osm(p, {'capital': (-22.1, 63.8, -21.4, 64.3), 'far': (19.0, 59.7, 31.6, 70.1)}, now=self.NOW)
        self.assertEqual(r[1].level, FAIL)
        self.assertIn('far', r[1].text)
        self.assertNotIn('capital', r[1].text)

    def test_box_may_overhang_a_little(self):
        p = self.make(bbox=self.BOX, timestamp=self.NOW)
        self.assertEqual(doctor.check_osm(p, {'a': (-25.05, 63.0, -12.5, 67.0)}, now=self.NOW)[1].level, OK)

    def test_no_bbox_in_header_warns(self):
        r = doctor.check_osm(self.make(timestamp=self.NOW), {'a': (0, 0, 1, 1)}, now=self.NOW)
        self.assertEqual(levels(r), [OK, WARN])

    def test_not_a_pbf_and_missing(self):
        junk = os.path.join(self.d, 'j.pbf')
        with open(junk, 'wb') as f:
            f.write(b'<?xml version="1.0"?><osm>' + b' ' * 100)
        self.assertEqual(doctor.check_osm(junk, {})[0].level, FAIL)
        self.assertEqual(doctor.check_osm(os.path.join(self.d, 'no.pbf'), {})[0].level, FAIL)
        self.assertEqual(doctor.check_osm(None, {})[0].level, FAIL)
        empty = os.path.join(self.d, 'e.pbf')
        open(empty, 'wb').close()
        self.assertEqual(doctor.check_osm(empty, {})[0].level, FAIL)

    def test_boxes_from_lists_and_tables(self):
        self.assertEqual(doctor.norm_box([1, 2, 3, 4]), (1, 2, 3, 4))
        self.assertEqual(doctor.norm_box({'lon_min': 1, 'lon_max': 3, 'lat_min': 2, 'lat_max': 4}), (1, 2, 3, 4))


class TestInputs(unittest.TestCase):
    def test_generate_needs_the_register(self):
        data = {'addresses': '/a.csv', 'postcodes': '/p.csv'}
        self.assertEqual(levels(doctor.check_inputs('generate', data, exists=lambda p: True)), [OK, OK])
        r = doctor.check_inputs('generate', data, exists=lambda p: p == '/p.csv')
        self.assertEqual(levels(r), [FAIL, OK])
        self.assertIn('addr step', r[0].text)
        self.assertEqual(doctor.check_inputs('generate', {}, exists=lambda p: True)[0].level, FAIL)

    def test_area_mode_without_addresses_warns(self):
        r = doctor.check_inputs('area', {'addresses': '/a.csv'}, 'register', exists=lambda p: False)
        self.assertEqual(levels(r), [WARN])
        self.assertIn('address search', r[0].text)
        self.assertEqual(doctor.check_inputs('area', {}, 'osm'), [])

    def test_coast_and_turns_are_made_when_missing(self):
        r = doctor.check_inputs('generate', {'addresses': '/a', 'postcodes': '/p', 'coast': '/c', 'turns': '/t'},
                                exists=lambda p: p in ('/a', '/p', '/t'))
        self.assertEqual(levels(r), [OK, OK, WARN, OK])
        self.assertIn('OSM extract', r[2].text)

    def test_cws_url(self):
        self.assertEqual(doctor.check_cws('http://x')[0].level, OK)
        r = doctor.check_cws(None)
        self.assertEqual(r[0].level, WARN)
        self.assertIn('Nissan', r[0].text)


class TestCommand(Tmp):
    def setUp(self):
        super().setUp()
        self.profile = os.path.join(self.d, 'profiles', 'tiny.toml')
        os.makedirs(os.path.dirname(self.profile))
        with open(self.profile, 'w') as f:
            f.write('''name = "tiny"
[build]
mode = "generate"
[card_naming]
prefix = "XX"
units = ["ZE0", "ZE1"]
[units.ZE0]
version = "14/11/17/01"
[units.ZE1]
version = "17/09/01/01"
[areas.town]
relations = [1]
cells = ["B58R080R"]
bbox = [-22.0, 64.0, -21.5, 64.3]
''')
        self.pbf = os.path.join(self.d, 'x.osm.pbf')
        pbf(self.pbf, bbox=(-25, 63, -13, 67), timestamp=int(time.time()) - 86400)
        self.csv = os.path.join(self.d, 'a.csv')
        self.local = os.path.join(self.d, 'local.toml')
        with open(self.local, 'w') as f:
            f.write('[data]\naddresses = "%s"\npostcodes = "%s"\n' % (self.csv, self.csv))
        open(self.csv, 'w').close()

    def run_doctor(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = doctor.main(['--profile', self.profile, '--local', self.local, '--work', self.d + '/w',
                                '--osm', self.pbf, *argv], build)
        return code, out.getvalue()

    def test_a_good_setup_passes_with_a_warning(self):
        base = self.card()
        code, text = self.run_doctor('--base', base, '--out', self.d + '/cards/builds/XX-001-ZE1-a.img')
        self.assertEqual(code, 0, text)
        self.assertIn('for unit ZE1', text)
        self.assertIn('WARN  cws_url', text)
        self.assertIn('      Fix: ', text)
        self.assertTrue(text.rstrip().endswith('0 failures'), text)

    def test_the_unit_comes_from_the_output_name(self):
        base = self.card()
        code, text = self.run_doctor('--base', base, '--out', self.d + '/cards/builds/XX-001-ZE0-a.img')
        self.assertEqual(code, 1)
        self.assertIn('unit ZE0 is G214', text)

    def test_qy8_point_search_draws_no_warning(self):
        prof = os.path.join(self.d, 'profiles', 'qy8_poi.toml')
        with open(prof, 'w') as f:
            f.write('''name = "qy8_poi"
country = 620
format = "x08-03"
[build]
mode = "area"
point = true
[areas.town]
relations = [1]
cells = ["B58R080R"]
bbox = [-22.0, 64.0, -21.5, 64.3]
[grid]
cells = ["B58R080R"]
''')
        results = doctor.run_checks({'profile': prof, 'base': self.card(), 'work': self.d + '/w',
                                     'osm': self.pbf, 'out': self.d + '/out.img'}, build, quick=True)
        self.assertNotIn('POI search', {r.name for r in results})

    def test_a_missing_base_exits_nonzero(self):
        code, text = self.run_doctor()
        self.assertEqual(code, 1)
        self.assertIn('FAIL  base card', text)
        self.assertIn('the build will not work yet', text)

    def test_bad_flags(self):
        with self.assertRaises(SystemExit):
            doctor.parse(['--nope'])
        with self.assertRaises(SystemExit):
            doctor.parse(['--base'])

    def test_no_words_about_tooling_in_user_text(self):
        for mod in (doctor, cardinfo):
            with open(mod.__file__) as f:
                text = f.read().lower()
            for word in ('claude', 'anthropic', 'assistant', ' ai '):
                self.assertNotIn(word, text)

class TestAreaModeReadsTheProfile(Tmp):
    """A country build takes its inputs from the profile, so doctor checks those and says what it skips."""

    def setUp(self):
        super().setUp()
        self.profile = os.path.join(self.d, 'profiles', 'demo.toml')
        os.makedirs(os.path.dirname(self.profile))
        with open(self.profile, 'w') as f:
            f.write('name = "demo"\ncountry = 246\nformat = "x08-02"\n[build]\nmode = "area"\nlocal = "local.toml"\n'
                    '[source]\nosm = "old.osm.pbf"\n[areas.demo]\nrelations = [1]\ncells = ["B58R050R"]\n'
                    'bbox = [25.0, 61.0, 26.0, 62.0]\n[grid]\ncells = ["B58R050R"]\n[addr]\nsource = "register"\n'
                    '[data]\naddresses = "profile.csv"\n')
        self.seen = {}
        for name, fn in (('check_osm', lambda path, *a, **k: self.seen.update(osm=path) or []),
                         ('check_inputs', lambda mode, data, *a, **k: self.seen.update(data=data) or []),
                         ('check_tools', lambda *a, **k: []), ('check_base', lambda *a, **k: []),
                         ('check_disk', lambda *a, **k: []), ('check_out_dir', lambda *a, **k: [])):
            self.addCleanup(setattr, doctor, name, getattr(doctor, name))
            setattr(doctor, name, fn)

    def checks(self, local):
        with open(os.path.join(self.d, 'local.toml'), 'w') as f:
            f.write(local)
        return {r.name: r for r in doctor.run_checks({'profile': self.profile}, build)}

    def test_the_extract_and_addresses_are_the_profiles(self):
        r = self.checks('[data]\npbf = "new.osm.pbf"\naddresses = "local.csv"\n')
        self.assertEqual(os.path.basename(self.seen['osm']), 'old.osm.pbf')
        self.assertEqual(os.path.basename(self.seen['data']['addresses']), 'profile.csv')
        self.assertEqual(r['local file'].level, WARN)
        self.assertIn('addresses', r['local file'].text)
        self.assertIn('pbf', r['local file'].text)

    def test_a_local_file_without_inputs_is_not_mentioned(self):
        self.assertNotIn('local file', self.checks(''))

    def test_cws_url_in_the_local_file_is_written_by_a_country_build(self):
        r = self.checks('cws_url = "http://x"\n')['cws_url']
        self.assertEqual(r.level, OK)
        self.assertIn('the build writes it', r.text)
        r = self.checks('')['cws_url']
        self.assertEqual(r.level, WARN)
        self.assertIn('local file', r.fix)

    def test_a_units_own_cws_url_does_not_count_in_a_country_build(self):
        with open(os.path.join(self.d, 'local.toml'), 'w') as f:
            f.write('[units.ZE1]\ncws_url = "http://x"\n')
        r = {r.name: r for r in doctor.run_checks({'profile': self.profile, 'unit': 'ZE1'}, build)}
        self.assertEqual(r['cws_url'].level, WARN)


class TestQuick(TestCommand):
    def args(self, **kw):
        a = {'profile': self.profile, 'local': self.local, 'work': self.d + '/w', 'osm': self.pbf,
             'out': self.d + '/cards/builds/XX-001-ZE1-a.img'}
        a.update(kw)
        return a

    def test_quick_skips_disk_inputs_and_cws(self):
        base = self.card()
        names = {r.name for r in doctor.run_checks(self.args(base=base), build, quick=True)}
        full = {r.name for r in doctor.run_checks(self.args(base=base), build)}
        self.assertTrue(names < full)
        self.assertTrue({'cws_url'} <= full - names)
        self.assertIn('OSM extract', names)

    def test_a_good_setup_lists_no_ok_lines(self):
        text, failed = doctor.quick(self.args(base=self.card()), build)
        self.assertFalse(failed)
        self.assertNotIn('OK', text)      # only the lines that are not OK; the test card's size draws warnings
        self.assertNotIn('failures', text)

    def test_a_missing_extract_fails_and_says_what_to_do(self):
        text, failed = doctor.quick(self.args(base=self.card(), osm=self.d + '/none.osm.pbf'), build)
        self.assertTrue(failed)
        self.assertIn('is not there', text)
        self.assertIn('Fix:', text)
        self.assertNotIn('failures', text)

    def test_a_base_of_the_wrong_unit_fails(self):
        text, failed = doctor.quick(self.args(base=self.card(), out=self.d + '/cards/builds/XX-001-ZE0-a.img'), build)
        self.assertTrue(failed)
        self.assertIn('unit ZE0 is G214', text)

    def test_a_restamp_needs_no_extract(self):
        text, failed = doctor.quick(self.args(base=self.card(), osm=self.d + '/none.osm.pbf', **{'no-extract': True}),
                                    build)
        self.assertFalse(failed)


class TestBuildStart(TestCommand):
    """build.start_checks: the quick checks as a build runs them."""

    def go(self, args, profile=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                build.start_checks(profile or self.profile, args)
                return None, out.getvalue()
            except SystemExit as e:
                return str(e), out.getvalue()

    def test_a_failure_stops_the_build_and_names_the_way_out(self):
        err, text = self.go({'base': self.d + '/none.img', 'osm': self.pbf, 'local': self.local})
        self.assertIn('--no-doctor', err)
        self.assertIn('FAIL  base card', text)

    def test_a_good_setup_goes_on(self):
        err, text = self.go({'base': self.card(), 'osm': self.pbf, 'local': self.local,
                             'out': self.d + '/cards/builds/XX-001-ZE1-a.img'})
        self.assertIsNone(err)
        self.assertNotIn('FAIL', text)

    def test_no_doctor_is_taken_out_of_the_arguments(self):
        # build.main strips the flag before it checks for stray arguments
        with open(os.path.join(os.path.dirname(build.__file__), 'build.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn("skip_doctor = '--no-doctor' in argv", src)




class TestOutDir(unittest.TestCase):
    def test_a_missing_folder_under_a_writable_one_is_fine(self):
        with tempfile.TemporaryDirectory() as d:
            r = doctor.check_out_dir(os.path.join(d, 'a', 'b'))
            self.assertEqual(r[0].level, OK)

    def test_a_folder_under_a_file_fails(self):
        with tempfile.NamedTemporaryFile() as f:
            r = doctor.check_out_dir(os.path.join(f.name, 'x'))
            self.assertEqual(r[0].level, FAIL)


if __name__ == '__main__':
    unittest.main()
