#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Add facilities from extract_pois.py to a POINT file.

    poi_point.py POINT001.DAT pois.json out.DAT [--road-tile TILE.DAT] [--road-tile TILE.DAT ...]
                 [--fold Þ=TH,þ=th,Ð=D,ð=d] [--adm-lang 20] [--settlements-yfirst]
                 [--ref-base 0x8000] [--lang 63] [--municipalities ICELAND.osm.pbf]
                 [--calling-code 354] [--allow-placeholder-refs] [--allow-missing-ladder]

The file is taken apart with point_io.Point and put back with every search frame rebuilt:
the letter trie and data records (one per word of every name, flag 0x4000 on the later
words), the name frame, the ADM frame (slots 280 and 287, the settlements' municipality and
settlement rows) and the per-category frames (slot 15 nearby trees, slot 278 CATEGORY
tries) for every category present, the ones already in the file included. The settlements are
category 31, which the unit searches for a town's CITY CENTER; they get no sub-category frame.
Before touching anything the ADM frame is rebuilt and compared with the file's.

Each facility's ladder comes from --municipalities, an OSM extract of admin_level=6
boundaries (load_municipalities): the municipality polygon containing the facility, mapped
to the POINT settlement row of the same name (ladder_leaf). Without --municipalities the
old nearest-settlement ladder stands instead, for callers with no OSM extract on hand - it
picks the wrong town 39% of the time on the factory data and is kept
only for that case. --settlements-yfirst reads the existing settlement positions swapped,
for a POINT file whose settlements were written y first (by older builds). The position words are
its own level-1 parcel (x first, our own convention).

Refs are the start/end nodes of the street link nearest the facility in its own parcel's
road record (--road-tile, read with shape_index/fa_encode; never a factory tile), by
point-to-segment distance over each link's own polyline rather than nearest vertex
(nearest_link_refs), and the search position is snapped to that link's foot point - the
map icon, written elsewhere, keeps the OSM position. A settlement whose refs are not on a
road gets the same, from the eight parcels around it where its own has none. A facility's
parcel with no road record at all, or no --road-tile given at all, keeps the old placeholder
ref and is listed on stderr.
Either kind of placeholder, or a facility whose municipality has no POINT node, makes this
exit non-zero unless --allow-placeholder-refs / --allow-missing-ladder says to proceed
anyway - stderr, not silence either way, because no card we have shows what the factory
does there (facility_refs' docstring) and a silently wrong ladder is the bug this replaced.
A facility's phone, if it has one, goes in the telephone frame as the factory writes it
(phone_number.phone_text); --calling-code is for the numbers without a country code. No
address, a data id past the highest one in the file; a name that has none gets one too.
--fold adds keyboard foldings to addre_io.fold_key for the trie keys; --adm-lang is the
language the ADM rows carry (20 where the country's language is none of the 18 menu languages).
"""
import json
import math
import os
import struct
import sys
import unicodedata
from typing import Any

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import addre_io, clarion_bg, frames, point_io, shape_index  # noqa: E402
from phone_number import phone_text  # noqa: E402

PARCEL_DEG = (1 / 48, 1 / 32)    # level-1 parcel height and width in degrees
EARTH_M = 111320                 # metres per degree of latitude (osm_roads.py, house_encode.py, rd_build.py)


def parcel_metres(lat):
    """Metres per level-1 position unit (0-2047 inside a parcel) at this latitude: x is
    1/32 degree of longitude (addre_io.parcel_point: fx = (lon + 924) * 32), shrunk by
    cos(lat); y is 1/48 degree of latitude (fy = lat * 48), no shrink."""
    return (1 / 32) / 2048 * EARTH_M * math.cos(math.radians(lat)), (1 / 48) / 2048 * EARTH_M


def keyunits(s, kw):
    out = bytearray()
    for ch in s:
        b = ch.encode('utf-8')
        assert len(b) <= kw, s
        out += b + b'\0' * (kw - len(b))
    return bytes(out)


# the factory keys (POINT018): '.', '+' and ',' fold to a space (S.A.R.L. -> S A R L, P+R -> P R,
# APOTEKA 36,6 -> 36 6), quotes vanish, runs of spaces collapse. Brackets fold to a space in
# facility and area-name keys alike (HUNG(A)RY -> HUNG A RY): no key keeps one across 2,005
# facility names and 159 Polish area names on the 2017 card
PUNCT = {'\xa0': ' ', '\u2013': ' ', '\u2014': ' ', '\u2018': "'", '\u2019': "'", '\u201c': '', '\u201d': '', '"': '',
         '.': ' ', '+': ' ', ',': ' ', '(': ' ', ')': ' '}
unfolded = []     # characters no folding reached, dropped from the keys and reported


def word_starts(s):
    """Where the factory cuts a name into keys (POINT018): the whole name, every later word
    of two or more characters whatever it starts with (&CO, '90, /KEMI; a lone & or / gets
    none), and after a one-letter elision (D'ARMES gives ARMES, BAMBERG'S gives no S)."""
    out, p = [], 0
    for w in s.split(' '):
        if p == 0 or len(w) >= 2:
            out.append(p)
            if len(w) >= 4 and w[1] == "'":
                out.append(p + 2)
        p += len(w) + 1
    return out


def word_keys(name: str, kw, fold=None, allow_non_ascii=None):
    """One key per word start, the whole remainder from it, and whether it is a later word."""
    s = ' '.join(addre_io.fold_key(''.join(PUNCT.get(c, c) for c in name),
                                   dict(addre_io.POINT_KEY_FOLD, **(fold or {}))).upper().split())
    keep = addre_io.POINT_KEY_LETTERS if (allow_non_ascii if allow_non_ascii is not None else kw >= 2) else frozenset()
    if any(not c.isascii() and c not in keep for c in s):
        unfolded.extend(c for c in s if not c.isascii() and c not in keep)
        s = ' '.join(''.join(c if c.isascii() or c in keep else ' ' for c in s).split())
    if not s:
        return []
    return [(keyunits(s[p:], kw), p > 0) for p in word_starts(s)]


def parcel_latlon(la, lo, x, y):
    row, col = clarion_bg.parcel_rowcol(1, la, lo)
    return (row + y / 2048) * PARCEL_DEG[0], (col + x / 2048) * PARCEL_DEG[1] - 924


def road_tile_records(paths):
    """Parcel code -> (plain, bg) road records, merged from our own built level-1 tiles.
    shape_index.tile_records reads through clarion_tile.read_tile, fine for a tile we built
    ourselves; never call it on a factory tile (it reached 45 GB on one and swapped)."""
    recs = {}
    for path in paths:
        recs.update(shape_index.tile_records(open(path, 'rb').read()))
    return recs


def shape_links(shapes):
    """[(shape, lid, [q, ...])]: every link's own chain of point-words in geometry order,
    bounded by its own start (or, where it shares a node with the previous link rather
    than owning one, that link's last point)."""
    out = []
    for s in shapes:
        pts = sorted(s['points'].items())
        cur = None
        for i, (q, (role, lid)) in enumerate(pts):
            if lid is None:
                continue
            if cur is None or cur[1] != lid:
                prev = [pts[i - 1][0]] if i > 0 and role != 'start' else []
                cur = (s, lid, prev)
                out.append(cur)
            cur[2].append(q)
    return out


def seg_dist(px, py, ax, ay, bx, by):
    """Distance from (px, py) to segment a-b, and the foot of the perpendicular (clamped
    to the segment)."""
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L))
    fx, fy = ax + t * dx, ay + t * dy
    return math.hypot(px - fx, py - fy), fx, fy


_SEGMENTS = {}


OWN = None      # a country's ISO number: only its roads take a place, in a cell it shares


def _parcel_segments(plain, bg):
    """(g, (ax, ay, bx, by, owner)) of one 0x00fa record: every segment of every link's own
    polyline in parcel units, in shape_links order, and its (shape, lid); segments None
    where the record has no link. Kept per record: a settlement looks at nine parcels and
    the POINT build asks a million times."""
    got = _SEGMENTS.get(plain)
    if got is not None and got[0] is bg:
        return got[1]
    _code, g, shapes = shape_index.shapes_of(plain, bg)
    w = struct.unpack('>%dH' % (len(plain) // 2), plain)
    rows, owner = [], []
    for shape, lid, qs in shape_links(shape_index.own(shapes, OWN)):
        for a, b in zip(qs, qs[1:]):
            rows.append(((w[a] & 0x7ff), (w[a + 1] & 0x7ff), (w[b] & 0x7ff), (w[b + 1] & 0x7ff)))
            owner.append((shape, lid))
    if rows:
        arr = np.array(rows, dtype=float)
        segs = (arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3], owner)
    else:
        segs = None
    _SEGMENTS[plain] = (bg, (g, segs))
    return g, segs


def nearest_link_refs(plain, bg, x, y, lat):
    """Refs and foot point of the street link nearest (x, y) in one level-1 0x00fa
    record: the link minimising point-to-segment distance (metres, isotropic at this
    latitude via parcel_metres) over its own polyline, not the nearest vertex over every
    shape: 2,607/2,636 POINT018 facilities land on the factory's own
    referenced link this way, against 1,371/2,636 for nearest-vertex. Refs are that
    link's own start and end node (a node it shares with the previous link, rather than
    one it owns, stands in for a start node of its own) - the K and I words,
    tagged 2/3 ascending or 4/5 descending."""
    g, segs = _parcel_segments(plain, bg)
    if segs is None:
        return None
    ax, ay, bx, by, owner = segs
    mx, my = parcel_metres(lat)
    px, py = x * mx, y * my
    ax, ay, bx, by = ax * mx, ay * my, bx * mx, by * my
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    with np.errstate(invalid='ignore', divide='ignore'):
        t = np.where(L == 0, 0.0, np.clip(((px - ax) * dx + (py - ay) * dy) / L, 0, 1))
    fxs, fys = ax + t * dx, ay + t * dy
    k = int(np.argmin(np.hypot(px - fxs, py - fys)))      # the first of equals, as a loop finds it
    shape, lid = owner[k]
    fx, fy = float(fxs[k] / mx), float(fys[k] / my)
    pts = sorted(shape['points'].items())
    idxs = [i for i, (pq, (prole, plid)) in enumerate(pts) if plid == lid]
    i0, i1 = idxs[0], idxs[-1]
    end_q, (end_role, _) = pts[i1]
    assert end_role == 'end', (lid, pts)
    start_role = pts[i0][1][0]
    assert start_role == 'start' or i0 > 0, (lid, pts)   # pts[i0 - 1] wraps to the last point otherwise
    start_q = pts[i0][0] if start_role == 'start' else pts[i0 - 1][0]
    start_v, end_v = start_q - g, end_q - g
    tags = (2, 3) if start_v < end_v else (4, 5)
    return ((tags[0], 0x40, start_v), (tags[1], 0x40, end_v)), (fx, fy)


def facility_refs(tile_recs, la, lo, x, y, lat, problems=None, name=''):
    """Refs and foot point for a facility: the nearest street link in its own level-1
    parcel. A parcel with no 0x00fa record at all has no factory precedent in
    POINT018/B48R060R.DAT to copy - every POINT018 facility matched to a German parcel in
    that tile has a road there; the few without a match are Luxembourg's, in a tile we do
    not have, not evidence of a roadless parcel - so this reports the gap and returns
    None; the caller keeps a placeholder ref (poi_point.merge: fails unless
    --allow-placeholder-refs) instead of inventing a fallback here."""
    rec = tile_recs.get((la, lo))
    result = nearest_link_refs(rec[0], rec[1], x, y, lat) if rec is not None else None
    if result is None and problems is not None:
        problems.append('%s: no street in its own parcel %04x %04x' % (name, la, lo))
    return result


def load_municipalities(pbf):
    """Administrative boundaries as (name, shapely polygon) pairs, for the ladder's
    point-in-polygon test: admin_level=6 relations (Iceland's municipalities), the way
    osm_roads.region reads a given relation list, but every one in the extract rather than
    a fixed set. Needs osmium and shapely; an OSM extract, never a factory tile."""
    import osmium
    import osmium.geom
    import shapely
    import shapely.wkb
    fab = osmium.geom.WKBFactory()
    out = []

    class H(osmium.SimpleHandler):
        def area(self, a):
            if a.tags.get('boundary') != 'administrative' or a.tags.get('admin_level') != '6':
                return
            name = a.tags.get('name')
            if name:
                out.append((name, shapely.wkb.loads(fab.create_multipolygon(a), hex=True)))
    H().apply_file(pbf, locations=True)
    for _name, poly in out:
        shapely.prepare(poly)
    return out


def muni_name_of(lat, lon, municipalities):
    """The name of the municipality polygon containing (lat, lon), or None."""
    import shapely
    for name, poly in municipalities:
        if shapely.contains_xy(poly, lon, lat):
            return name
    return None


def town_municipalities(towns, municipalities):
    """Which OSM municipality each POINT settlement row's own position falls in: not a
    name match (an official admin name like "Hafnarfjarðarkaupstaður" or
    "Seltjarnarnesbær" doesn't fold onto the settlement's own display name,
    "HAFNARFJÖRÐUR" or "SELTJARNARNES" - Icelandic declension, not a simple affix), so
    this tests containment on each settlement's own coordinates instead and groups by
    that. Returns {index into towns: municipality name or None}."""
    return {i: muni_name_of(lat, lon, municipalities) for i, (_nm, _lv, (lat, lon)) in enumerate(towns)}


def ladder_leaf(muni_name, towns, town_munis, lat, lon):
    """The ladder of the POINT settlement(s) whose own position falls inside this
    municipality (town_munis, from town_municipalities). A municipality can hold more
    than one settlement row (GARÐABÆR and GARÐABÆR (ÁLFTANES), both inside today's merged
    Garðabær boundary) - among those, the nearest one to the facility is the leaf; with
    only one candidate there is no choice to make. None if the file has no row for this
    municipality at all."""
    cands = [towns[i][1:] for i, m in town_munis.items() if m == muni_name]
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0][0]
    return min(cands, key=lambda c: math.hypot(c[1][0] - lat, (c[1][1] - lon) * math.cos(math.radians(lat))))[0]


def adm_frame(at, p, fold, adm_lang):
    """The ADM frame for the settlements of a parsed POINT file, at file offset at."""
    names, keys = [], {}
    for nr in p.names:
        f = point_io.parse_name_record(nr)
        if f['category'] != point_io.SETTLEMENT:
            continue
        names += [(f['name'], f['levels'][:2], adm_lang), (f['name'], f['levels'], adm_lang)]
    for i, (nm, lv, lang) in enumerate(names):
        for u, later in word_keys(nm, frames.ADM_KW, fold):
            keys.setdefault(u, []).append((i, later))
    return frames.adm(at, p.area, p.nlevel, names, keys)


def add_frames(out, names, keys, recs, fold, adm_lang):
    """The search frames (ADM, category, sub-category) after the base structure `out`, with their
    slot pointers. Their addresses are absolute, so they are built where they land."""
    at = frames.up(len(out))
    q = point_io.Point(out)
    frame, h, dfo = adm_frame(at, q, fold, adm_lang)
    out = bytearray(out) + b'\0' * (at - len(out)) + frame
    struct.pack_into('>IH', out, 0x800 + 6 * 280, addre_io.addr(h), 1)
    struct.pack_into('>IH', out, 0x800 + 6 * 287, addre_io.addr(dfo), 1)
    # the category frames: every category and facility (category, sub-category) pair present,
    # trie keys in key order, records in the factory's within-key order
    cs_of = {i: (f['category'], f['subcategory']) for i, f in
             ((i, point_io.parse_name_record(nr)) for i, nr in enumerate(names))}

    def by(pred):
        return point_io.select_records(keys, recs, names, lambda r: pred(cs_of[struct.unpack_from('>I', r, 28)[0]]), fold)
    cats = [(code,) + by(lambda cs: cs[0] == code) for code in sorted({c for c, _s in cs_of.values()})]
    subs = [pair + by(lambda cs: cs == pair)
            for pair in sorted({cs for cs in cs_of.values() if cs[0] != point_io.SETTLEMENT and cs[1] != 0xffff})]
    if cats:
        at = frames.up(len(out))
        blob, s15, s278 = point_io.category_frames(at, q.area, cats, names, fold)
        out += b'\0' * (at - len(out)) + blob
        struct.pack_into('>IH', out, 0x800 + 6 * 15, *s15)
        struct.pack_into('>IH', out, 0x800 + 6 * 278, *s278)
    if subs:
        at = frames.up(len(out))
        blob, s279 = point_io.subcategory_frames(at, q.area, subs, q.kw)
        out += b'\0' * (at - len(out)) + blob
        struct.pack_into('>IH', out, 0x800 + 6 * 279, *s279)
    return bytes(out), cats


def merge(d, pois, fold=None, adm_lang=20, ref_base=0x8000, lang=point_io.LANG_LOCAL,
          road_tiles=None, settlements_yfirst=False, problems=None,
          allow_placeholder_refs=False, municipalities=None, allow_missing_ladder=False, calling_code=None):
    """Bytes of the POINT file d with the facilities of pois added. road_tiles, paths to
    our own built level-1 tiles, gives every facility real refs (facility_refs) and snaps
    its search position to the foot of the chosen link (the factory's own facilities sit
    0-2 m from their referenced link, median 0; the map icon keeps the
    OSM position, written elsewhere). Without road_tiles, or where a facility's own parcel
    has no road record, the old placeholder ref is kept and this raises unless
    --allow-placeholder-refs lets it through. settlements_yfirst reads the existing
    settlement records' position words swapped for the area ladder, for a POINT file
    written y first (a bug of older builds: the ladder picked
    MOSFELLSBÆR for a hospital at (64.1410, -21.7590), 0.0444 against REYKJAVÍK's 0.0452, because the
    settlements decoded mirrored).

    municipalities, (name, polygon) pairs from load_municipalities, assigns the ladder by
    administrative containment instead of nearest settlement: the municipality polygon a
    facility's position falls in, mapped to the POINT settlement row of the same name (or
    the nearest of several sharing it as a prefix - ladder_leaf). Without municipalities
    the old nearest-settlement ladder stands, for callers with no OSM extract on hand.
    A facility whose municipality has no row in the file gets the country's own root ladder
    and this raises unless --allow-missing-ladder lets it through - never the nearest
    settlement regardless of distance.

    problems, a list, collects one line per facility with a placeholder ref or a missing
    ladder, if given, whether or not the corresponding --allow- flag was passed."""
    p = point_io.Point(d)
    old_adm, h, dfo = adm_frame(p.extra_off, p, fold, adm_lang)
    if d[p.extra_off:p.extra_off + len(old_adm)] != old_adm:
        raise SystemExit('the ADM frame rebuilt from the settlements differs from the file; '
                         'check --fold and --adm-lang')
    fields = [point_io.parse_name_record(nr) for nr in p.names]
    towns = [(f['name'], f['levels'],
              parcel_latlon(f['lat'], f['lon'], *((f['y'], f['x']) if settlements_yfirst else (f['x'], f['y']))))
             for f in fields if f['category'] == point_io.SETTLEMENT]
    root = (p.area,) + (0,) * (p.nlevel - 1)
    road_problems, ladder_problems = [], []
    town_munis = town_municipalities(towns, municipalities) if municipalities is not None else None

    def ladder(lat, lon, name):
        if municipalities is not None:
            muni = muni_name_of(lat, lon, municipalities)
            lv = ladder_leaf(muni, towns, town_munis, lat, lon) if muni else None
            if lv is not None:
                return lv
            msg = ('%s: outside every municipality polygon' % name if muni is None else
                   '%s: no POINT node for municipality %r' % (name, muni))
            ladder_problems.append(msg)
            if problems is not None:
                problems.append(msg)
            return root
        if not towns:
            return root
        return min(towns, key=lambda t: math.hypot(t[2][0] - lat, (t[2][1] - lon) * math.cos(math.radians(lat))))[1]

    names, tels = list(p.names), list(p.tels)
    tile_recs = road_tile_records(road_tiles) if road_tiles else None
    # CITY CENTER is a destination, so a settlement's refs must name road points, as the stock
    # card's do. The ladders keep the positions the file came with: a move onto a road can cross
    # a municipality line
    moved = {}       # name index -> the parcel and position words of its data records
    if tile_recs is not None:
        places = iter(towns)
        for i, f in enumerate(fields):
            if f['category'] != point_io.SETTLEMENT:
                continue
            _name, _lv, (lat, lon) = next(places)
            if all(on_road(tile_recs, f)):
                continue
            got = near_refs(tile_recs, lat, lon)
            if got is None:
                road_problems.append(f['name'])
                if problems is not None:
                    problems.append('%s: no street in its parcel or the eight around it' % f['name'])
                continue
            _off, (la, lo), refs, x, y, _beside = got
            nf: dict[str, Any] = dict(f)
            nf.update(lat=la, lon=lo, x=x, y=y, glat=la, glon=lo, refs=refs)
            names[i] = point_io.name_record(**nf)
            moved[i] = struct.pack('>4H', la, lo, 0x800 | x, y)
    hits = {}        # key -> [(flags, name index, record bytes)]
    for k, start, n in p.keys:
        for i in range(start, start + n):
            r = p.rec(i)
            w = struct.unpack('>20H', r)
            ni = w[14] << 16 | w[15]
            if ni in moved:
                r = r[:18] + moved[ni] + r[26:]
            hits.setdefault(k, []).append((w[6], ni, r))
    next_id = 1 + max([struct.unpack_from('>I', p.rec(i), 32)[0] for i in range(p.nrec)
                       if struct.unpack_from('>I', p.rec(i), 32)[0] != 0xffffffff] + [0])
    for poi in pois:
        idx = len(names)
        la, lo, y, x = addre_io.parcel_point(poi['lat'], poi['lon'])
        lv = ladder(poi['lat'], poi['lon'], poi['name'])
        result = facility_refs(tile_recs, la, lo, x, y, poi['lat'], problems, poi['name']) if tile_recs is not None else None
        if result is None:
            road_problems.append(poi['name'])
            if tile_recs is None and problems is not None:
                problems.append('%s: no --road-tile given' % poi['name'])
            ref = ref_base + 4 * idx
            refs = ((2, 0x40, ref), (3, 0x40, ref + 1))
        else:
            refs, (fx, fy) = result
            x, y = max(0, min(2047, round(fx))), max(0, min(2047, round(fy)))
        phone, tel_idx = phone_text(poi.get('phone') or '', calling_code), None
        if phone:
            tel_idx = len(tels)
            tels.append(point_io.tel_record(phone))
        names.append(point_io.name_record(poi['name'], lv, p.nlevel, poi['cat'], poi['sub'], lat=la, lon=lo, x=x, y=y,
                                          refs=refs, tel_idx=tel_idx))
        for u, later in word_keys(poi['name'], p.kw, fold):
            fl = 0x4000 if later else 0
            hits.setdefault(u, []).append((fl, idx, point_io.data_record(
                lv, p.nlevel, idx, poi['cat'], poi['sub'], lat=la, lon=lo, x=x, y=y, lang=lang, flags=fl,
                data_id=next_id)))
        next_id += 1
    # the stock card numbers every name; the settlements of an address build come without one
    unnumbered = sorted({i for hs in hits.values() for _fl, i, r in hs if r[32:36] == b'\xff' * 4})
    ids = {i: struct.pack('>I', next_id + n) for n, i in enumerate(unnumbered)}
    hits = {u: [(fl, i, r[:32] + ids[i] + r[36:] if i in ids else r) for fl, i, r in hs] for u, hs in hits.items()}
    if road_problems and not allow_placeholder_refs:
        raise SystemExit('%d facilit%s with a placeholder ref (no road tile, or no road near enough); '
                         'pass --allow-placeholder-refs to proceed:\n  %s'
                         % (len(road_problems), 'y' if len(road_problems) == 1 else 'ies',
                            '\n  '.join(road_problems[:20] + (['...'] if len(road_problems) > 20 else []))))
    if ladder_problems and not allow_missing_ladder:
        raise SystemExit('%d facilit%s with no POINT node for their municipality; '
                         'pass --allow-missing-ladder to proceed:\n  %s'
                         % (len(ladder_problems), 'y' if len(ladder_problems) == 1 else 'ies',
                            '\n  '.join(ladder_problems[:20] + (['...'] if len(ladder_problems) > 20 else []))))
    keys, recs = [], []
    for u in sorted(hits):
        hs = sorted(hits[u], key=lambda h: h[:2])
        keys.append((u, len(recs), len(hs)))
        recs += [h[2] for h in hs]
    # the +0x3c hint stays what the file has: it covers the longest refs+items field, which a
    # facility (two refs, no items: 6 halfwords) never raises above the settlements'
    for nr in names[len(p.names):]:
        assert (nr[10], nr[11]) == (6, 0), (nr[10], nr[11])
    assert frames.point_d(names) == frames.point_d(p.names), 'a facility record raised the +0x3c hint'
    out, _nb, _tb = point_io.assemble(p.prefix, p.df, keys, recs, names, tels, p.cr, p.kw, p.area, p.nlevel)
    return add_frames(out, names, keys, recs, fold, adm_lang)


STOCK_NAME = 40     # the longest name, text and key of a file whose records carry their text (POINT025)
AROUND = [(dr, dc) for dr in (-1, 0, 1) for dc in (-1, 0, 1) if (dr, dc) != (0, 0)]


def plain_name(name):
    """A name as a file with text in its records spells it: capitals, ASCII, 40 characters at most."""
    quotes = {'\u02bb': "'", '\u2018': "'", '\u2019': "'", '\u2013': '-'}
    s = unicodedata.normalize('NFD', ''.join(quotes.get(c) or c for c in name))
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn').upper()
    return ' '.join(''.join(c if ' ' <= c <= '~' else ' ' for c in s).split())[:STOCK_NAME].rstrip()


def near_refs(tile_recs, lat, lon):
    """Where a place meets the road: (metres off, parcel code, refs, x, y, moved) for the nearest
    link of its own level-1 parcel, or with no road there the nearest in the eight around it,
    the place then standing in that parcel. None when none of the nine has a road."""
    la, lo, y, x = addre_io.parcel_point(lat, lon)
    row, col = clarion_bg.parcel_rowcol(1, la, lo)
    mx, my = parcel_metres(lat)
    for ring in ([(0, 0)], AROUND):
        best = None
        for dr, dc in ring:
            code = clarion_bg.parcel_code(1, row + dr, col + dc)
            rec = tile_recs.get(code)
            got = nearest_link_refs(rec[0], rec[1], x - 2048 * dc, y - 2048 * dr, lat) if rec is not None else None
            if got is None:
                continue
            refs, (fx, fy) = got
            off = math.hypot((fx - (x - 2048 * dc)) * mx, (fy - (y - 2048 * dr)) * my)
            if best is None or off < best[0]:
                best = (off, code, refs, max(0, min(2047, round(fx))), max(0, min(2047, round(fy))), (dr, dc) != (0, 0))
        if best is not None:
            return best
    return None


def on_road(tile_recs, f):
    """Per ref of a parsed name record, whether it is a point of a link in its parcel's record."""
    rec = tile_recs.get((f['glat'], f['glon']))
    points = set()
    if rec is not None:
        _code, g, shapes = shape_index.shapes_of(rec[0], rec[1])
        points = {q - g for sh in shapes for q, (_role, lid) in sh['points'].items()}
    return [v in points for _tag, _f, v in f['refs']]


def refs_on_roads(d, road_tiles):
    """(refs that are a point of a link in the record of their parcel, refs in all, names with a
    ref that is not) over a POINT file's name records and our own built tiles."""
    tile_recs = road_tile_records(road_tiles)
    p = point_io.Point(d)
    good = total = 0
    bad = []
    for nr in p.names:
        f = point_io.parse_name_record(nr)
        ok = on_road(tile_recs, f)
        good += sum(ok)
        total += len(ok)
        if not all(ok):
            bad.append(f['name'])
    return good, total, bad


def rebuild(d, pois, road_tiles, fold=None, lang=point_io.LANG_LOCAL, calling_code=None, genres=None, stats=None,
            streets=None):
    """A stock POINT file with its facilities replaced by pois, on the roads of our own tiles.

    The file's settlements (CITY CENTER, category 31) stay, each on the nearest link of the new
    roads; every other name goes, with the telephone number index. The area names (ADM) are the
    file's own. What the header says of the layout is kept (point_io.Layout): a file whose data
    records carry their text gets that text, the key-count flags and the file's own key width.
    A facility's ladder comes from `streets` (a callable `(lat, lon) -> ladder`) when given and
    matching `nlevel`, else from the nearest kept settlement. One with no road in its parcel or
    the eight around it is left out. genres {category: {sub-category: name}} is the card's own
    genre list: a category it lacks is left out, a sub-category it lacks goes under OTHERS.
    stats, a Counter, takes the counts."""
    import collections
    p = point_io.Point(d)
    lay = p.lay
    allow_non_ascii = p.kw >= 2 and any(any(b != 0 for b in k[1::p.kw]) for k, _, _ in p.keys)
    st = stats if stats is not None else collections.Counter()
    adm_names, adm_keys, adm_crkw = point_io.read_adm(d)
    tile_recs = road_tile_records(road_tiles)
    # the file's own numbers bracket the area code: +(1)-(808)-6746200 (POINT025, 27,144 of them)
    bracketed = any(b')-(' in t for t in p.tels[:50])

    def phone(text):
        t = phone_text(text or '', calling_code)
        if t and bracketed and t.startswith(b'+(1)-') and len(t) == 15:
            t = b'+(1)-(%s)-%s' % (t[5:8], t[8:])
        return t
    first = {}      # name index -> its first data record in the stock file
    for r in p.recs:
        first.setdefault(struct.unpack_from('>I', r, 28)[0], r)
    names, tels, hits, towns = [], [], {}, []

    def add(name, lv, cat, sub, lat, lon, tel, data_id, rlang, what):
        got = near_refs(tile_recs, lat, lon)
        if got is None:
            st[what + ' left out: no road in its parcel or the eight around it'] += 1
            return None
        wk = word_keys(name, p.kw, fold, allow_non_ascii=allow_non_ascii)
        if lay.inline:
            wk = [(k[:STOCK_NAME], later) for k, later in wk]
        if not wk or not wk[0][0]:
            st[what + ' left out: no name in the card\'s letters'] += 1
            return None
        off, (la, lo), refs, x, y, moved = got
        st[what + (' on a road of a parcel beside its own' if moved else ' on a road of its own parcel')] += 1
        st[what + ' more than 500 m from the road'] += off > 500
        idx, tel_idx = len(names), None
        if tel:
            tel_idx = len(tels)
            tels.append(point_io.tel_record(tel))
        names.append(point_io.name_record(name, lv, p.nlevel, cat, sub, lat=la, lon=lo, x=x, y=y, refs=refs, tel_idx=tel_idx))
        for u, later in wk:
            fl = point_io.word_flags(len(wk), later) if lay.inline else (0x4000 if later else 0)
            hits.setdefault(u, []).append((fl, idx, point_io.data_record(
                lv, p.nlevel, idx, cat, sub, lat=la, lon=lo, x=x, y=y, lang=rlang, flags=fl, data_id=data_id,
                text=wk[0][0] if lay.inline else None)))
        return parcel_latlon(la, lo, x, y)

    top = 0
    for i, nr in enumerate(p.names):
        r = first.get(i)
        if r is not None and struct.unpack_from('>I', r, 32)[0] != 0xffffffff:
            top = max(top, struct.unpack_from('>I', r, 32)[0])
        if r is None or struct.unpack_from('>H', r, 14)[0] != point_io.SETTLEMENT:
            continue
        f = point_io.parse_name_record(nr)
        lat, lon = parcel_latlon(f['lat'], f['lon'], f['x'], f['y'])
        at = add(f['name'], f['levels'], point_io.SETTLEMENT, f['subcategory'], lat, lon, None,
                 struct.unpack_from('>I', r, 32)[0], r[26], 'settlements')
        if at is not None:
            towns.append((f['levels'], at))
    st['settlements in the stock file'] = sum(1 for i in first if struct.unpack_from('>H', first[i], 14)[0] == point_io.SETTLEMENT)
    town_lvs = [t[0] for t in towns]
    town_lat = np.array([t[1][0] for t in towns], dtype=float)
    town_lon = np.array([t[1][1] for t in towns], dtype=float)
    for poi in pois:
        cat, sub = poi['cat'], poi['sub']
        if genres is not None:
            if cat not in genres:
                st['facilities left out: category %d is not in the card\'s list' % cat] += 1
                continue
            if sub != 0xffff and sub not in genres[cat]:
                other = next((c for c, nm in genres[cat].items() if nm in ('OTHERS', 'OTHER')), 0xffff)
                st['facilities put under OTHERS: the card lacks their sub-category'] += 1
                sub = other
            elif sub == 0xffff and genres[cat]:
                sub = next((c for c, nm in genres[cat].items() if nm in ('OTHERS', 'OTHER')), 0xffff)
        name = plain_name(poi['name']) if lay.inline else poi['name']
        if not name or (not towns and streets is None):
            st['facilities left out: no name in the card\'s letters'] += 1
            continue
        lv = None
        if streets is not None:
            cand = tuple(streets(poi['lat'], poi['lon']))
            if len(cand) == p.nlevel:
                lv = cand
        if lv is None:
            if not towns:
                st['facilities left out: no name in the card\'s letters'] += 1
                continue
            dlat = town_lat - poi['lat']
            dlon = (town_lon - poi['lon']) * math.cos(math.radians(poi['lat']))
            lv = town_lvs[int(np.argmin(np.hypot(dlat, dlon)))]
        top += 1
        add(name, lv, cat, sub, poi['lat'], poi['lon'], phone(poi.get('phone')), top, lang, 'facilities')
    if not names:
        raise SystemExit('no settlement or facility landed on a road of the built tiles')
    keys, recs = [], []
    for u in sorted(hits):
        hs = sorted(hits[u], key=lambda h: h[:2])
        keys.append((u, len(recs), len(hs)))
        recs += [h[2] for h in hs]
    out, _nb, _tb = point_io.assemble(p.prefix, p.df, keys, recs, names, tels, p.cr, p.kw, p.area, p.nlevel,
                                      maxkey_hint=frames.point_d(names))
    out = bytearray(out)
    cs_of = {i: (f['category'], f['subcategory']) for i, f in
             ((i, point_io.parse_name_record(nr)) for i, nr in enumerate(names))}

    def by(pred):
        return point_io.select_records(keys, recs, names, lambda r: pred(cs_of[struct.unpack_from('>I', r, 28)[0]]), fold)
    cats = [(code,) + by(lambda cs: cs[0] == code) for code in sorted({c for c, _s in cs_of.values()})]
    # Keep the stock file's own slot-279 widths: 7 European files use (14, 2) and 34 use (12, 1).
    # Where slot 279 is 1-byte (12, 1), names with no ASCII word stay in the main search, CATEGORY
    # and NEARBY, and are only left out of SUB-CATEGORY.
    stock_279 = point_io.category_table(d, 279)
    sub_crkw = (stock_279[0]['cr'], stock_279[0]['kw']) if stock_279 else None
    sub_kw = sub_crkw[1] if sub_crkw is not None else point_io.SUB_KW
    subs = []
    for pair in sorted({cs for cs in cs_of.values() if cs[0] != point_io.SETTLEMENT and cs[1] != 0xffff}):
        sk, sr = by(lambda cs: cs == pair)
        if sub_kw == 1 and p.kw > 1:
            kept_k, kept_r = [], []
            for u, start, cnt in sk:
                if all(b == 0 for i in range(0, len(u), p.kw) for b in u[i + 1:i + p.kw]):
                    kept_k.append((u, len(kept_r), cnt))
                    kept_r += sr[start:start + cnt]
            sk, sr = kept_k, kept_r
        if sk:
            subs.append(pair + (sk, sr))
    if cats:
        at = frames.up(len(out))
        blob, s15, s278 = point_io.category_frames(at, p.area, cats, names, fold, lay, (p.cr, p.kw) if lay.inline else None)
        out += b'\0' * (at - len(out)) + blob
        struct.pack_into('>IH', out, 0x800 + 6 * 15, *s15)
        struct.pack_into('>IH', out, 0x800 + 6 * 278, *s278)
    if subs:
        at = frames.up(len(out))
        blob, s279 = point_io.subcategory_frames(at, p.area, subs, p.kw, lay, crkw=sub_crkw)
        out += b'\0' * (at - len(out)) + blob
        struct.pack_into('>IH', out, 0x800 + 6 * 279, *s279)
    at = frames.up(len(out))
    if adm_names:
        frame, h, dfo = frames.adm(at, p.area, p.nlevel, adm_names, adm_keys, adm_crkw,
                                   lay.region if lay.region != 0xffff else None, ordered=True)
        out += b'\0' * (at - len(out)) + frame
        struct.pack_into('>IH', out, 0x800 + 6 * 280, addre_io.addr(h), 1)
        struct.pack_into('>IH', out, 0x800 + 6 * 287, addre_io.addr(dfo), 1)
    st['names'] = len(names)
    st['data records'] = len(recs)
    st['categories'] = len(cats)
    st['sub-categories'] = len(subs)
    return bytes(out)


def card_genres(icode):
    """{category: {sub-category: name}} of a card's own genre list, from its ICODE001.DAT."""
    import icode_io

    def chain(at):
        while True:
            r = icode_io.read_row(icode, at)
            if r.nlen == 0:
                return
            at += r.rlen * 2
            yield r

    def read_frame(base):
        return {r.idx: {s.idx: s.name.decode('utf-8', 'replace') for s in chain(base + r.roff * 2)} if not r.nosub and r.cnt else {}
                for r in chain(base)}

    frames_list = icode_io.genre_frames(icode)
    first = read_frame(frames_list[0][1])
    for _vol, base in frames_list:
        g = read_frame(base)
        if any(nm in ('OTHERS', 'OTHER') for subs in g.values() for nm in subs.values()):
            return g
    return first


def rebuild_main(argv):
    """rebuild STOCK.DAT pois.json OUT.DAT --road-tile T ... [--icode ICODE001.DAT] [--calling-code N]
    rebuild --card BASE.img (--file N | --country ISO) pois.json OUTDIR --road-tile T ... [--streets JSON]:
    POINT<N> and the genre list read off the card, the file written as the card stores it, with
    card.json for the card step."""
    import collections
    global OWN
    road_tiles, icode, calling, card, number, country, streets_path = [], None, None, None, None, None, None
    rest = []
    it = iter(argv)
    for a in it:
        if a == '--road-tile':
            road_tiles.append(next(it))
        elif a == '--icode':
            icode = next(it)
        elif a == '--calling-code':
            calling = next(it)
        elif a == '--card':
            card = next(it)
        elif a == '--file':
            number = int(next(it))
        elif a == '--country':
            country = int(next(it))
        elif a == '--streets':
            streets_path = next(it)
        else:
            rest.append(a)
    import card_pack, fatread
    st = collections.Counter()
    name, outdir = 'POINT%03d.DAT' % (number or 0), ''
    if card:
        pois_path, outdir = rest
        if country is not None:
            OWN = country
        with fatread.Fat32(card) as fs:
            try:
                ic = fs.read('/REFER001/ICODE001.DAT')
            except FileNotFoundError:
                ic = card_pack.unwrap(fs.read('/REFER001/ICODE001.DAT.cmp'), fs.read('/REFER001/ICODE001.DAT.ind'))
            genres = card_genres(ic)
            ordinal = None
            if number is None:
                if country is None:
                    raise SystemExit('rebuild --card needs --file N or --country ISO')
                import icode_io
                ordinal = icode_io.iso_ordinal(ic, country)
                number = ordinal + 1
                name = 'POINT%03d.DAT' % number
            try:
                d, packed = fs.read('/REFER001/' + name), False
            except FileNotFoundError:
                d, packed = card_pack.unwrap(fs.read('/REFER001/%s.cmp' % name), fs.read('/REFER001/%s.ind' % name)), True
            if ordinal is not None and point_io.Point(d).area != ordinal:
                raise SystemExit('%s on the card is area %d, not country %s (ordinal %d)'
                                 % (name, point_io.Point(d).area, country, ordinal))
        dest = os.path.join(outdir, name)
    else:
        src, pois_path, dest = rest
        if country is not None:
            OWN = country
        d, packed = open(src, 'rb').read(), False
        genres = card_genres(open(icode, 'rb').read()) if icode else None
    streets = None
    if streets_path and os.path.exists(streets_path):
        addr_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'addr')
        if addr_dir not in sys.path:
            sys.path.insert(0, addr_dir)
        from build_point import StreetLadders
        streets = StreetLadders(streets_path)
    out = rebuild(d, json.load(open(pois_path)), road_tiles, calling_code=calling, genres=genres, stats=st,
                  streets=streets)
    open(dest, 'wb').write(out)
    if card:
        files = {'REFER001/' + name: name}
        if packed:
            c, i = card_pack.wrap(out)
            open(dest + '.cmp', 'wb').write(c)
            open(dest + '.ind', 'wb').write(i)
            files = {'REFER001/%s.%s' % (name, x): '%s.%s' % (name, x) for x in ('cmp', 'ind')}
        with open(os.path.join(outdir, 'card.json'), 'w') as f:
            json.dump(dict(files=files, index={'REFER001:' + name: len(out)}), f, indent=1)
    good, total, bad = refs_on_roads(out, road_tiles)
    for k in sorted(st):
        print('%7d  %s' % (st[k], k))
    print('%7d of %d road references are a link point of the built tiles; %d names with one that is not'
          % (good, total, len(bad)))
    print('%s: %d -> %d bytes' % (dest, len(d), len(out)))
    if unfolded:
        print('%d characters no folding reached, dropped from the keys: %s' % (len(unfolded), ''.join(sorted(set(unfolded)))))
    if bad:
        raise SystemExit('road references off the roads: %s' % ', '.join(bad[:10]))


def main(argv):
    if argv and argv[0] == 'rebuild':
        return rebuild_main(argv[1:])
    def opt(name, default):
        if name in argv:
            i = argv.index(name)
            v = argv[i + 1]
            del argv[i:i + 2]
            return v
        return default
    fold = opt('--fold', None)
    fold = dict(kv.split('=') for kv in fold.split(',')) if fold else None
    adm_lang = int(opt('--adm-lang', '20'))
    ref_base = int(opt('--ref-base', '0x8000'), 0)
    lang = int(opt('--lang', str(point_io.LANG_LOCAL)))
    settlements_yfirst = '--settlements-yfirst' in argv
    if settlements_yfirst:
        argv.remove('--settlements-yfirst')
    allow_placeholder_refs = '--allow-placeholder-refs' in argv
    if allow_placeholder_refs:
        argv.remove('--allow-placeholder-refs')
    allow_missing_ladder = '--allow-missing-ladder' in argv
    if allow_missing_ladder:
        argv.remove('--allow-missing-ladder')
    municipalities_pbf = opt('--municipalities', None)
    calling_code = opt('--calling-code', None)
    road_tiles = []
    while '--road-tile' in argv:
        i = argv.index('--road-tile')
        road_tiles.append(argv[i + 1])
        del argv[i:i + 2]
    src, pois_path, dest = argv
    d = open(src, 'rb').read()
    pois = json.load(open(pois_path))
    municipalities = load_municipalities(municipalities_pbf) if municipalities_pbf else None
    problems = []
    out, cats = merge(d, pois, fold, adm_lang, ref_base, lang, road_tiles or None, settlements_yfirst, problems,
                      allow_placeholder_refs, municipalities, allow_missing_ladder, calling_code)
    open(dest, 'wb').write(out)
    p, q = point_io.Point(d), point_io.Point(out)
    print('%s: names %d -> %d, phones %d -> %d, records %d -> %d, %d -> %d bytes; categories %s'
          % (dest, len(p.names), len(q.names), len(p.tels), len(q.tels), p.nrec, q.nrec, len(d), len(out),
             ' '.join('%d:%d' % (code, len({struct.unpack_from(">I", r, 28)[0] for r in cr})) for code, ck, cr in cats)))
    if unfolded:
        print('  %d characters no folding reached, dropped from the keys: %s' % (len(unfolded), ''.join(sorted(set(unfolded)))))
    if problems:
        print('  %d problems (placeholder ref or missing ladder):' % len(problems))
        for line in problems:
            print('    ' + line)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
