# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for pure-Python QY8 (X08-03) Europe POIs, point_resolve, and ZCODE postcode support."""
import importlib.util
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import unittest.mock
import contextlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tools' / 'addr'))

import addre_io  # noqa: E402
import build  # noqa: E402
import build_zcode  # noqa: E402
import card_pack  # noqa: E402
import clarion_format  # noqa: E402
import clarion_profile  # noqa: E402
import frames  # noqa: E402
import point_io  # noqa: E402
import zcode_io  # noqa: E402

HAS_NUMPY = importlib.util.find_spec('numpy') is not None


def _zcode_prefix(frame_off=0x1000, area=26, cr=12, kw=1):
    """Minimal synthetic ZCODE prefix with an optional empty leading frame (X08-02 style)."""
    trie_off = frame_off + 0x100
    p = bytearray(trie_off)
    struct.pack_into('>I', p, frame_off + 2, addre_io.addr(trie_off))
    p[frame_off + 0x32] = cr // 2
    p[frame_off + 0x33] = kw
    struct.pack_into('>H', p, frame_off + 0x42, area)
    if frame_off == 0x1000:
        struct.pack_into('>H', p, frame_off + 0x1a, zcode_io.ZREC_W)
    return bytes(p)


def _synth_point_v8(inline=False, kw=2, cr=14, area=26, nlevel=3, tels=(), adm_names=None,
                    extra_cat=True, extra_sub=True):
    """Build a minimal valid X08-03 POINT file (European non-inline or NA inline)."""
    prefix = bytearray(frames.point_prefix((4800, 1280, -1680, 3600), '17/09/01/01'))
    if inline:
        struct.pack_into('>H', prefix, 0x1010, point_io.INLINE)
        struct.pack_into('>H', prefix, 0x1042, 25)
    lay = point_io.Layout.of(prefix)
    la, lo, y, x = addre_io.parcel_point(38.7223, -9.1393)
    lv = (area, 1, 2)[:nlevel]
    names = [
        point_io.name_record('LISBOA', lv, nlevel, point_io.SETTLEMENT, lat=la, lon=lo, x=x, y=y,
                             refs=((2, 0x40, 0), (3, 0x40, 2))),
        point_io.name_record('CAFE CENTRAL', lv, nlevel, 6, 924, lat=la, lon=lo, x=x, y=y,
                             refs=((2, 0x40, 0), (3, 0x40, 2)),
                             tel_idx=0 if tels else None),
    ]

    def enc(s):
        if kw == 1:
            return s.encode('ascii')
        return b''.join(c.encode('utf-8') + b'\0' * (kw - 1) for c in s)

    hits = {}
    for idx, (word_list, cat, sub) in enumerate([
        ([('LISBOA', False)], point_io.SETTLEMENT, 0xffff),
        ([('CAFE CENTRAL', False), ('CENTRAL', True)], 6, 924),
    ]):
        for w, later in word_list:
            fl = point_io.word_flags(len(word_list), later) if inline else (0x4000 if later else 0)
            uk = enc(w)
            hits.setdefault(uk, []).append((fl, idx, point_io.data_record(
                lv, nlevel, idx, cat, sub, lat=la, lon=lo, x=x, y=y, flags=fl, data_id=idx + 1,
                text=enc(word_list[0][0]) if inline else None)))

    keys, recs = [], []
    for u in sorted(hits):
        hs = sorted(hits[u], key=lambda h: h[:2])
        keys.append((u, len(recs), len(hs)))
        recs += [h[2] for h in hs]
    tel_recs = [point_io.tel_record(t) for t in tels]
    out, _, _ = point_io.assemble(bytes(prefix), bytes(frames.POINT_DF), keys, recs, names, tel_recs,
                                  cr, kw, area, nlevel, maxkey_hint=frames.point_d(names))
    out = bytearray(out)
    cs_of = {i: (f['category'], f['subcategory'])
             for i, f in ((i, point_io.parse_name_record(nr)) for i, nr in enumerate(names))}

    def by(pred):
        return point_io.select_records(keys, recs, names, lambda r: pred(cs_of[struct.unpack_from('>I', r, 28)[0]]))

    listed = {c for c, _s in cs_of.values()}
    cats = [(code,) + by(lambda cs, code=code: cs[0] == code) for code in sorted(listed)]
    subs = [pair + by(lambda cs, pair=pair: cs == pair)
            for pair in sorted({cs for cs in cs_of.values() if cs[0] != point_io.SETTLEMENT and cs[1] != 0xffff})]
    if extra_cat and cats:
        at = frames.up(len(out))
        blob, s15, s278 = point_io.category_frames(at, area, cats, names, lay=lay,
                                                   crkw=(cr, kw) if inline else None)
        out += b'\0' * (at - len(out)) + blob
        struct.pack_into('>IH', out, 0x800 + 6 * 15, *s15)
        struct.pack_into('>IH', out, 0x800 + 6 * 278, *s278)
    if extra_sub and subs:
        at = frames.up(len(out))
        blob, s279 = point_io.subcategory_frames(at, area, subs, kw, lay=lay)
        out += b'\0' * (at - len(out)) + blob
        struct.pack_into('>IH', out, 0x800 + 6 * 279, *s279)
    if adm_names:
        adm_keys = {}
        for i, (nm, _lv, _lg) in enumerate(adm_names):
            adm_keys.setdefault(enc(nm), []).append((i, False))
        at = frames.up(len(out))
        frame, h, dfo = frames.adm(at, area, nlevel, adm_names, adm_keys, (cr, kw),
                                   lay.region if lay.region != 0xffff else None, ordered=True)
        out += b'\0' * (at - len(out)) + frame
        struct.pack_into('>IH', out, 0x800 + 6 * 280, addre_io.addr(h), 1)
        struct.pack_into('>IH', out, 0x800 + 6 * 287, addre_io.addr(dfo), 1)
    return bytes(out)


class TestZcodeIo(unittest.TestCase):
    def test_single_and_multi_record_round_trip(self):
        prefix = _zcode_prefix(frame_off=0x1000, area=26, cr=12, kw=1)
        entries = {
            '1000': [(26, 1, 2), (26, 1, 3), (26, 2, 0)],
            '1000-001': [(26, 1, 2)],
            '2000-100': [(26, 4, 5, 6), (26, 4, 5, 7)],
        }
        out = zcode_io.assemble(prefix, sorted(entries), entries, cr=12, kw=1, frame_off=0x1000)
        self.assertEqual(len(out) % addre_io.ALIGN, 0)
        nodew = struct.unpack_from('>I', out, 0x1006)[0]
        rec_block = (0x1100 + nodew * 2 + 0xff) // 0x100 * 0x100
        self.assertEqual(struct.unpack_from('>I', out, 0x1012)[0], addre_io.addr(rec_block))
        z = zcode_io.Zcode(out)
        self.assertEqual((z.frame_off, z.trie_off, z.area, z.nrec), (0x1000, 0x1100, 26, 6))
        self.assertEqual(z.entries, entries)

    def test_qy7_frame_at_0x1100_round_trip(self):
        prefix = _zcode_prefix(frame_off=0x1100, area=20, cr=12, kw=1)
        entries = {
            '00100': [(20, 0, 1, 2), (20, 0, 1, 3)],
            '00200': [(20, 0, 4)],
        }
        out = zcode_io.assemble(prefix, sorted(entries), entries, cr=12, kw=1, frame_off=0x1100)
        z = zcode_io.Zcode(out)
        self.assertEqual((z.frame_off, z.trie_off, z.area, z.nrec), (0x1100, 0x1200, 20, 3))
        self.assertEqual(zcode_io.records_at(out), (z.rec_off, 3))
        self.assertEqual(z.entries, entries)

    def test_remap_preserves_multi_record_keys(self):
        prefix = _zcode_prefix(frame_off=0x1000, area=26, cr=12, kw=1)
        entries = {
            '1000': [(26, 1, 2), (26, 1, 5)],
            '2000': [(26, 3, 4)],
        }
        old = zcode_io.assemble(prefix, sorted(entries), entries)
        new = zcode_io.remap(old, lambda lv: (lv[0], lv[1] + 10) + lv[2:])
        self.assertEqual(zcode_io.Zcode(new).entries, {
            '1000': [(26, 11, 2), (26, 11, 5)],
            '2000': [(26, 13, 4)],
        })

    def test_card_pack_round_trip_preserves_plain_size(self):
        prefix = _zcode_prefix(frame_off=0x1000, area=26, cr=12, kw=1)
        entries = {'1000-001': [(26, 1, 2), (26, 1, 3)], '1100-002': [(26, 2, 0)]}
        plain = zcode_io.assemble(prefix, sorted(entries), entries)
        c, ind = card_pack.wrap(plain)
        unpacked = card_pack.unwrap(c, ind)
        self.assertEqual(len(unpacked), len(plain))
        self.assertEqual(zcode_io.Zcode(unpacked).entries, entries)


class TestBuildZcode(unittest.TestCase):
    def test_normalize_portuguese_7digit_hyphenated(self):
        fmt = build_zcode.PostcodeFormat.from_codes(['1000-001', '4000-123', '9000-010'])
        self.assertEqual(fmt.hyphen_pos, 4)
        self.assertEqual(fmt.normalize('1000-001'), ['1000-001'])
        self.assertEqual(fmt.normalize('1000001'), ['1000-001'])
        self.assertEqual(fmt.normalize('PT-1000-001'), ['1000-001'])
        self.assertEqual(fmt.normalize('pt 1000-001'), ['1000-001'])
        self.assertEqual(fmt.normalize('1000'), [])
        self.assertEqual(fmt.normalize('1000-001;1000-002'), [])
        self.assertEqual(fmt.normalize(''), [])

    def test_normalize_portuguese_4digit_prefix(self):
        fmt = build_zcode.PostcodeFormat.from_codes(['1000', '4000', '9000'])
        self.assertEqual(fmt.normalize('1000'), ['1000'])
        self.assertEqual(fmt.normalize('1000-001'), ['1000'])
        self.assertEqual(fmt.normalize('PT-4000-123'), ['4000'])
        self.assertEqual(fmt.normalize('99999999'), [])

    def test_normalize_5digit_and_alphanumeric(self):
        de = build_zcode.PostcodeFormat.from_codes(['00100', '10115'])
        self.assertEqual(de.normalize('00100'), ['00100'])
        self.assertEqual(de.normalize('DE-10115'), ['10115'])
        self.assertEqual(de.normalize('FI 00100'), ['00100'])
        self.assertEqual(de.normalize('10115-001'), ['10115'])

        uk = build_zcode.PostcodeFormat.from_codes(['SW1A 1AA', 'EC1A 1BB'])
        self.assertEqual(uk.normalize('SW1A 1AA'), ['SW1A 1AA'])
        self.assertEqual(uk.normalize('GB-SW1A 1AA'), ['SW1A 1AA'])
        self.assertEqual(uk.normalize('INVALID!'), [])

        nl = build_zcode.PostcodeFormat.from_codes(['1012 AB', '2511 CV'])
        self.assertEqual(nl.normalize('1012 AB'), ['1012 AB'])
        self.assertEqual(nl.normalize('NL-1012 AB'), ['1012 AB'])

    def test_merge_preserves_stock_and_adds_top_valid_ladders(self):
        stock = {
            '1000-001': [(26, 1, 1), (26, 1, 2)],
        }
        fmt = build_zcode.PostcodeFormat.from_codes(['1000-001', '2000-001'])

        def ladder(lat, lon):
            if lat < 38.0:
                return (99, 0, 0)       # wrong country ordinal: ignored
            if lon < -9.0:
                return (26, 2, 1)
            if lon < -8.0:
                return (26, 2, 2)
            return (26, 2, int(lon))

        osm = [
            ('1000-001', 38.5, -9.1),   # already in stock -> untouched
            ('3000-001', 38.5, -9.1),   # (26, 2, 1) x3
            ('3000-001', 38.5, -9.2),
            ('3000-001', 38.5, -9.3),
            ('3000-001', 38.5, -8.5),   # (26, 2, 2) x2
            ('3000-001', 38.5, -8.4),
            ('3000-001', 38.5, -5.0),   # (26, 2, -5) -> skip? no, use positive
            ('3000-001', 38.5, 1.0),    # (26, 2, 1) again
            ('3000-001', 38.5, 3.0),    # (26, 2, 3)
            ('3000-001', 38.5, 4.0),    # (26, 2, 4)
            ('3000-001', 38.5, 5.0),    # (26, 2, 5)
            ('3000-001', 38.5, 6.0),    # (26, 2, 6)
            ('4000-001', 37.0, -9.1),   # wrong country -> skipped
            ('BAD', 38.5, -9.1),        # format mismatch -> skipped
        ]
        # replace negative lon case with positive so all values are valid u16
        osm = [(pc, la, 7.0 if lo == -5.0 else lo) for pc, la, lo in osm]
        merged, st = build_zcode.merge_postcodes(stock, osm, fmt, ladder, ordinal=26, max_ladders=4)
        self.assertEqual(merged['1000-001'], [(26, 1, 1), (26, 1, 2)])
        self.assertNotIn('4000-001', merged)
        self.assertEqual(len(merged['3000-001']), 4)
        self.assertEqual(merged['3000-001'][0], (26, 2, 1))
        self.assertEqual(merged['3000-001'][1], (26, 2, 2))
        self.assertEqual(st['new postcodes added'], 1)
        self.assertEqual(st['new postcodes skipped: no valid ladder'], 1)
        self.assertEqual(st['osm tags skipped: format mismatch'], 1)

        out = zcode_io.assemble(_zcode_prefix(area=26), sorted(merged), merged)
        self.assertEqual(zcode_io.Zcode(out).entries, merged)


@unittest.skipUnless(HAS_NUMPY, 'requires numpy')
class TestPointResolveV8(unittest.TestCase):
    def test_european_non_inline_passes_and_catches_errors(self):
        import point_resolve
        d = _synth_point_v8(inline=False, kw=2, cr=14, tels=['+351210000000'])
        P = point_io.Point(d)
        fields = [point_io.parse_name_record(r) for r in P.names]
        self.assertEqual(point_resolve.search_problems_v8(P, fields), [])

        bad_fields = [dict(f) for f in fields]
        bad_fields[1]['tel_idx'] = 99
        probs = point_resolve.search_problems_v8(P, bad_fields)
        self.assertTrue(any('telephone' in msg for msg in probs), probs)

    def test_north_american_inline_passes(self):
        import point_resolve
        d = _synth_point_v8(inline=True, kw=1, cr=12, tels=['+(1)-(808)-5551234'])
        P = point_io.Point(d)
        fields = [point_io.parse_name_record(r) for r in P.names]
        self.assertEqual(point_resolve.search_problems_v8(P, fields), [])

    def test_nearby_allows_duplicate_name_and_position_across_records(self):
        import poi_point
        import point_resolve
        d = _synth_point_v8(inline=False, kw=2, cr=14, area=26, nlevel=3)
        pois = [
            dict(name='ESTADIO DA LUZ', cat=10, sub=0xffff, lat=38.7223, lon=-9.1393, phone='+351210000001'),
            dict(name='ESTADIO DA LUZ', cat=10, sub=0xffff, lat=38.7223, lon=-9.1393, phone='+351210000002'),
        ]
        la, lo, y, x = addre_io.parcel_point(38.7223, -9.1393)
        fake_tile = {(la, lo): (b'', b'')}
        fake_refs = (((2, 0x40, 0), (3, 0x40, 2)), (float(x), float(y)))
        with unittest.mock.patch.object(poi_point, 'road_tile_records', return_value=fake_tile), \
             unittest.mock.patch.object(poi_point, 'nearest_link_refs', return_value=fake_refs):
            out = poi_point.rebuild(d, pois, [], genres={10: {}})
        P = point_io.Point(out)
        fields = [point_io.parse_name_record(r) for r in P.names]
        self.assertEqual(point_resolve.search_problems_v8(P, fields), [])


class TestBuildStepsQy8(unittest.TestCase):
    def test_area_steps_order_and_unread_settings(self):
        self.assertIn('zcode', build.AREA_STEPS)
        self.assertEqual(build.AREA_STEPS.index('zcode'), build.AREA_STEPS.index('frway') + 1)
        self.assertEqual(build.AREA_STEPS[-5:], ['card', 'neighbours', 'font', 'cws', 'check'])
        self.assertEqual(build.unread_settings('area', {'build': {'zcode': True}}, {}), [])
        notes = build.unread_settings('generate', {'build': {'zcode': True}}, {})
        self.assertTrue(any('zcode' in n for n in notes), notes)

    def test_zcode_step_skips_when_off_and_runs_when_on(self):
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, 'b.img')
            osm = os.path.join(d, 'x.osm.pbf')
            Path(base).write_bytes(b'x')
            Path(osm).write_bytes(b'x')
            st = os.stat(base)
            os.makedirs(os.path.join(d, 'factory'))
            Path(d, 'factory', '.base').write_text('%s %d %d' % (base, st.st_size, st.st_mtime_ns))

            P = clarion_profile.load('finland')
            P.fmt = clarion_format.get('x08-03')
            plan = dict(build.area_steps(P, P.path, base, os.path.join(d, 'o.img'), d, 'finland', osm))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                plan['zcode']()
            self.assertIn('keeps its postcode files', buf.getvalue())

            P.build['zcode'] = True
            plan = dict(build.area_steps(P, P.path, base, os.path.join(d, 'o.img'), d, 'finland', osm))
            seen = []
            with unittest.mock.patch.object(build, 'run', lambda *a, **kw: seen.append([str(x) for x in a])):
                plan['zcode']()
            self.assertEqual(len(seen), 1)
            self.assertTrue(seen[0][0].endswith('build_zcode.py'))
            self.assertIn('--card', seen[0])
            self.assertIn('--pbf', seen[0])


@unittest.skipUnless(HAS_NUMPY, 'requires numpy')
class TestPoiPointRebuild(unittest.TestCase):
    def test_word_keys_empty_and_kw_width(self):
        import poi_point
        self.assertEqual(poi_point.word_keys('...', 1), [])
        self.assertEqual(poi_point.word_keys('...', 2), [])
        self.assertEqual(poi_point.word_keys('ΑΘΗΝΑ', 1), [])
        self.assertEqual(poi_point.word_keys('ΑΘΗΝΑ', 2, allow_non_ascii=False), [])
        self.assertTrue(poi_point.word_keys('ΑΘΗΝΑ', 2, allow_non_ascii=True))

    def test_rebuild_europe_preserves_adm_and_snaps_pois(self):
        import poi_point
        import point_resolve
        d = _synth_point_v8(inline=False, kw=2, cr=14, area=26, nlevel=3,
                            adm_names=[('LISBOA', (26, 1, 2), 20)])
        pois = [
            dict(name='RESTAURANTE SOL', cat=6, sub=924, lat=38.7223, lon=-9.1393, phone='+351210000001'),
            dict(name='ΑΘΗΝΑ BISTRO', cat=6, sub=909, lat=38.7223, lon=-9.1393),
            dict(name='Индийский', cat=6, sub=924, lat=38.7223, lon=-9.1393),
            dict(name='...', cat=6, sub=924, lat=38.7223, lon=-9.1393),
        ]
        la, lo, y, x = addre_io.parcel_point(38.7223, -9.1393)
        fake_tile = {(la, lo): (b'', b'')}
        fake_refs = (((2, 0x40, 0), (3, 0x40, 2)), (float(x), float(y)))
        with unittest.mock.patch.object(poi_point, 'road_tile_records', return_value=fake_tile), \
             unittest.mock.patch.object(poi_point, 'nearest_link_refs', return_value=fake_refs):
            out = poi_point.rebuild(d, pois, [], genres={6: {909: 'GREEK', 924: 'OTHER'}})
        P = point_io.Point(out)
        fields = [point_io.parse_name_record(r) for r in P.names]
        self.assertEqual(point_resolve.search_problems_v8(P, fields), [])
        self.assertEqual(point_io.read_adm(out)[0], [('LISBOA', (26, 1, 2), 20)])
        self.assertEqual(sorted(f['name'] for f in fields), ['LISBOA', 'RESTAURANTE SOL', 'ΑΘΗΝΑ BISTRO'])
        self.assertTrue(all((e['cr'], e['kw']) == (12, 1) for e in point_io.category_table(out, 279)))

    def test_rebuild_keeps_non_ascii_subcategory_pois_by_stock_slot279_widths(self):
        import poi_point
        import point_resolve
        d = _synth_point_v8(inline=False, kw=2, cr=14, area=4, nlevel=3,
                            adm_names=[('СОФИЯ', (4, 1, 2), 20)])
        p0 = point_io.Point(d)
        non_ascii_key = poi_point.keyunits('СОФИЯ', 2)
        non_ascii_rec = point_io.data_record((4, 1, 2), 3, 0, point_io.SETTLEMENT, lat=0, lon=0, x=0, y=0, data_id=99)
        keys = sorted([(u, i, c) for u, i, c in p0.keys] + [(non_ascii_key, len(p0.recs), 1)])
        recs = list(p0.recs) + [non_ascii_rec]
        d_na, _, _ = point_io.assemble(p0.prefix, p0.df, keys, recs, p0.names, p0.tels, 14, 2, 4, 3,
                                       maxkey_hint=frames.point_d(p0.names))
        # Append a stock slot-279 table with either (12, 1) (34 countries incl. PT) or (14, 2) (7 incl. BG/GR)
        cs_of = {i: (f['category'], f['subcategory'])
                 for i, f in ((i, point_io.parse_name_record(nr)) for i, nr in enumerate(p0.names))}
        pois = [
            dict(name='ΑΘΗΝΑ BISTRO', cat=6, sub=909, lat=38.7223, lon=-9.1393),
            dict(name='Индийский', cat=6, sub=924, lat=38.7223, lon=-9.1393),
            dict(name='RESTAURANTE SOL', cat=6, sub=924, lat=38.7223, lon=-9.1393),
        ]
        la, lo, y, x = addre_io.parcel_point(38.7223, -9.1393)
        fake_tile = {(la, lo): (b'', b'')}
        fake_refs = (((2, 0x40, 0), (3, 0x40, 2)), (float(x), float(y)))
        for stock_crkw, want_in_279 in (((12, 1), False), ((14, 2), True)):
            base = bytearray(d_na)
            at = frames.up(len(base))
            sk, sr = point_io.select_records(keys, recs, p0.names, lambda r: cs_of[struct.unpack_from('>I', r, 28)[0]] == (6, 924))
            blob, s279 = point_io.subcategory_frames(at, 4, [(6, 924, sk, sr)], 2, crkw=stock_crkw)
            base += b'\0' * (at - len(base)) + blob
            struct.pack_into('>IH', base, 0x800 + 6 * 279, *s279)
            with unittest.mock.patch.object(poi_point, 'road_tile_records', return_value=fake_tile), \
                 unittest.mock.patch.object(poi_point, 'nearest_link_refs', return_value=fake_refs):
                out = poi_point.rebuild(bytes(base), pois, [], genres={6: {909: 'GREEK', 924: 'OTHER'}})
            P = point_io.Point(out)
            fields = [point_io.parse_name_record(r) for r in P.names]
            self.assertEqual(point_resolve.search_problems_v8(P, fields), [])
            # Always kept in main search, CATEGORY (278), and NEARBY (15)
            self.assertEqual(sorted(f['name'] for f in fields), ['LISBOA', 'RESTAURANTE SOL', 'ΑΘΗΝΑ BISTRO', 'Индийский'])
            t279 = point_io.category_table(out, 279)
            self.assertTrue(t279)
            self.assertTrue(all((e['cr'], e['kw']) == stock_crkw for e in t279))
            slot279_names = {fields[struct.unpack_from('>I', P.d, e['rec_at'] + point_io.REC * j + 28)[0]]['name']
                             for e in t279 for j in range(e['nrec'])}
            self.assertEqual('Индийский' in slot279_names, want_in_279)

    def test_zcode_rejects_8byte_uk_nl_records(self):
        import zcode_io
        prefix = bytearray(0x1100)
        prefix[0x1032], prefix[0x1033] = 6, 1
        # Case 1: QY8 sets +0x1a = 4
        d_qy8 = bytearray(zcode_io.assemble(bytes(prefix), ['1000'], {'1000': (22, 1)}))
        struct.pack_into('>H', d_qy8, 0x101a, 4)
        with self.assertRaises(ValueError) as ctx:
            zcode_io.Zcode(bytes(d_qy8))
        self.assertIn('8-byte', str(ctx.exception))
        # Case 2: QY7 16-17 leaves +0x1a = 0, caught by trie record count != 16-byte block count
        d_qy7 = bytearray(zcode_io.assemble(bytes(prefix), ['1000', '1001'], {'1000': (22, 1), '1001': (22, 2)}))
        struct.pack_into('>H', d_qy7, 0x101a, 0)
        # Shrink block count from 2 x 16B (16 halfwords) to 1 x 16B (8 halfwords), simulating 2 x 8B records
        struct.pack_into('>I', d_qy7, 0x1016, zcode_io.ZREC_W)
        with self.assertRaises(ValueError) as ctx2:
            zcode_io.Zcode(bytes(d_qy7))
        self.assertIn('trie references 2 records', str(ctx2.exception))
        with self.assertRaises(ValueError):
            zcode_io.records_at(bytes(d_qy7))

    def test_own_card_prefers_zcode_over_icode_copy(self):
        import build
        import clarion_profile
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for sub in ('icode', 'addr', 'inter', 'point', 'ev', 'frway', 'zcode'):
                os.makedirs(os.path.join(d, sub))
                Path(d, sub, 'card.json').write_text(json.dumps({'files': {}, 'index': {}}))
            icode_dir = os.path.join(d, 'icode')
            zcode_dir = os.path.join(d, 'zcode')
            Path(icode_dir, 'card.json').write_text(json.dumps({
                'files': {'REFER001/ICODE001.DAT': 'ICODE001.DAT', 'REFER001/ZCODE027.DAT.cmp': 'ZCODE027.DAT.cmp'},
                'index': {'REFER001:ICODE001.DAT': 10, 'REFER001:ZCODE027.DAT': 100},
            }))
            Path(zcode_dir, 'card.json').write_text(json.dumps({
                'files': {'REFER001/ZCODE027.DAT.cmp': 'ZCODE027.DAT.cmp'},
                'index': {'REFER001:ZCODE027.DAT': 200},
            }))
            P = clarion_profile.Profile({
                'name': 'demo',
                'country': 620,
                'format': 'x08-03',
                'build': {'mode': 'area', 'inter': True, 'point': True, 'ev': True, 'frway': True, 'zcode': True},
                'areas': {'demo': {'relations': [1], 'cells': ['B58R050R']}},
                'grid': {'cells': ['B58R050R']},
                'addr': {'source': 'osm', 'tree': {'admin_level': 6}},
            })
            import clarion_format
            P.fmt = clarion_format.get('x08-03')
            P.path = os.path.join(d, 'demo.toml')
            plan = dict(build.area_steps(P, P.path, '/b.img', os.path.join(d, 'o.img'), d, 'demo', None, host=d))
            files, index = plan['files']()
            self.assertEqual(files['REFER001/ICODE001.DAT'], os.path.join(icode_dir, 'ICODE001.DAT'))
            self.assertEqual(files['REFER001/ZCODE027.DAT.cmp'], os.path.join(zcode_dir, 'ZCODE027.DAT.cmp'))
            self.assertEqual(index['REFER001:ZCODE027.DAT'], 200)

    def test_card_genres_prefers_english_frame_over_non_english_first(self):
        import icode_io
        import poi_point

        class _Row:
            def __init__(self, idx, name, roff=0xffffffff, cnt=0, nosub=False, rlen=1):
                self.idx = idx
                self.name = name
                self.nlen = len(name)
                self.roff = roff
                self.cnt = cnt
                self.nosub = nosub
                self.rlen = rlen

        table = {
            0: _Row(2, b'TANKSTELLE', roff=2, cnt=1),
            1: _Row(0, b''),
            2: _Row(400, b'ANDERE', nosub=True),
            3: _Row(0, b''),
            100: _Row(2, b'PETROL STATION', roff=2, cnt=1),
            101: _Row(0, b''),
            102: _Row(400, b'OTHERS', nosub=True),
            103: _Row(0, b''),
        }
        with unittest.mock.patch.object(icode_io, 'genre_frames', return_value=[(0, 0), (1, 200)]), \
             unittest.mock.patch.object(icode_io, 'read_row', side_effect=lambda _d, at: table[at // 2]):
            genres = poi_point.card_genres(b'')
        self.assertEqual(genres, {2: {400: 'OTHERS'}})


if __name__ == '__main__':
    unittest.main()
