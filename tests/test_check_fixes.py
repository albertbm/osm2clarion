# SPDX-License-Identifier: GPL-3.0-or-later
"""Inputs the tools used to die on with a bare AttributeError, TypeError or IndexError."""
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tools' / 'addr'))
sys.path.insert(0, str(ROOT / 'tests'))
import bg_encode
import card_verify
import cws_sys
import doctor
import drstr_refresh
import fakecard
import lev_file
import lev_l6
import rd_check
import wizard

try:
    import shapely  # noqa: F401
    HAVE_SHAPELY = True
except ImportError:
    HAVE_SHAPELY = False


class TestMirror(unittest.TestCase):
    def test_ind_file_keeps_its_first_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            img, out = os.path.join(tmp, 'c.img'), os.path.join(tmp, 'out')
            fakecard.make(img, {'REFER001': {'POINT001.DAT.ind': b'\x01\x02\x03\x04' + b'\0' * 1000}})
            subprocess.run([sys.executable, str(ROOT / 'tools' / 'diag' / 'mirror.py'), img, out], check=True,
                           capture_output=True)
            p = os.path.join(out, 'REFER001', 'POINT001.DAT.ind')
            self.assertEqual(os.path.getsize(p), 1004)
            with open(p, 'rb') as f:
                self.assertEqual(f.read(4), b'\x01\x02\x03\x04')


class TestDrstrRefresh(unittest.TestCase):
    def test_card_without_drstr_says_so(self):
        ed = mock.Mock()
        ed.find.return_value = None
        with mock.patch.object(drstr_refresh, 'Editor', return_value=ed):
            with self.assertRaisesRegex(AssertionError, 'DRSTR001.DAT not on the card'):
                drstr_refresh.refresh('c.img', {('MAPAL001', 'A.DAT'): 5})


class TestRdCheck(unittest.TestCase):
    def test_tallies_are_zero_after_an_early_return(self):
        check = rd_check.check_counts
        check.no_entry = check.beside = check.barred = 7       # left over from an earlier record
        with mock.patch.object(rd_check.clarion_rd, 'parse_record', return_value={}):
            rd_check.check(b'\0' * 64)
        self.assertEqual((check.oneway, check.no_entry, check.beside, check.barred), (0, 0, 0, 0))


class TestLevFile(unittest.TestCase):
    def test_missing_section_is_named(self):
        with self.assertRaisesRegex(ValueError, '0 sections, section 0 is needed'):
            lev_file.section(dict(sections=[]), 0)

    def test_layer_of_creates_and_counts(self):
        rec = dict(layers={}, nlayers=3)
        g = lev_l6.layer_of(rec, 25, 0)
        g['shapes'].append(1)
        self.assertIs(lev_l6.layer_of(rec, 25, 0), g)
        self.assertEqual(rec['nlayers'], 26)

    def test_bg_box_of_nothing_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'no populated record'):
            bg_encode.data_box_arcmin(1, [dict(_recs={}, y=0, x=0)])

    def test_a_box_edge_on_a_whole_arc_minute_stays_on_it(self):
        """Float noise must not push the box of a cell at y mesh 98 one minute out."""
        from fractions import Fraction as F
        import math
        from clarion_bg import LEVELS, tile_cell
        yb, xb = tile_cell('B62R047R')
        L = LEVELS[1]
        n = L['dir_meshes']
        w, h = F(n, L['cols']), F(n, L['rows']) / F(3, 2)
        for row in range(L['rows']):
            for col in range(L['cols']):
                lon, lat = F(xb - 924) + col * w, F(yb) / F(3, 2) + row * h
                want = (math.ceil((lat + h) * 60), math.floor(lat * 60), math.floor(lon * 60), math.ceil((lon + w) * 60))
                self.assertEqual(bg_encode.data_box_arcmin(1, [dict(_recs={row: [col]}, y=yb, x=xb)]), want, (row, col))


class TestDoctorPbf(unittest.TestCase):
    def read(self, raw):
        with tempfile.NamedTemporaryFile(suffix='.pbf') as f:
            f.write(struct.pack('>I', len(raw[0])) + raw[0] + raw[1])
            f.flush()
            return doctor.pbf_header(f.name)

    def test_bytes_valued_size_is_a_value_error(self):
        with self.assertRaisesRegex(ValueError, 'bad header size'):
            self.read((b'\x0a\x09OSMHeader' + b'\x1a\x01x', b''))     # field 3 length-delimited

    def test_bytes_valued_timestamp_is_a_value_error(self):
        body = b'\x82\x02\x01x'                                       # field 32, wire type 2
        blob = b'\x0a' + bytes([len(body)]) + body
        with self.assertRaisesRegex(ValueError, 'bad header timestamp'):
            self.read((b'\x0a\x09OSMHeader' + b'\x18' + bytes([len(blob)]), blob))


class TestCwsChain(unittest.TestCase):
    def test_contiguous_chain_needs_a_size(self):
        with self.assertRaisesRegex(ValueError, 'needs its size'):
            cws_sys.Volume.chain(object.__new__(cws_sys.Volume), 2, contiguous=True)


class TestWizardEnv(unittest.TestCase):
    def test_card_tiles_without_a_build_says_so(self):
        with self.assertRaisesRegex(TypeError, 'build object or a card_tiles hook'):
            wizard.Env().card_tiles('card.img')


class TestCardVerifyTowns(unittest.TestCase):
    def test_one_element_ladder_is_counted_not_indexed(self):
        import addre_io
        plain = {'REFER001/ADDRE001.DAT': b'a', 'REFER001/ICODE001.DAT': b'i'}
        with mock.patch.object(card_verify, 'icode_town_rows', return_value=['REYKJAVIK']), \
                mock.patch.object(addre_io, 'Addre', return_value=mock.Mock(names=[b'r'])), \
                mock.patch.object(addre_io, 'parse_name_record', return_value=dict(name='X', levels=(3,))):
            r = card_verify.check_towns(plain, {('X', 'REYKJAVIK')})
        self.assertFalse(r['passed'])
        self.assertIn('one-element ladder', ' '.join(r['notes']))


@unittest.skipUnless(HAVE_SHAPELY, 'shapely not installed')
class TestShapely(unittest.TestCase):
    def test_region_wants_a_box_or_relations(self):
        import osm_roads
        with self.assertRaisesRegex(ValueError, 'box or relation'):
            osm_roads.region('x.pbf')

    def test_ladders_skip_sub_parcel_records(self):
        import build_point
        whole = dict(lat=0xc | 0x30 | 0x300, lon=0xc | 0x30 | 0x300, xw=0, y=0, levels=(1,))
        sub = dict(lat=1, lon=1, xw=0, y=0, levels=(2,))
        self.assertIsNone(build_point.code_rc(1, 1))
        self.assertIsNotNone(build_point.code_rc(whole['lat'], whole['lon']))
        self.assertEqual(build_point.Ladders([sub, whole]).lvs, [(1,)])


if __name__ == '__main__':
    unittest.main()
