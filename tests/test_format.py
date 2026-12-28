#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The two map formats in clarion_format: X08-03-00 (QY8) and X08-02-00 (QY7).

Built in code. One case reads a factory QY7 tile and skips without it:

    OSM2CLARION_QY7_TILE=B68R048R.DAT python3 -m unittest tests.test_format
"""
import contextlib
import io
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))

import clarion_format
import clarion_profile
import clarion_tile
import fa_encode
import rd_build
import rd_encode
import road_strip
import sec4_write
import tile_header
import tile_recode
import tile_scan

QY7, QY8 = clarion_format.X08_02, clarion_format.X08_03
PLAIN = bytes(range(256)) * 7 + b'\x00\x19' * 50


def pairs_body(lengths, size):
    """A slot body: (compressed words, plain words) per record, the rest 0xff."""
    b = bytearray(b'\xff' * size)
    for k, (ln, x) in enumerate(lengths):
        struct.pack_into('>II', b, 8 * k, ln, x)
    return bytes(b)


def sec2_level2_tile(fmt):
    """A tile with one section-2 level-2 directory holding two compressed records."""
    recs = [fmt.deflate(PLAIN), fmt.deflate(PLAIN[:300])]
    body = clarion_format.slot_body(2, dict(fmt.levels[2])[2])
    slot = dict(tag=0, body=pairs_body([(len(r) // 2, n // 2) for r, n in zip(recs, (len(PLAIN), 300))], body),
                recs=[dict(k=k, raw=r, words=0) for k, r in enumerate(recs)])
    D = dict(kind=0x2046, ab=(0x20, 0x20), y=0x68, x=0xffb8, typ=dict(fmt.levels[2])[2],
             box=(1, 2, 3, 4), body=body, slots={0: slot}, nslots=32)
    sec1 = dict(id=1, levels=[dict(level=l, typ=t, dirs=[]) for l, t in fmt.levels[1]])
    sec2 = dict(id=2, levels=[dict(level=l, typ=t, dirs=[D] if l == 2 else []) for l, t in fmt.levels[2]])
    t = dict(sections=[sec1, sec2])
    for sec in t['sections']:
        nw, _, _ = clarion_tile.table_words(sec)
        sec['count'] = -(-2 * nw // 256)
    t['header'] = tile_header.author(tile_header.level_groups(t, fmt), [(1, []), (2, [(2, 0, (1, 2, 3, 4))])],
                                     clarion_profile.EUROPE_BOUNDS, '14/04/12/01', fmt=fmt)
    return clarion_tile.write_tile(t), recs


class TestFormats(unittest.TestCase):

    def test_qy8_values_unchanged(self):
        self.assertIs(clarion_format.DEFAULT, QY8)
        self.assertEqual(tile_header.IDENT[0xa0], 'FORMAT VERSION X08-03-00')
        self.assertEqual(tile_header.SECT_SLOTS, 300)
        self.assertEqual(tile_header.LEVELS[2], [(5, 0x81), (4, 0x81), (2, 0x81), (1, 0x90)])

    def test_qy7_header(self):
        h, _ = sec2_level2_tile(QY7)
        self.assertIs(clarion_format.of_header(h), QY7)
        self.assertEqual(h[0x40:0x4e].decode('utf-16-be'), 'HITACHI')
        self.assertEqual(h[0x3ac:0x3ae], b'\0\0')
        self.assertEqual(h[0x4ac:0x5cc], bytes(0x120))
        self.assertEqual(h[0x2a0:0x2ac], bytes(12), 'zero fill after the level table')
        self.assertEqual(struct.unpack_from('>IH', h, 0x800 + 6 * 340)[0], 0xffffffff)
        self.assertEqual(h[0xffe:0x1000], b'\0\0')
        self.assertEqual(tile_header.check(h[:0x1000]), [])

    def test_qy8_header_reads_as_qy8(self):
        h, _ = sec2_level2_tile(QY8)
        self.assertIs(clarion_format.of_header(h), QY8)
        self.assertEqual(tile_header.check(h[:0x1000]), [])

    def test_unknown_header_is_qy8(self):
        self.assertIs(clarion_format.of_header(b'\xff' * 0x1000), QY8)

    def test_a_letter_with_a_stroke_keeps_its_base_letter(self):
        with mock.patch.object(clarion_format, 'PLAIN_LETTERS', True):
            self.assertEqual(clarion_format.X08_02.text('GENERAŁA ŻÓŁKIEWSKIEGO'), 'GENERALA ZÓLKIEWSKIEGO'.encode('latin-1'))
            self.assertEqual(clarion_format.X08_02.text('STRŒGET'), b'STROEGET')
            self.assertEqual(clarion_format.X08_03.text('ŁÓDŹ'), 'ŁÓDŹ'.encode('utf-8'))

    def test_without_the_option_factory_spellings_still_apply(self):
        self.assertFalse(clarion_format.PLAIN_LETTERS)
        self.assertEqual(clarion_format.X08_02.text('STRŒGET'), b'STROEGET')
        self.assertEqual(clarion_format.X08_02.text('GENERAŁA'), b'GENERALA')
        self.assertEqual(clarion_format.X08_02.text('ŻÓŁKIEWSKIEGO'), 'ZÓLKIEWSKIEGO'.encode('latin-1'))

    def test_the_option_only_adds_letters_without_factory_spellings(self):
        for enabled in (False, True):
            with mock.patch.object(clarion_format, 'PLAIN_LETTERS', enabled):
                self.assertEqual(QY7.text('ĦıŦŊĸĿ'), b'HiTNkL' if enabled else b'?????L')
                self.assertEqual(QY7.text('FRANJE TUĐMANA, đ, GROẞE STRAẞE'), b'FRANJE TUDJMANA, dj, GROSSE STRASSE')
                self.assertEqual(QY7.text('ŁŒŐŰO\u030bU\u030b'), 'LOEÔÛÔÛ'.encode('latin-1'))

    def test_a_qy7_key_follows_the_names_spelling(self):
        import addre_io, inter_io, point_v5
        sys.path.insert(0, str(ROOT / 'tools' / 'addr'))
        import settle
        name = 'TRG DOKTORA FRANJE TUĐMANA'
        # QY8 keeps the letter in the name and folds it to D in the key
        self.assertEqual(clarion_format.X08_03.text(name).decode('utf-8'), name)
        self.assertEqual(addre_io.fold_key(name), 'TRG DOKTORA FRANJE TUDMANA')
        # QY7 spells it DJ, and every writer cuts the key from that spelling
        card = QY7.text(name).decode(QY7.codec)
        self.assertEqual(card, 'TRG DOKTORA FRANJE TUDJMANA')
        self.assertEqual(addre_io.fold_key(card).upper(), card)
        self.assertEqual(inter_io.search_key(card), card)
        self.assertEqual(point_v5.search_key(point_v5.text(point_v5.facility_text(name)).decode(QY7.codec)), card)
        self.assertEqual(settle.folder(QY7)('Đakovo'), 'DJAKOVO')
        self.assertEqual(settle.folder(clarion_format.X08_03)('Đakovo'), 'DAKOVO')
        self.assertEqual(addre_io.fold_key(QY7.text('GROẞE STRAẞE').decode(QY7.codec)), 'GROSSE STRASSE')

    def test_the_option_is_the_profiles(self):
        try:
            clarion_profile.load('poland')
            self.assertTrue(clarion_format.PLAIN_LETTERS)
            clarion_profile.load('finland')
            self.assertTrue(clarion_format.PLAIN_LETTERS)     # Sami names
            clarion_profile.load('iceland')
            self.assertFalse(clarion_format.PLAIN_LETTERS)
            self.assertNotIn(clarion_format.PLAIN_ENV, os.environ)
        finally:
            clarion_format.plain_letters(False)

    def test_map_letters_needs_upper_names(self):
        """A slot holds the capital only: mixed-case labels would come out as ŚlĄska."""
        import tomllib
        path = os.path.join(clarion_profile.ROOT, 'profiles', 'poland.toml')
        with open(path, 'rb') as f:
            data = tomllib.load(f)
        data['build'] = dict(data['build'], map_letters='pl', upper_names=False)
        try:
            with self.assertRaises(SystemExit) as e:
                clarion_profile.Profile(data, path)
            self.assertIn('upper_names', str(e.exception))
            data['build']['upper_names'] = True
            clarion_profile.Profile(data, path)
        finally:
            clarion_format.map_letters('')
            clarion_format.plain_letters(False)

    def test_map_letters(self):
        try:
            self.assertEqual(QY7.label('Ślężna'), QY7.text('Ślężna'))
            clarion_format.map_letters('pl')
            self.assertEqual(os.environ[clarion_format.MAP_LETTERS_ENV], 'pl')
            self.assertEqual(QY7.label('ŁÓDŹ ŻABKA'), b'\xa3\xd3D\xb1 \xb3ABKA')
            self.assertEqual(QY7.label('Gdańsk'), b'Gda\xa5sk')
            self.assertEqual(QY7.text('ŁÓDŹ'), b'L\xd3DZ')    # text() itself, e.g. for search, keeps folding
            import bg_osm
            self.assertEqual(bg_osm.fold('Park Władysława'), b'PARK W\xa3ADYS\xa3AWA')
            self.assertEqual(bg_osm.fold('Łódź'), b'\xa3\xd3D\xb1')       # Ó is Latin-1's own
            self.assertEqual(bg_osm.fold('Łódź'), b'\xa3\xd3D\xb1')       # Ó is Latin-1's own
            self.assertRaises(ValueError, clarion_format.map_letters, 'xx')
            clarion_format.map_letters('hr')                  # a slot comes before the factory's spelling (Đ as DJ)
            self.assertEqual(QY7.label('Franje Tuđmana'), b'Franje Tu\xa5mana')
            self.assertEqual(QY7.text('Franje Tuđmana'), b'Franje Tudjmana')
            clarion_format.map_letters('ro')                  # the font has no comma-below letters: the cedilla ones are drawn
            self.assertEqual(QY7.label('TIMIȘOARA'), QY7.label('TIMIŞOARA'))
            self.assertEqual(QY7.label('Þingvellir Æðey'), b'\xdeingvellir \xc6\xf0ey')     # Latin-1 letters need no set
        finally:
            clarion_format.map_letters('')
        self.assertNotIn(clarion_format.MAP_LETTERS_ENV, os.environ)
        import bg_osm
        self.assertEqual(bg_osm.fold('Park Władysława w Łodzi, Ółta'), b'PARK WLADYSLAWA W LODZI, \xd3LTA')      # no set: Latin-1's own letters stay

    def test_list_letters_needs_map_letters(self):
        import tomllib
        path = os.path.join(clarion_profile.ROOT, 'profiles', 'poland.toml')
        with open(path, 'rb') as f:
            data = tomllib.load(f)
        data['build'] = dict(data['build'], list_letters=True)
        data['build'].pop('map_letters', None)
        try:
            with self.assertRaises(SystemExit) as e:
                clarion_profile.Profile(data, path)
            self.assertIn('map_letters', str(e.exception))
            data['build'].update(map_letters='pl', upper_names=True)
            clarion_profile.Profile(data, path)
            self.assertTrue(clarion_format.LIST_LETTERS)
        finally:
            clarion_format.list_letters(False)
            clarion_format.map_letters('')

    def test_list_letters(self):
        import addre_io
        import point_v5
        self.assertRaises(ValueError, clarion_format.list_letters, True)   # needs map_letters
        try:
            clarion_format.map_letters('pl')
            self.assertEqual(QY7.text('ŁÓDŹ'), b'L\xd3DZ')             # off: text() folds
            clarion_format.list_letters(True)
            self.assertEqual(os.environ[clarion_format.LIST_LETTERS_ENV], '1')
            self.assertEqual(QY7.text('ŁÓDŹ'), b'\xa3\xd3D\xb1')
            self.assertEqual(point_v5.facility_text('ŻABKA'), b'\xb3ABKA')
            stored = QY7.text('ŚLĘŻNA').decode('latin-1')
            self.assertEqual(addre_io.fold_key(stored), 'SLEZNA')       # the key stays what the keyboard types
            self.assertEqual(point_v5.search_key(QY7.text('ŁÓDŹ KALISKA').decode('latin-1')), 'LODZ KALISKA')
            self.assertEqual(clarion_format.unslot_key('\xa3\xa4\xa2\xbc\xa9\xa5\xb1\xb3\xd3'), 'LACSENZZ\xd3')
        finally:
            clarion_format.list_letters(False)
            clarion_format.map_letters('')
        self.assertNotIn(clarion_format.LIST_LETTERS_ENV, os.environ)
        self.assertEqual(QY7.text('ŁÓDŹ'), b'L\xd3DZ')

    def test_deflate(self):
        for fmt, magic, pad in ((QY7, b'\x78\x9c', 4), (QY8, b'\x58\x85', 2)):
            for n in range(1, 40):
                z = fmt.deflate(PLAIN[:n * 37])
                self.assertEqual(z[:2], magic)
                self.assertEqual(len(z) % pad, 0)
                self.assertEqual(fmt.inflate(z), PLAIN[:n * 37])

    def test_qy8_deflate_is_the_encoders(self):
        for n in range(1, 40):
            c = zlib.compressobj(6, zlib.DEFLATED, 13, 8)
            z = c.compress(PLAIN[:n * 37]) + c.flush()
            self.assertEqual(QY8.deflate(PLAIN[:n * 37]), z + b'\0' * (len(z) % 2))

    def test_slot_body(self):
        self.assertEqual(clarion_format.slot_body(1, 0x80), 512)
        self.assertEqual(clarion_format.slot_body(2, 0x91), 512)
        self.assertEqual(clarion_format.slot_body(2, 0x81), 256)
        self.assertEqual(clarion_format.slot_body(4, 0x93), 256)

    def test_qy7_section2_level2_reads_back(self):
        d, recs = sec2_level2_tile(QY7)
        with tile_scan.TileScan(d) as t:
            got = list(t.records(section=2))
        self.assertEqual([r.raw() for r in got], recs)
        self.assertEqual(got[0].plain(), PLAIN)
        t = clarion_tile.read_tile(d)
        self.assertEqual(clarion_tile.write_tile(t), d)

    def test_profile_format(self):
        self.assertIs(clarion_profile.default().fmt, QY8)
        self.assertIs(clarion_profile.Profile({'format': 'x08-02'}).fmt, QY7)
        with self.assertRaises(SystemExit):
            clarion_profile.Profile({'format': 'x08-04'})

    def test_recode_synthetic(self):
        d, _ = sec2_level2_tile(QY7)
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, 'a.DAT'), os.path.join(tmp, 'b.DAT')
            Path(src).write_bytes(d)
            fmt, nrec, nz, differ = tile_recode.recode(src, out)
            self.assertEqual((fmt, nrec, nz, differ), (QY7, 2, 2, []))
            self.assertEqual(Path(out).read_bytes(), d)


class TestLatin1Labels(unittest.TestCase):
    """A QY7 label keeps every letter, in the factory's spelling where Latin-1 has none."""

    def qy7(self, s):
        return clarion_format.get('x08-02').text(s).decode('latin-1')

    def test_a_letter_with_a_factory_spelling_takes_it(self):
        self.assertEqual(self.qy7('Łódzka'), 'Lódzka')
        self.assertEqual(self.qy7('ULICA ŁĄKOWA'), 'ULICA LAKOWA')
        self.assertEqual(self.qy7('Őrség'), 'Ôrség')
        self.assertEqual(self.qy7('Cœur'), 'Coeur')

    def test_other_letters_lose_the_accent(self):
        self.assertEqual(self.qy7('Žižkova'), 'Zizkova')

    def test_a_decomposed_name_is_composed_first(self):
        self.assertEqual(self.qy7('HÄMEENTIE'), 'HÄMEENTIE')

    def test_facility_names_use_the_same_table(self):
        import point_v5
        self.assertIs(point_v5.NAME_FOLD, clarion_format.NAME_FOLD)

    def test_qy8_text_is_utf8_as_given(self):
        self.assertEqual(clarion_format.get('x08-03').text('Łódzka'), 'Łódzka'.encode('utf-8'))


class TestRoadStrip(unittest.TestCase):

    def test_empty_section2_dirs(self):
        self.assertEqual(rd_encode.make_dir(1, 0x68, 952, {})['kind'], 0x1046)
        self.assertEqual(rd_encode.make_dir(2, 0x68, 952, {})['x'], 952)
        d = rd_encode.make_dir(2, 0x68, 952, {}, QY7)
        self.assertEqual((d['kind'], d['body'], d['typ'], d['x']), (0x2046, 512, 0x91, 0xffb8))

    def test_extended_marker(self):
        self.assertTrue(tile_scan.is_extended(0x800000d0, 0x110))
        self.assertTrue(tile_scan.is_extended(0xffffffff, 0x7fffffff))
        self.assertFalse(tile_scan.is_extended(0x7fffffff, 0x7fffffff))
        self.assertFalse(tile_scan.is_extended(0xd0, 0x110))

    def test_cut_road_block(self):
        bg, names, road, extra = b'B' * 8, b'N' * 4, b'R' * 12, b'\x02\x42\0\0'
        w = [0] * 22
        w[2], w[20] = 0xfa, 0xf6
        w[7], w[8] = 12, 3
        w[9], w[10] = 15, 2
        w[11], w[12] = 17, 1
        for i in (13, 15, 17):
            w[i] = 0xffff
        rec = struct.pack('>22H', *w) + extra + road + bg + names
        out = road_strip.cut_road_block(rec)
        v = struct.unpack_from('>22H', out)
        self.assertEqual((v[7], v[8], v[9], v[10], v[11], v[12], v[20]), (0xffff, 0, 11, 2, 13, 1, 0xf6))
        self.assertEqual(out[44:], bg + names)
        self.assertIs(road_strip.cut_road_block(out), out)

    def test_strip_synthetic(self):
        d, _ = sec2_level2_tile(QY7)
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, 'B68R048R.DAT'), os.path.join(tmp, 'out.DAT')
            Path(src).write_bytes(d)
            cell, n_in, nkept, ncountry, _ = road_strip.strip(src, out, QY7)
            self.assertEqual((cell, n_in, nkept, ncountry), ('B68R048R', 2, 0, 0))
            b = Path(out).read_bytes()
            self.assertEqual(tile_header.check(b[:0x1000]), [])
            with tile_scan.TileScan(b) as t:
                self.assertEqual([s for s, _ in t.sections()], [1, 2])
                self.assertEqual(list(t.records()), [])
                self.assertEqual(len(list(t._dirs(2))), 2)
            with self.assertRaises(SystemExit):
                road_strip.strip(src, out, QY8)

    def test_strip_keeps_section4_as_country_records(self):
        d, _ = sec2_level2_tile(QY7)
        t = clarion_tile.read_tile(d)
        y, x = 0x68, 0xffb8
        D = sec4_write.make_dir(y, x, 0, {}, fmt=QY7)
        sign = [dict(key=7, groups=[dict(hdr=0x14, entries=[
            dict(dir=0x2800, pairs=[(sec4_write.FLAG, 3)], text=b'0=OULU')])])]
        code = sec4_write.parcel_code(y * 32 + 5, 952 * 32 + 9)
        long = sec4_write.encode(dict(code=code, country=246, subs=sign))
        comp = QY7.deflate(long)
        body = bytearray(sec4_write.ABSENT * 32)
        struct.pack_into('>II', body, 8 * 9, len(comp) // 2, len(long) // 2)
        D['slots'][5] = dict(tag=0, body=bytes(body), recs=[dict(k=9, raw=comp, words=len(long) // 2)])
        del D['empty_bodies'][5]
        sec = dict(id=4, levels=[dict(level=1, typ=0x93, dirs=[D])])
        sec['count'] = -(-2 * clarion_tile.table_words(sec)[0] // 256)
        t['sections'].append(sec)
        t['header'] = tile_header.author(tile_header.level_groups(t, QY7),
                                         [(1, []), (2, [(2, 0, (1, 2, 3, 4))]), (4, [(1, 0, (5, 6, 7, 8))])],
                                         clarion_profile.EUROPE_BOUNDS, '14/04/12/01', fmt=QY7)
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, 'B68R048R.DAT'), os.path.join(tmp, 'out.DAT')
            Path(src).write_bytes(clarion_tile.write_tile(t, clarion_tile.default_order(t)))
            self.assertEqual(road_strip.strip(src, out, QY7)[3], 1)
            b = Path(out).read_bytes()
        self.assertEqual(tile_header.check(b[:0x1000]), [])
        f, _ = tile_header.fields(b[:0x1000])
        self.assertEqual(f['box_rows'], [(1, []), (2, []), (4, [(1, 0, (5, 6, 7, 8))])])
        with tile_scan.TileScan(b) as ts:
            recs = list(ts.records(section=4))
            self.assertEqual([(r.slot, r.k) for r in recs], [(5, 9)])
            want = sec4_write.encode(dict(code=code, country=246))
            self.assertEqual(recs[0].plain(), want)
            self.assertEqual(len(want), 56)

    def test_section4_records_follow_the_format(self):
        plain, comp = sec4_write.record(3, 4, 246, fmt=QY7)
        self.assertEqual(comp[:2], b'\x78\x9c')
        self.assertEqual(len(comp) % 4, 0)
        self.assertEqual(zlib.decompress(comp), plain)
        self.assertEqual(sec4_write.record(3, 4, 246)[1][:2], b'\x58\x85')
        # a QY7 directory stores x less 1024; the parcel code takes the mesh's own x
        D = sec4_write.make_dir(0x68, 0xffb8, 246, {(2, 1): None}, fmt=QY7)
        got = struct.unpack_from('>2H', QY7.inflate(D['slots'][2]['recs'][0]['raw']))
        self.assertEqual(got, sec4_write.parcel_code(0x68 * 32 + 2, 952 * 32 + 1))

    def test_section4_merge_keeps_what_is_there(self):
        sign = [dict(key=7, groups=[dict(hdr=0x14, entries=[dict(dir=0x2800, pairs=[], text=b'0=OULU')])])]
        D = sec4_write.make_dir(0x68, 952, 578, {(2, 1): None})
        first = D['slots'][2]['recs'][0]['raw']
        self.assertEqual(sec4_write.add_records(D, 352, {(2, 6): sign, (4, 0): sign}), 2)
        self.assertEqual([r['k'] for r in D['slots'][2]['recs']], [1, 6])
        self.assertEqual(D['slots'][2]['recs'][0]['raw'], first)
        self.assertEqual(struct.unpack_from('>H', zlib.decompress(D['slots'][4]['recs'][0]['raw']), 16)[0], 352)
        self.assertEqual(list(D['slots']), [2, 4])
        self.assertNotIn(4, D['empty_bodies'])

    def test_section4_without_signposts_leaves_the_tile_alone(self):
        d, _ = sec2_level2_tile(QY7)
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, 'in.DAT'), os.path.join(tmp, 'out.DAT')
            Path(src).write_bytes(d)
            with contextlib.redirect_stdout(io.StringIO()):
                sec4_write.main([src, out, '--country', '246'])
            self.assertEqual(Path(out).read_bytes(), d)

    def test_section4_header_update(self):
        h = tile_header.author([(1, [(1, 0x92, 3)]), (2, [(1, 0x90, 1)]), (4, [(1, 0x93, 2)])],
                               [(1, []), (2, []), (4, [(1, 0, (10, 5, 20, 30))])],
                               clarion_profile.EUROPE_BOUNDS, '14/04/12/01', fmt=QY7)
        f, _ = tile_header.fields(sec4_write.update_header(bytes(h), 5, (12, 6, 15, 25)))
        self.assertEqual(f['level_groups'][2], (4, [(1, 0x93, 5)]))
        self.assertEqual(f['box_rows'][2], (4, [(1, 0, (12, 5, 15, 30))]))


class TestAreaStrip(unittest.TestCase):
    """Area mode strips the coarse file over the cells and nothing else."""

    @staticmethod
    def lev():
        def d(pairs):
            rows = [None] * 44
            for r in (27, 28, 31):
                rows[r] = [{'plain': bytes([r, k])} for k in range(pairs)]
            return dict(box=(120, 32, 904, 992), cols=44, y=32, x=65416, typ=0x91, pairs=pairs, rows=rows)
        return dict(fmt=QY8, fields=dict(box_rows=[(1, []), (2, [(4, 0, (1, 2, 3, 4))])]), sections=[
            dict(id=1, levels=[dict(level=4, typ=0x91, dirs=[d(88)])]),
            dict(id=2, levels=[dict(level=4, typ=0x81, dirs=[d(44)])])])

    def test_only_the_parcels_over_the_cells_lose_their_roads(self):
        lev = self.lev()
        n_in, kept = road_strip.cut_lev(lev, road_strip.cell_squares(['B58R048R']))
        road, graph = lev['sections'][0]['levels'][0]['dirs'][0], lev['sections'][1]['levels'][0]['dirs'][0]
        # B58R048R covers meshes y 88..95, x 952..959: L4 parcels rows 28..31, cols 24..27
        self.assertIsNotNone(road['rows'][27][2 * 24])        # row 27 is outside: kept
        self.assertEqual([r is None for r in road['rows'][28][2 * 24:2 * 28:2]], [True] * 4)
        self.assertIsNotNone(road['rows'][28][2 * 24 + 1])    # background pair stays
        self.assertIsNotNone(road['rows'][28][2 * 28])        # the next cell east keeps its roads
        self.assertIsNotNone(graph['rows'][27][24])
        self.assertIsNotNone(graph['rows'][28][28])
        self.assertTrue(all(graph['rows'][28][c] is None for c in range(24, 28)))
        self.assertTrue(all(graph['rows'][31][c] is None for c in range(24, 28)))
        self.assertEqual(lev['fields']['box_rows'][1], (2, [(4, 0, (1, 2, 3, 4))]))
        self.assertEqual((n_in, kept), (3 * 88 + 3 * 44, 3 * 88 + 3 * 44 - 8 - 8))

    def test_our_graph_fills_the_emptied_slots_of_a_file_that_kept_its_own(self):
        import lev_add_roads
        lev = self.lev()
        road_strip.cut_lev(lev, road_strip.cell_squares(['B58R048R']))
        old = lev['sections'][1]['levels'][0]['dirs']
        mine = dict(old[0], rows=[None] * 44)
        mine['rows'][28] = [None] * 44
        mine['rows'][28][25] = {'plain': b'ours'}
        D, = lev_add_roads.merge_dirs(old, mine)
        self.assertEqual(D['rows'][28][25], {'plain': b'ours'})
        self.assertEqual(D['rows'][28][28], {'plain': bytes([28, 28])})
        self.assertEqual(D['rows'][27][24], {'plain': bytes([27, 24])})
        self.assertEqual(lev_add_roads.merge_dirs([], mine), [mine])
        with self.assertRaises(SystemExit):
            lev_add_roads.merge_dirs(old, dict(mine, y=40))

    def test_only_the_cells_keeps_what_strip_leaves_out(self):
        lev = self.lev()
        road_strip.keep_lev_cells(lev, road_strip.cell_squares(['B58R048R']))
        graph = lev['sections'][1]['levels'][0]['dirs'][0]
        self.assertIsNone(graph['rows'][27])
        self.assertEqual([r is not None for r in graph['rows'][28][22:30]], [False, False, True, True, True, True, False, False])

    def test_a_level_3_directory_stores_its_x_unshifted(self):
        sq = road_strip.cell_squares(['B58R048R'])      # meshes y 88..95, x 952..959
        d = lambda x: dict(box=(96, 88, x, x + 8), cols=16, y=88, x=x, rows=[None] * 16)
        self.assertTrue(road_strip.parcel_in_cells(3, d(952), 0, 15, sq, 0))
        self.assertFalse(road_strip.parcel_in_cells(3, d(960), 0, 0, sq, 0))
        self.assertFalse(road_strip.parcel_in_cells(3, d(944), 0, 15, sq, 0))

    def test_no_cells_strips_the_whole_file(self):
        lev = self.lev()
        road_strip.cut_lev(lev)
        self.assertEqual(lev['sections'][1]['levels'][0]['dirs'], [])
        self.assertEqual(lev['fields']['box_rows'][1], (2, []))
        self.assertTrue(all(r is None for r in lev['sections'][0]['levels'][0]['dirs'][0]['rows'][27][::2]))


class TestQY7Roads(unittest.TestCase):
    def setUp(self):
        clarion_format.zone(None)     # another test may have loaded iceland's clock

    NODES = [(100, 200), (300, 400), (500, 600), (700, 800)]
    # three links meet at node 1
    CHAINS = [[(1, 0, 1, []), (2, 1, 2, [])], [(3, 1, 3, [])]]

    def shape_record(self, fmt, level=1, **kw):
        old = fa_encode.FMT
        fa_encode.FMT = fmt
        try:
            plain, _ = fa_encode.build_record(level, 0x5d, 949, 11, 23, self.NODES, self.CHAINS, country=246, **kw)
            return struct.unpack('>%dH' % (len(plain) // 2), plain), fa_encode.LAST.items
        finally:
            fa_encode.FMT = old

    def test_style_word_two_way_bit(self):
        old = fa_encode.FMT
        try:
            fa_encode.FMT = QY7
            self.assertEqual(fa_encode.style_word(None), 0x201e)
            self.assertEqual(fa_encode.style_word(50), 0x2029)
            self.assertEqual(fa_encode.style_word(50, oneway=True), 0x0029)
            fa_encode.FMT = QY8
            self.assertEqual(fa_encode.style_word(None), fa_encode.STYLE)
            self.assertEqual(fa_encode.style_word(50, oneway=True), 0x0029)
        finally:
            fa_encode.FMT = old

    def test_level1_string_header_and_tail(self):
        w7, _ = self.shape_record(QY7, rings=[False, True])
        w8, _ = self.shape_record(QY8, rings=[False, True])
        g = 22
        self.assertEqual((w7[g], w8[g]), (1, 1), 'one node with three links, on both')
        at = g + 2 * w7[g + 1 + 2 * 5]   # both chains default to layer 5
        self.assertEqual(w7[at + 3:at + 6:2], (0, 0))
        self.assertEqual(w8[at + 3:at + 6:2], (0x0004, 0x8008), 'Finland, two hours from UTC')
        self.assertEqual(w7[at + w7[at] + 3], 0x7000, 'the ring keeps its code')
        self.assertEqual(w8[at + w8[at] + 3], 0x7004)
        self.assertEqual(w7[17:19], (0xffff, 0), 'no tail')
        self.assertEqual(len(w7), g + 2 * w7[8])
        self.assertEqual(fa_encode.tail_of(struct.pack('>%dH' % len(w7), *w7)), (0, []))
        self.assertEqual(w8[17], 11 + w8[8])

    def test_level2_string_takes_the_ring_code(self):
        w7, _ = self.shape_record(QY7, level=2, rings=[True, False])
        w8, _ = self.shape_record(QY8, level=2, rings=[True, False])
        at = 22 + 2 * w7[22 + 2 * 6]
        self.assertEqual((w7[at + 3], w8[at + 3]), (0x7000, 0x7000))
        self.assertEqual(w7[at + 9], 0x201e)

    def test_names_item_area_codes(self):
        for level in (1, 2):
            _, items = self.shape_record(QY7, level=level, area=(6, 2, 4))
            self.assertEqual(items[0][3:], [6, 0x0bc0, 246, 6, 2, 4])
        _, items = self.shape_record(QY8)
        self.assertEqual(items[0][6:], [0xe, 8, 0xd])

    def test_road_label_flags_and_kept_names(self):
        old = fa_encode.FMT
        try:
            fa_encode.FMT = QY7
            place = struct.pack('>HH', 0xc068, 0x4800) + bytes(6) + struct.pack('>H', 6) + b'S\xc4YN\xc4\0'
            water = struct.pack('>HHHHH', 0xc188, 0x2800, 0, 0, 4) + b'JOKI'
            stale = struct.pack('>HHHHH', 0x00ff, 0x2800, 0, 0, 6) + b'1=VANH'
            kept = rd_build.other_labels(place + stale + water)
            self.assertEqual(kept, (place + water, 2))
            sec, offs = fa_encode.names_section(['1=YLIOPISTONKATU'], [], kept)
            self.assertEqual(struct.unpack_from('>HH', sec), (6, 3))
            at = 2 * offs['1=YLIOPISTONKATU']
            self.assertEqual(at, 24 + len(place + water))
            self.assertEqual(struct.unpack_from('>HH', sec, at), (0x00ff, 0x2800))
            fa_encode.FMT = QY8
            sec, offs = fa_encode.names_section(['1=A'], [])
            self.assertEqual(struct.unpack_from('>HH', sec, 24), (0x00ff, 0x2000))
        finally:
            fa_encode.FMT = old

    def test_names_section_without_a_sub_table(self):
        sec, offs = fa_encode.names_section(['2=9'], None)
        self.assertEqual(struct.unpack_from('>6H', sec), (6, 1, 0xffff, 0, 0xffff, 0))
        self.assertEqual(offs['2=9'], 12)
        self.assertEqual(len(sec), 24 + 10 + 4 + 2)

    def test_coarse_shape_follows_the_format(self):
        try:
            import lev_roads
        except ImportError:
            self.skipTest('lev_roads needs shapely')
        old = fa_encode.FMT
        try:
            fa_encode.FMT = QY7
            s3 = lev_roads.shape(3, 6, [[(1, 2), (3, 4)]])
            self.assertEqual(s3[1:4], [0x8002, 0x6000, 0])
            self.assertEqual(s3[-1] & 0xc000, 0)
            fa_encode.FMT = QY8
            s3 = lev_roads.shape(3, 6, [[(1, 2), (3, 4)]])
            self.assertEqual(s3[1:4], [0x0002, 0x6000, 0x3000])
            self.assertEqual(s3[-1] & 0xc000, 0x4000)
        finally:
            fa_encode.FMT = old

    def test_coarse_background_keeps_its_names_and_area(self):
        try:
            import lev_roads
        except ImportError:
            self.skipTest('lev_roads needs shapely')
        old = fa_encode.FMT
        try:
            fa_encode.FMT = QY7
            water = struct.pack('>HHHHH', 0x8088, 0x2800, 0, 0, 4) + b'JOKI'
            base = (water, 1)
            items = [[0x8000, 9, 0x8000, 6, 0x0bc0, 246, 6, 2, 4]] * 2 + [[0x8000, 9, 0x8000, 6, 0x0bc0, 233, 1, 1, 1]]
            sec, _ = fa_encode.names_section(['2=OLD'], items, base)
            plain = struct.pack('>22H', 1, 2, 0xfa, 0, 0, 0, 0, 0xffff, 0, 0xffff, 0, 11, len(sec) // 4,
                                0xffff, 0, 0xffff, 0, 0xffff, 0, 0, 246, 0) + sec
            self.assertEqual(lev_roads.kept_names(plain, 246), ((water, 1), (6, 2, 4)))
            self.assertEqual(lev_roads.kept_names(plain, 752), ((water, 1), (0, 0, 0)))
        finally:
            fa_encode.FMT = old

    def test_two_roads_between_one_pair_of_nodes_both_stay(self):
        old = (rd_build.ORIGIN, rd_build.FMT, fa_encode.FMT, rd_encode.FMT, rd_build.COUNTRY, rd_build.SPEED_UNIT)
        try:
            rd_build.use_profile(clarion_profile.load('finland'))
            a, b = (25.7400, 62.2400), (25.7420, 62.2400)
            ways = [dict(id=1, hw='residential', name='Suora', nodes=[a, b]),
                    dict(id=2, hw='residential', name='Mutka', nodes=[a, (25.7405, 62.2406), (25.7415, 62.2406), b]),
                    dict(id=3, hw='residential', name='Toinen', nodes=[a, b])]
            parcels = rd_build.build_graphs(ways, 'B58R050R', 1, True)
            links = [l for P in parcels.values() for l in P['links']]
            self.assertEqual(sorted(l[3] for l in links), [1, 2, 2], 'the crescent is cut in two, the copy is dropped')
            self.assertEqual(len({frozenset((l[0], l[1])) for l in links}), 3, 'no two links share both ends')
        finally:
            rd_build.ORIGIN, rd_build.FMT, fa_encode.FMT, rd_encode.FMT, rd_build.COUNTRY, rd_build.SPEED_UNIT = old

    def test_level_2_node_flag_counts_levels_on_qy8_only(self):
        import lev_graph
        self.assertEqual([lev_graph.l2_flag(QY8, in5) for in5 in (False, True)], [0x2000, 0x4000])
        self.assertEqual([lev_graph.l2_flag(QY7, in5) for in5 in (False, True)], [0x2000, 0x2000])

    def test_coarse_graph_directory_and_selector(self):
        import lev_graph
        old, old_origin = rd_build.FMT, rd_build.ORIGIN
        try:
            rec = {(3, 5): dict(a=b'AAAA', b=b'BB')}
            rd_build.ORIGIN = (32, 904)
            rd_build.FMT = QY7
            self.assertEqual(lev_graph.marker(4, 5, 1), 0x2100)   # (5 - 1 + 1) % 5 == 0
            self.assertEqual(lev_graph.marker(5, 2, 2), 0x4100)
            D = lev_graph.directory(4, rec, (32, 904), (120, 32, 65416, 65504), QY7)
            self.assertEqual((D['typ'], D['pairs'], D['cols']), (0x91, 88, 44))
            self.assertEqual(D['rows'][3][10:12], [dict(plain=b'AAAA'), dict(plain=b'BB')])
            rd_build.FMT = QY8
            rd_build.ORIGIN = (32, 896)
            self.assertEqual(lev_graph.marker(4, 5, 1), 0x2100 + 0x2000 * 4)
            self.assertEqual(lev_graph.marker(5, 2, 2), 0x2100)
            # stock 2017 grid: one step on from the same indices at the Iceland origin
            rd_build.ORIGIN = (32, 904)
            self.assertEqual(lev_graph.marker(4, 5, 1), 0x2100)
            self.assertEqual(lev_graph.marker(5, 2, 2), 0x4100)
            self.assertEqual(lev_graph.marker(4, 29, 20), 0x2100)   # stock 2017 L4 parcel (29, 20)
            D = lev_graph.directory(4, rec, (32, 904), (120, 32, 904, 992), QY8)
            self.assertEqual((D['typ'], D['pairs']), (0x81, 44))
            self.assertEqual(D['rows'][3][5], dict(raw=(b'AAAA', b'BB')))
        finally:
            rd_build.FMT, rd_build.ORIGIN = old, old_origin
        self.assertTrue(lev_graph.two_records(QY7))
        self.assertFalse(lev_graph.two_records(QY8))

    def test_area_of_takes_the_nearest_parcel(self):
        old = rd_build.AREA_BASE
        try:
            rd_build.AREA_BASE = {(1, 93, 949, 11, 23): (6, 2, 4), (1, 93, 949, 11, 30): (6, 2, 9)}
            rd_build.STATE.area_grid = None
            self.assertEqual(rd_build.area_of(1, (93, 949, 11, 23)), (6, 2, 4))
            self.assertEqual(rd_build.area_of(1, (93, 949, 12, 25)), (6, 2, 4))
            self.assertEqual(rd_build.area_of(1, (93, 949, 11, 28)), (6, 2, 9))
            self.assertEqual(rd_build.area_of(1, (94, 950, 0, 31)), (0, 0, 0))
        finally:
            rd_build.AREA_BASE = old
            rd_build.STATE.area_grid = None

    def test_latin1_labels(self):
        self.assertEqual(QY7.text('JYVÄSKYLÄ'), b'JYV\xc4SKYL\xc4')
        self.assertEqual(QY7.text('ČEŠ'), b'CES')
        self.assertEqual(QY8.text('Ä'), 'Ä'.encode('utf-8'))

    def test_link_end_classes(self):
        # one node of class 8 with ends on a class-8 and a class-9 link
        q8 = rd_encode.unit_head([8], [2])
        q7 = rd_encode.unit_head([8], [2], [[8, 9]])
        s8, s9 = rd_encode.pair_slot(8), rd_encode.pair_slot(9)
        self.assertEqual(q8[4 + 2 * s8:6 + 2 * s8], [1, 2])
        self.assertEqual(q7[4 + 2 * s8:6 + 2 * s8], [1, 1])
        self.assertEqual(q7[5 + 2 * s9], 1)

    def test_level2_parts_are_separate_records(self):
        a, b = b'A' * 60, b'B' * 30
        d = rd_encode.make_dir(2, 0x68, 952, {3: {5: (a, b)}}, QY7)
        s = d['slots'][3]
        self.assertEqual([r['k'] for r in s['recs']], [10, 11])
        self.assertEqual([QY7.inflate(r['raw']) for r in s['recs']], [a, b])
        self.assertEqual(struct.unpack_from('>II', s['body'], 8 * 11)[1], len(b) // 2)

    def test_replace_names_keeps_other_sections(self):
        w = [1, 2, 0xfa, 0x347a, 0x2aef, 0, 0] + [0xffff, 0] * 6 + [0, 0, 0]
        w[9], w[10] = 11, 2
        w[11], w[12] = 13, 1
        w[15], w[16] = 14, 1
        w[19], w[20], w[21] = 0, 0xf6, 0
        rec = struct.pack('>22H', *w) + b'G' * 8 + b'N' * 4 + b'P' * 4
        out = rd_build.replace_names(rec, b'M' * 8)
        v = struct.unpack_from('>22H', out)
        self.assertEqual((v[9], v[10], v[11], v[12], v[15], v[16]), (11, 2, 13, 2, 15, 1))
        self.assertEqual(out[44:], b'G' * 8 + b'M' * 8 + b'P' * 4)

    def test_replace_names_keeps_country_list(self):
        w = [1, 2, 0xfa, 0xffff, 0xffff, 0, 0] + [0xffff, 0] * 6 + [0, 0, 0]
        w[9], w[10] = 12, 2
        w[11], w[12] = 14, 1
        w[20], w[21] = 246, 578
        countries = struct.pack('>2H', 752, 0)
        rec = struct.pack('>22H', *w) + countries + b'G' * 8 + b'N' * 4
        self.assertEqual(rd_build.sections_start(rec), 12)
        self.assertTrue(rd_build.sections_back_to_back(rec))
        out = rd_build.replace_names(rec, b'M' * 8)
        v = struct.unpack_from('>22H', out)
        self.assertEqual((v[9], v[10], v[11], v[12], v[20], v[21]), (12, 2, 14, 2, 246, 578))
        self.assertEqual(out[44:], countries + b'G' * 8 + b'M' * 8)

    def test_unknown_leading_block_is_not_a_country_list(self):
        w = [1, 2, 0xfa, 0xffff, 0xffff, 0, 0] + [0xffff, 0] * 6 + [0, 0, 0]
        w[9], w[10] = 12, 2
        w[20], w[21] = 246, 578
        rec = struct.pack('>22H', *w) + struct.pack('>2H', 0x1234, 7) + b'G' * 8
        self.assertIsNone(rd_build.sections_start(rec))
        self.assertFalse(rd_build.sections_back_to_back(rec))


@unittest.skipUnless(os.environ.get('OSM2CLARION_QY7_TILE'), 'set OSM2CLARION_QY7_TILE to a factory QY7 tile')
class TestFactoryQY7(unittest.TestCase):

    def test_recode_is_byte_identical(self):
        src = os.environ['OSM2CLARION_QY7_TILE']
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, 'out.DAT')
            fmt, _, _, differ = tile_recode.recode(src, out)
            self.assertIs(fmt, QY7)
            self.assertEqual(differ, [])
            self.assertEqual(tile_recode.sha(out), tile_recode.sha(src))


if __name__ == '__main__':
    unittest.main()
