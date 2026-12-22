#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One country's POI search (POINT<nnn>.DAT, X08-02) from OSM, on the roads of our tiles.

The card's settlements (category 31) stay, since the area tree and the ADM frame are
built on them, but each gets new references: the nearest link in its own level-1 parcel,
or in one of the eight around it when its own has no road. Every factory facility goes.
The facilities are extract_pois.py's (restaurants, hotels, hospitals and rest areas, with
the codes the Iceland cards use), each referenced to the nearest link in its own parcel
and moved onto that link, as poi_point.py does; one in a parcel with no road is left out.

The card keeps its ICODE area tree. A facility's ladder is the ladder of the nearest
record in the card's own POINT file: the tree has no geometry of its own.

    build_point.py OUTDIR --profile NAME --card CARD.img --pois POIS.json --tiles TILE.DAT ...

Writes POINT<ordinal + 1>.DAT, as a .cmp/.ind pair when the card stores it packed, and
card.json naming what goes on the card.
"""
import argparse
import collections
import json
import math
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'addr'))
import addr_links  # noqa: E402
import addre_io  # noqa: E402
import clarion_bg  # noqa: E402
import clarion_profile  # noqa: E402
import fatread  # noqa: E402
import icode_io  # noqa: E402
import clarion_format  # noqa: E402
import icode_remap  # noqa: E402
import inter_io  # noqa: E402
import point_v5  # noqa: E402
import poi_point  # noqa: E402
from addr_resolve import code_rc  # noqa: E402
from build_inter import card_file  # noqa: E402




@dataclass
class PointContent:
    """What point_v5.assemble reads: a point_v5.Point's content fields."""
    prefix: bytes
    df: bytes
    keys: list[tuple[bytes, int, int]]
    rows: list[bytes]
    names: list[bytes]
    infos: list[bytes]
    cats: list[tuple[tuple[int, ...], list[tuple[bytes, int, int]], list[bytes]]]
    subs: list[tuple[tuple[int, ...], list[tuple[bytes, int, int]], list[bytes]]]
    near: list[tuple[tuple[int, ...], list[tuple[int, int, int, int, int, int, int, int, bytes]], bool]]
    adm_head: bytes
    adm_df: bytes
    adm_keys: list[tuple[bytes, int, int]]
    adm_rows: list[bytes]
    adm_names: list[bytes]


def point_ll(la, lo, x, y):
    rc = code_rc(la, lo)
    assert rc is not None, (la, lo)
    row, col = rc
    return (row + y / 2048) / 48, (col + x / 2048) / 32 - 924


class Ladders:
    """The ladder at a point: that of the nearest record in the card's own POINT file."""

    def __init__(self, fields):
        from shapely import STRtree, points
        fields = [f for f in fields if code_rc(f['lat'], f['lon']) is not None]    # sub-parcel records have no row and column
        self.lvs = [f['levels'] for f in fields]
        at = [point_ll(f['lat'], f['lon'], f['xw'] & 0x7ff, f['y']) for f in fields]
        self.plane = addr_links.Plane([lon for _, lon in at], [lat for lat, _ in at])
        self.tree = STRtree(self.plane.points([lon for _, lon in at], [lat for lat, _ in at]))

    def __call__(self, lat, lon):
        return self.lvs[int(self.tree.nearest(self.plane.points(lon, lat)[0]))]


class StreetLadders:
    """The ladder at a point from the addr step's street_ladders.json (a tree written anew):
    that of the nearest addresses, or of the nearest addresses on a street of a given name."""

    def __init__(self, path):
        import numpy as np
        from shapely import STRtree
        rows = json.load(open(path))
        self.np = np
        self.lvs = [tuple(r[1]) for r in rows]
        lat = np.array([r[2] for r in rows])
        lon = np.array([r[3] for r in rows])
        self.plane = addr_links.Plane(lon, lat)
        self.tree = STRtree(self.plane.points(lon, lat))
        named = collections.defaultdict(list)
        for i, r in enumerate(rows):
            named[addre_io.fold_key(r[0].upper())].append(i)
        self.byname = {n: (np.array(ix), lat[ix], lon[ix]) for n, ix in named.items()}

    def __call__(self, lat, lon):
        return self.lvs[int(self.tree.nearest(self.plane.points(lon, lat)[0]))]

    def on_street(self, name, lat, lon, km):
        """The ladder of the nearest addresses on a street of that name within km, else None."""
        got = self.byname.get(addre_io.fold_key(str(name).upper()))
        if got is None:
            return None
        ix, la, lo = got
        d = self.np.hypot((la - lat) * 111.2, (lo - lon) * 111.2 * math.cos(math.radians(lat)))
        i = int(d.argmin())
        return self.lvs[ix[i]] if d[i] <= km else None


def link_refs(tile_recs, la, lo, x, y, lat, around=False):
    """(refs, foot x, foot y, parcel code) of the nearest link to a point, in its own parcel
    or, with around, the nearest of its own and the eight around it; None when none has a road."""
    rc = code_rc(la, lo)
    assert rc is not None, (la, lo)
    best = None
    for dr, dc in [(0, 0)] + ([(a, b) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b] if around else []):
        code = clarion_bg.parcel_code(1, rc[0] + dr, rc[1] + dc)
        rec = tile_recs.get(code)
        got = poi_point.nearest_link_refs(rec[0], rec[1], x - 2048 * dc, y - 2048 * dr, lat) if rec else None
        if got is None:
            continue
        refs, (fx, fy) = got
        mx, my = poi_point.parcel_metres(lat)
        dist = math.hypot((fx - (x - 2048 * dc)) * mx, (fy - (y - 2048 * dr)) * my)
        if best is None or dist < best[0]:
            best = (dist, refs, fx, fy, code)
        if not around:
            break
    return None if best is None else best[1:]


def adm_new(ladder, name, lang=20):
    """An ADM name record: u16 halfwords, depth, 1, name halfwords, ff, ladder, the 2 bytes
    after it (00 14 on all but 49 of POINT021's 26,222: the local language), name."""
    nm = name + b'\0' * (len(name) % 2)
    body = bytes((len(ladder), 1, len(nm) // 2, 0xff)) + struct.pack('>%dHH' % len(ladder), *ladder, lang) + nm
    return struct.pack('>H', (2 + len(body)) // 2) + body


def untwin(name, twin):
    """A unit's name without the profile's twin suffix ([addr.tree] twin.suffix: STARGARD (GMINA))."""
    return name[:-len(twin)] if twin and name.endswith(twin) else name


def list_name(remap, lad, name):
    """A row's name for the lists: with [build] list_letters its own letters in the font
    slots (moves.json spell); without it the folded name, as before."""
    if not clarion_format.LIST_LETTERS:
        return name
    return clarion_format.list_text(remap.spell.get(lad, name))


def rebuilt_adm(names, remap, codec='latin-1', twin=''):
    """The ADM name records of a tree written anew (icode_rebuild.py): as the card has them,
    a record for every row at the depths the frame lists (Poland: gminas and settlements),
    none for a settlement named like its gmina (the gmina's record stands for it), in search
    key order. Records in other languages (CRACOVIE, GRUNBERG) come from the tree's own names
    (moves.json own_names), or, for a tree with none, follow the card's where their row was
    found again by name."""
    parsed = [point_v5.adm_parse(r) for r in names]
    depths = {d for d, _l, _m, _n in parsed}
    deepest = max(depths)
    named = {lad: n for lad, n, _ll in remap.tree}
    out = []
    for lad, name, _ll in remap.tree:
        if len(lad) not in depths:
            continue
        if len(lad) == deepest and name == untwin(named[lad[:-1]], twin):
            continue
        out.append(adm_new(lad, list_name(remap, lad, name).encode(codec, 'replace')))
    if remap.own_names is not None:
        # other languages from the tree (OSM name:de and the like), by the same rule
        for lad, langs in remap.own_names.items():
            if len(lad) not in depths:
                continue
            if len(lad) == deepest and named[lad] == untwin(named[lad[:-1]], twin):
                continue
            for lang, nm in sorted(langs.items()):
                out.append(adm_new(lad, nm.encode(codec, 'replace'), lang))
    else:
        for r, (d, lad, mid, _n) in zip(names, parsed):
            old = struct.unpack('>%dH' % d, lad)
            if mid != b'\0\x14' and old not in remap.unmatched:
                out.append(r[:6] + struct.pack('>%dH' % d, *remap(old)) + r[6 + 2 * d:])
    out.sort(key=lambda r: (point_v5.search_key(point_v5.adm_parse(r)[3].decode(codec)), point_v5.adm_parse(r)[1]))
    return out


def tree_settlements(remap, tile_recs, fmt, skipped, st):
    """Settlement records (the destination of a city chosen on the keyboard) for every row of
    a tree written anew that has coordinates, each on its nearest road."""
    deepest = max(len(lad) for lad, _n, _ll in remap.tree)
    out = []
    for lad, name, ll in remap.tree:
        if len(lad) != deepest or not ll:
            continue
        la, lo, y, x = addre_io.parcel_point(*ll)
        got = link_refs(tile_recs, la, lo, x, y, ll[0], around=True)
        if got is None:
            skipped.append(dict(name=name, why='no road in or around its parcel'))
            st['settlements without a road'] += 1
            continue
        refs, _fx, _fy, (gla, glo) = got
        out.append(dict(name=fmt.text(list_name(remap, lad, name)), levels=lad, category=point_v5.SETTLEMENT,
                        subcategory=0xffff, lat=la, lon=lo, xw=0x800 | max(0, min(2047, round(x))),
                        y=max(0, min(2047, round(y))), glat=gla, glon=glo, refs=refs, items=b'', address=b'',
                        tel=(0xffff, 0xffff), flags=0x0c, tail=None))
        st['settlements'] += 1
    return out


def build(old, pois, tile_recs, fmt, remap=None, streets=None, twin=''):
    """A point_v5.Point-shaped object with the new content, and the stats. remap
    (icode_remap.Remap): the area tree written anew by the icode step, whose rows become
    the settlements and the ADM frame; streets (StreetLadders) gives a facility its ladder."""
    fields = [point_v5.parse_name_record(r) for r in old.names]
    adm_names, adm_keys, adm_rows = old.adm_names, old.adm_keys, old.adm_rows
    if remap and remap.rebuilt:
        adm_names = rebuilt_adm(old.adm_names, remap, fmt.codec, twin)
    if adm_names != old.adm_names:
        adm_keys, adm_rows = point_v5.adm_index(adm_names, fmt.codec)
    lang_of = {point_v5.parse_row(r)['name_idx']: point_v5.parse_row(r)['lang'] for r in old.rows}
    recs: list[tuple[point_v5.NameRecord, int, str | None]] = []    # (record fields, language, phone)
    st = collections.Counter()
    skipped = []
    if remap and remap.rebuilt:
        towns = tree_settlements(remap, tile_recs, fmt, skipped, st)
        recs += [(point_v5.NameRecord(**f), point_v5.LANG_LOCAL, None) for f in towns]
        fields = []
        ladder = streets or Ladders(towns)
    else:
        ladder = Ladders(fields)
    for i, f in enumerate(fields):
        if f['category'] != point_v5.SETTLEMENT:
            continue
        lat, _lon = point_ll(f['lat'], f['lon'], f['xw'] & 0x7ff, f['y'])
        got = link_refs(tile_recs, f['lat'], f['lon'], f['xw'] & 0x7ff, f['y'], lat, around=True)
        if got is None:
            skipped.append(dict(name=point_v5.text(f['name']).decode(fmt.codec), why='no road in or around its parcel'))
            st['settlements without a road'] += 1
            continue
        refs, _fx, _fy, (gla, glo) = got
        recs.append((point_v5.NameRecord(**{**f, 'refs': refs, 'glat': gla, 'glon': glo}), lang_of[i], None))
        st['settlements'] += 1
    for p in pois:
        la, lo, y, x = addre_io.parcel_point(p['lat'], p['lon'])
        got = link_refs(tile_recs, la, lo, x, y, p['lat'])
        if got is None:
            skipped.append(dict(name=p['name'], id=p['id'], why='no road in its parcel'))
            st['facilities without a road'] += 1
            continue
        refs, fx, fy, _code = got
        name = point_v5.facility_text(p['name'].upper())
        if name is None:
            skipped.append(dict(name=p['name'], id=p['id'], why='a letter outside Latin-1 with no factory spelling'))
            continue
        key = point_v5.search_key(name.decode(fmt.codec))
        if not key or not key.isascii():
            skipped.append(dict(name=p['name'], id=p['id'], why='no key the keyboard can type'))
            continue
        x, y = max(0, min(2047, round(fx))), max(0, min(2047, round(fy)))
        recs.append((point_v5.NameRecord(name=name, levels=ladder(p['lat'], p['lon']), category=p['cat'], subcategory=p['sub'],
                          lat=la, lon=lo, xw=0x800 | x, y=y, glat=la, glon=lo, refs=refs, items=b'', address=b'',
                          tel=(0xffff, 0xffff), flags=0x0c, tail=None), point_v5.LANG_LOCAL, p.get('phone')))
        st['facilities'] += 1
    recs.sort(key=lambda t: (t[0]['category'], t[0]['name'], t[0]['levels'], t[0]['lat'], t[0]['lon'], t[0]['xw'], t[0]['y']))
    names, infos, langs = [], [], []
    for f, lang, phone in recs:
        if phone:
            f = point_v5.NameRecord(**{**f, 'tel': (0, len(infos))})
            infos.append(point_v5.info_record(phone.encode('ascii')))
        names.append(point_v5.name_record(**f))
        langs.append(lang)
    fields = [point_v5.parse_name_record(r) for r in names]

    def full_keys(sel):
        bykey = collections.defaultdict(list)
        for i, f in enumerate(fields):
            if not sel(f):
                continue
            # no later-word flag: the QY7 factory rows never carry one (point_v5)
            for u, _later in inter_io.word_keys(point_v5.search_key(point_v5.text(f['name']).decode(fmt.codec))):
                bykey[u].append(i)
        keys, rows = [], []
        for u in sorted(bykey):
            hits = sorted(set(bykey[u]), key=lambda i: (addre_io.fold_key(point_v5.text(fields[i]['name']).decode(fmt.codec)),
                                                         fields[i]['name'], fields[i]['levels'], fields[i]['category'], i))
            keys.append((u, len(rows), len(hits)))
            rows += [point_v5.row(fields[i]['levels'], i, fields[i]['category'], fields[i]['subcategory'], langs[i])
                     for i in hits]
        return [(u, s, n) for u, (_, s, n) in zip(addr_links.shortest_keys([k[0] for k in keys]), keys)], rows

    keys, rows = full_keys(lambda f: True)
    cats = sorted({f['category'] for f in fields})
    subs = sorted({(f['category'], f['subcategory']) for f in fields if f['subcategory'] != 0xffff})
    out = PointContent(
        prefix=old.prefix, df=old.df, keys=keys, rows=rows, names=names, infos=infos,
        cats=[((old.area, c), *full_keys(lambda f, c=c: f['category'] == c)) for c in cats],
        subs=[((old.area, *cs), *full_keys(lambda f, cs=cs: (f['category'], f['subcategory']) == cs)) for cs in subs],
        near=[], adm_head=old.adm_head, adm_df=old.adm_df,
        adm_keys=adm_keys, adm_rows=adm_rows, adm_names=adm_names)
    for c in cats:
        seen, items = set(), []
        for i, f in enumerate(fields):
            k = (f['name'], f['lat'], f['lon'], f['xw'], f['y'])
            if f['category'] != c or k in seen:
                continue
            seen.add(k)
            items.append((i, c, f['subcategory'], f['lat'], f['lon'], f['xw'], f['y'], langs[i], point_v5.text(f['name'])))
        w = (0,) * 11 + (c,)
        out.near.append((w, items, any(it[2] != 0xffff for it in items)))
    st['phones'] = len(infos)
    return out, st, skipped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('outdir')
    ap.add_argument('--profile', required=True)
    ap.add_argument('--card', required=True, help='the base card image; read for ICODE001.DAT and its POINT file')
    ap.add_argument('--pois', required=True, help="extract_pois.py's output")
    ap.add_argument('--tiles', nargs='+', required=True)
    ap.add_argument('--icode', help="the icode step's folder: its area tree and moves.json in place of the card's")
    ap.add_argument('--streets', help="the addr step's street_ladders.json: a facility's ladder is that of the addresses nearest it")
    a = ap.parse_args()
    P = clarion_profile.load(a.profile)
    fmt = P.fmt
    if not fmt.refer_v5:
        raise SystemExit('profile %s is format %s; this writes X08-02 POINT files only' % (P.name, fmt.name))
    with fatread.Fat32(a.card) as fs:
        ic, remap = icode_remap.area_icode(a.icode, card_file(fs, '/REFER001/ICODE001.DAT')[0])
        ordinal = icode_io.iso_ordinal(ic, P.country)
        name = 'POINT%03d.DAT' % (ordinal + 1)
        factory, packed = card_file(fs, '/REFER001/' + name)
    old = point_v5.Point(factory)
    if old.area != ordinal:
        raise SystemExit('%s on the card is area %d, not country %d (ordinal %d)' % (name, old.area, P.country, ordinal))
    pois = json.load(open(a.pois))
    tile_recs = poi_point.road_tile_records(a.tiles)
    poi_point.OWN = P.country
    twin = P.raw.get('addr', {}).get('tree', {}).get('twin', {}).get('suffix', '')
    new, st, skipped = build(old, pois, tile_recs, fmt, remap, StreetLadders(a.streets) if a.streets else None, twin)
    out = point_v5.assemble(new, fmt.deflate)
    back = point_v5.Point(out)
    assert (back.keys, back.rows, back.names, back.infos) == (new.keys, new.rows, new.names, new.infos)

    od = Path(a.outdir)
    od.mkdir(parents=True, exist_ok=True)
    (od / name).write_bytes(out)
    files = {'REFER001/' + name: name}
    if packed:
        import card_pack
        c, i = card_pack.wrap(out)
        (od / (name + '.cmp')).write_bytes(c)
        (od / (name + '.ind')).write_bytes(i)
        files = {'REFER001/%s.%s' % (name, x): '%s.%s' % (name, x) for x in ('cmp', 'ind')}
    (od / 'card.json').write_text(json.dumps(dict(files=files, index={'REFER001:' + name: len(out)}), indent=1))
    (od / 'point_skipped.json').write_text(json.dumps(skipped, ensure_ascii=False, indent=1))
    per = collections.Counter(point_v5.parse_name_record(r)['category'] for r in new.names)
    print('%s: ordinal %d; %s' % (name, ordinal, ', '.join('%s %d' % kv for kv in sorted(st.items()))))
    print('categories: %s' % ' '.join('%d:%d' % kv for kv in sorted(per.items())))
    print('%s %d B (factory %d B): %d keys, %d rows, %d records, %d categories, %d sub-categories%s'
          % (name, len(out), len(factory), len(new.keys), len(new.rows), len(new.names), len(new.cats), len(new.subs),
             ', packed' if packed else ''))


if __name__ == '__main__':
    main()
