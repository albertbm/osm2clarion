#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Hold the place, water and POI labels of a build against OSM and against the stock cards.

    label_check.py --names BG.pickle ... --tiles TILE ... [--lev LEV3456R.DAT]
                   [--base-tiles TILE ... [--base-lev LEV3456R.DAT]]
                   [--before-tiles TILE ... [--before-lev LEV3456R.DAT]] [--bays all] [--json]
    label_check.py --scan --tiles TILE ... [--lev LEV3456R.DAT]

BG.pickle is the bg_osm extract of a built country: its outline and its named shapes. Three
checks run, each with its own PASS or FAIL line:

label_letters: with background names from OSM, a label inside an outline that is not a road's
was written by the background step from one of those shapes, unless the base card has the same
label at the same point (--base-tiles, --base-lev: the card's own, left where no record was
redrawn) or the build's own earlier step wrote it (--before-tiles, --before-lev: a generate
build's files before the background step, with its sea names). A label passes when a shape at
its place has a name that reads as the label, letter for letter, once spelt the way the card
spells (spelling()). A Danish card that drew VGGEN for Væggen fails here. A label with no such
shape is listed with the name it was most likely drawn for: a shape at its place whose name
has the same plain letters. A bay's name may lie as far off its shape as the build moves one.

label_places: every city and town of the extract that a level names (bg_osm.owed) has its place
label there, at its node. A place may go without one only beside a bigger place whose text
would meet its own; it is counted and listed, and passes.

label_forms: the type word, the flags and the text offset word of every label the build wrote
(not the base card's own) are ones the stock card of that format has on that level
(label_forms.json). --scan prints that table for stock files.

label_airports: every airport of the extract with an IATA code (or another within AIRFIELD_KM of
it, the same field) has its name and its icon, at its
point, on the near band of each level that names airports (levels 1 to 3 on the stock cards).
One that is not on a level's wide band is counted, and passes: stock has 64% of its level-2
airport names there.

label_sea: the sea's name as the stock cards have it. No name stands nearer to land than stock's
nearest (SEA_CLEAR, in parcel units, land being what the record's own sea polygons leave), and a
level has no more names for each parcel with water than stock (SEA_MOST). The base card's own
names are left out.

label_bays: every bay, fjord and strait of the extract that a level names (bg_osm.BAY_KM; with
--bays all, as the build's [build] background_bays, every named one on levels 1 and 2) has its
name on that level, under the bay code or the sea's. One with no water wide enough for a name,
or whose place another name has, or that the base card names in a
parcel beside it, is counted and passes; one off the files read is left out. An
extract made before bays were read fails. With --bays all a named bay is on the wide band of
levels 1 and 2 as well, unless none of its names is far enough off land for that band or
another name of that band stands beside each.

Exit status: 0 when all six pass, 1 otherwise.
"""
import argparse
import collections
import json
import os
import pickle
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bg_osm
import clarion_format
from tile_scan import TileScan

# How far a label may lie from the box of its shape, in degrees: a label sits on its shape, to
# the level's unit (a level-5 parcel is 8 degrees over 2048 units).
MARGIN = {1: 0.002, 2: 0.002, 3: 0.003, 4: 0.005, 5: 0.02}
AIRPORT = 'p_airport'
# Stock QY8 (2017 European card), sea names (code 0x89). Nearest to land in parcel units: 42 and
# 44 on the near band of levels 1 to 3, 88 and 96 on the wider band, 117 on level 4; level 5's
# nearest are on land by its own coarse outline, so it has no limit. Names for each parcel with
# water: the grid of levels 1 and 2 is 0.70 by 0.64 parcels at its tightest (2.23 a parcel, a
# quarter on the wider band), level 3's 0.96 by 0.64 (1.63); level 4 has 156 names in 528
# parcels with water, level 5 has 20 in 112.
SEA_LABEL = 0x89
SEA_CLEAR = {1: (40, 85), 2: (40, 85), 3: (40, 85), 4: (115,), 5: (0,)}
SEA_MOST = {1: (2.23, 0.56), 2: (2.23, 0.56), 3: (1.63, 0.41), 4: (0.30,), 5: (0.18,)}
AIRPORT_ICONS = (0x26,)
AIRFIELD_KM = 3     # OSM maps one field twice (Aalborg and its air station); the card names one


def spelling(name, codec='latin-1', slots=()):
    """A name as a label of the card may spell it, text not bytes.

    A UTF-8 card (QY8) keeps every letter in upper case. On a Latin-1 card (QY7) only these
    differences from the upper-case name pass, each one the factory's own:
    - a Latin-1 letter stays as it is. The 2014 card's labels have Æ, Ø, Å, Ä, Ö, É and Á
      (SÆRSLEV, RØDBYHAVN, JYVÄSKYLÄ, VUOHPPEJÁVRI);
    - ß is SS: no factory name has ß, Germany's streets are STRASSE;
    - a letter Latin-1 lacks takes the factory's spelling (clarion_format.NAME_FOLD: GYÔR, LODZ),
      or else loses its mark (GDANSK, KOSICE, CUNOJOHKA);
    - Ŋ, Ŧ and Ħ, which have no mark to lose, are N, T and H (clarion_format.PLAIN). The card
      has no label with them, so this one is ours;
    - what is no Latin letter, digit or ASCII sign is left out: the card's font has nothing for it.
    slots: the bytes [build] map_letters gives to its letters, which stay."""
    if codec == 'utf-8':
        return name.upper().strip()
    out = []
    for c in clarion_format.slot_letters(name.upper().replace('\u00df', 'SS')):
        if c in slots or '\xc0' <= c <= '\xff' and c != '\xd7':
            out.append(c)
            continue
        c = (clarion_format.NAME_FOLD.get(c) or clarion_format.PLAIN.get(c) or unicodedata.normalize('NFKD', c)).upper()
        out += [x for x in c if ' ' <= x < '\x7f' or '\xc0' <= x <= '\xff' and x != '\xd7']
    return ''.join(out).strip()


def plain(text):
    """The ASCII letters and digits of a text alone: what a label that lost letters still has."""
    return ''.join(c for c in unicodedata.normalize('NFKD', text.upper()) if c.isascii() and c.isalnum())


def card_labels(path, lev=False):
    """(format, labels, parcels, icons, seas) of a tile's or the coarse file's background
    records: the labels as (level, lon, lat, text bytes, type, flags, offset word or None), road
    labels left out, bg_osm.parcel_key of every record, the icon points as (level, lon, lat,
    type), and seas: parcel_key -> (sea polygons or None, [(x, y, type, lon, lat, text)] of
    its sea names)."""
    with TileScan(path) as t:
        fmt = t.fmt
    with open(path, 'rb') as f:
        d = f.read()
    out, parcels, icons, seas = [], set(), [], {}
    for level, (lon0, lat0, w, h), rec, _store in bg_osm.read_file(d, lev, fmt)[0]:
        key = bg_osm.parcel_key(level, lon0, lat0)
        parcels.add(key)
        named = []
        for typ, flags, x, y, off, text in bg_osm.record_labels(rec):
            x &= bg_osm.X_BITS
            out.append((level, lon0 + x / bg_osm.UNITS * w, lat0 + y / bg_osm.UNITS * h, text, typ, flags, off))
            if typ & 0xff == SEA_LABEL:
                named.append((x, y, typ, *out[-1][1:4]))
        if level in SEA_CLEAR:
            seas[key] = (bg_osm.record_sea(rec), named)
        for typ, x, y in bg_osm.record_icons(rec):
            if typ & 0xff in AIRPORT_ICONS:
                icons.append((level, lon0 + x / bg_osm.UNITS * w, lat0 + y / bg_osm.UNITS * h, typ))
    return fmt, out, parcels, icons, seas


class Names:
    """The named shapes of the extracts the background step drew labels from."""

    def __init__(self, paths, codec, slots=()):
        import numpy
        import shapely
        self.outlines, self.names, boxes = [], [], []
        self.places = []        # (kind, name, lon, lat, place_size) of the cities and towns
        self.airports = []      # (name, lon, lat) of the airports with an IATA code
        self.bays = []          # (name, shape) of the bays, fjords and straits
        self.no_bays = []       # the extracts made before bays were read
        kinds = {k for r in bg_osm.LABELS for k in r[0]}
        for p in paths:
            with open(p, 'rb') as f:
                d = pickle.load(f)
            if 'bays' not in d:
                self.no_bays.append(p)
            self.bays += [(it[2], shapely.from_wkb(it[1])) for it in d['items'] if it[0] == 'bay' and len(it) > 2 and it[2]]
            g = shapely.from_wkb(d['inside'])
            shapely.prepare(g)
            self.outlines.append(g)
            named = [(it[1], it[2]) for it in d['items'] if len(it) > 2 and it[2] and it[0] in kinds]
            for it in d['items']:
                if it[0] in ('city', 'town') and len(it) > 2 and it[2]:
                    pt = shapely.from_wkb(it[1])
                    self.places.append((it[0], it[2], pt.x, pt.y, it[3] if len(it) > 3 else {}))
                if it[0] == AIRPORT and len(it) > 2 and it[2]:
                    pt = shapely.from_wkb(it[1])
                    self.airports.append((it[2], pt.x, pt.y))
            del d
            boxes.append(shapely.bounds(shapely.from_wkb([b for b, _ in named])).reshape(-1, 4))
            self.names += [n for _, n in named]
        b = numpy.concatenate(boxes) if boxes else numpy.zeros((0, 4))
        self.tree = shapely.STRtree(shapely.box(b[:, 0], b[:, 1], b[:, 2], b[:, 3])) if len(b) else None
        self.spelt = {n: spelling(n, codec, slots) for n in set(self.names)}

    def inside(self, lons, lats):
        import numpy
        import shapely
        got = numpy.zeros(len(lons), bool)
        for g in self.outlines:
            got |= shapely.contains_xy(g, lons, lats)
        return got

    def at(self, lon, lat, margin):
        """The names of the shapes whose box holds the point, to the margin."""
        import shapely
        if self.tree is None:
            return set()
        return {self.names[int(i)] for i in self.tree.query(shapely.box(lon - margin, lat - margin, lon + margin, lat + margin))}


def bay_reach(level):
    """How far off its bay's shape the build may put the name, in degrees (bg_osm.BAY_NUDGE)."""
    return MARGIN[level] + (max(bg_osm.BAY_NUDGE) + 5) * bg_osm.PARCEL[level][0] / bg_osm.UNITS


def check(labels, names, codec, base=()):
    """(counts, [(level, lon, lat, label, the name it was drawn for or None)]) of the labels
    inside the outlines that no shape at their place is named for. base: the base card's labels."""
    import numpy
    st, bad = collections.Counter(labels=len(labels)), []
    if not labels:
        return st, bad
    inside = names.inside(numpy.array([l[1] for l in labels]), numpy.array([l[2] for l in labels]))
    base = {b[:4] for b in base}
    bays = {name for name, _g in names.bays}
    for (level, lon, lat, raw, *form), ours in zip(labels, inside):
        if not ours:
            st['outside the built countries'] += 1
            continue
        if (level, lon, lat, raw) in base:
            st['the base card\'s own'] += 1
            continue
        st['drawn from OSM'] += 1
        text = raw.decode(codec, 'replace')
        near = names.at(lon, lat, MARGIN[level])
        if any(names.spelt[n] == text for n in near):
            st['spelt as their name'] += 1
            continue
        if form and form[0] & 0xff in (bg_osm.BAY_LABEL, SEA_LABEL) and level in bg_osm.BAY_KM and any(
                names.spelt[n] == text for n in bays & names.at(lon, lat, bay_reach(level))):
            st['spelt as their name'] += 1
            continue
        lost = sorted(n for n in near if plain(n) == plain(text) or plain(names.spelt[n]) == plain(text))
        st['letters lost or changed' if lost else 'no shape of that name there'] += 1
        bad.append((level, lon, lat, text, lost[0] if lost else None))
    return st, bad


def check_places(labels, parcels, names, codec, levels, slots=(), base=()):
    """(counts, missing, gave way) of the cities and towns inside the outlines that a level owes
    a place label and has none for (the base card's own label of that name in the place's parcel,
    of any kind, names it too: the build does not write a text twice): [(level, kind, name, lon, lat, people, why)]; for one that
    gave way, why names the bigger place. parcels: the parcel_key of every background record
    read; levels: the levels the files given hold."""
    import numpy
    st, bad, gave = collections.Counter(), [], []
    here = names.inside(numpy.array([p[2] for p in names.places]), numpy.array([p[3] for p in names.places]))
    places = sorted((p for p, ours in zip(names.places, here) if ours), key=lambda p: bg_osm.place_order(p[0], p[1], p[4]))
    at = collections.defaultdict(list)
    for level, lon, lat, raw, typ, *_ in labels:
        if typ & 0xff == bg_osm.PLACE_LABEL:
            at[level, raw.decode(codec, 'replace')].append((lon, lat))
    on_card = {l[:4] for l in labels}
    own = {(bg_osm.parcel_key(b[0], b[1], b[2]), b[3].decode(codec, 'replace')) for b in base if b[:4] in on_card}
    for level in sorted(levels):
        w, h = bg_osm.PARCEL[level]
        wide, high = bg_osm.CHAR_W * w / bg_osm.UNITS, bg_osm.CHAR_H * h / bg_osm.UNITS
        named = []      # (lon, lat, letters, name) of the bigger places that have their label
        for kind, name, lon, lat, size in places:
            if not bg_osm.owed(level, kind, size):
                continue
            st['owed'] += 1
            text = spelling(name, codec, slots)
            if any(abs(x - lon) <= MARGIN[level] and abs(y - lat) <= MARGIN[level] for x, y in at.get((level, text), ())):
                named.append((lon, lat, len(text), name))
                st['named'] += 1
                continue
            if (bg_osm.parcel_key(level, lon, lat), text) in own:
                st['named by the base card\'s label'] += 1
                continue
            people = size.get('population')
            if bg_osm.parcel_key(level, lon, lat) not in parcels:
                bad.append((level, kind, name, lon, lat, people, 'no background record read there'))
                continue
            # wherever either text starts, the two would meet
            reach = wide * bg_osm.stretch(lat)
            beside = next((big for x, y, n, big in named if abs(x - lon) < max(n, len(text)) * reach and abs(y - lat) < high), None)
            if beside is not None:
                st['gave way to a bigger place'] += 1
                gave.append((level, kind, name, lon, lat, people, beside))
                continue
            bad.append((level, kind, name, lon, lat, people, 'no label'))
    st['missing'] = len(bad)
    return st, bad, gave


def check_sea(seas, base=()):
    """(counts, [what is wrong]) of the sea names against SEA_CLEAR and SEA_MOST. seas: as
    card_labels gives them; base: the base card's labels."""
    import math
    import numpy
    import shapely
    from shapely.geometry import Polygon, box
    st, bad = collections.Counter(), []
    base = {b[:4] for b in base}
    rect = box(0, 0, bg_osm.UNITS - 1, bg_osm.UNITS - 1)
    for level in sorted({k[0] for k in seas}):
        lands, wet, names = [], 0, []
        for (lv, col, row), (rings, named) in seas.items():
            if lv != level:
                continue
            land = rect
            if rings:
                wet += 1
                ps = [Polygon(r) for r in rings if len(r) >= 4]
                sea = shapely.union_all([p if p.is_valid else p.buffer(0) for p in ps])
                # the buffer closes the hairlines between a record's sea polygons
                land = rect.difference(sea.buffer(1.5)) if sea.area < rect.area - 1 else None
            if land is not None and not land.is_empty:
                lands.append(shapely.affinity.translate(land, col * bg_osm.UNITS, row * bg_osm.UNITS))
            names += [(col * bg_osm.UNITS + x, row * bg_osm.UNITS + y, typ, lon, lat, text) for x, y, typ, lon, lat, text in named
                      if (level, lon, lat, text) not in base]
        if not names:
            continue
        near, far = bg_osm.LABEL_BANDS[level]
        dist = numpy.full(len(names), numpy.inf)
        if lands:
            tree = shapely.STRtree(lands)
            pts = shapely.points([(x, y) for x, y, *_ in names])
            dist = shapely.distance(pts, numpy.array(lands)[tree.nearest(pts)])
        for i, band in enumerate(b for b in (near, far) if b is not None):
            mine = [(d, n) for d, n in zip(dist, names) if n[2] & 0xff00 == band]
            st['level %d names' % level] += len(mine)
            close = sorted((float(d), n) for d, n in mine if d < SEA_CLEAR[level][i])
            most = math.ceil(SEA_MOST[level][i] * wet)
            if close:
                d, (_x, _y, typ, lon, lat, text) = close[0]
                bad.append('level %d: %d names of type %04x under %d units from land, the nearest %s at %.4f,%.4f (%d units)' % (
                    level, len(close), typ, SEA_CLEAR[level][i], text.decode('utf-8', 'replace'), lat, lon, d))
            if len(mine) > most:
                bad.append('level %d: %d names on band %04x in %d parcels with water, stock has %d at the most' % (level, len(mine), band, wet, most))
        st['level %d parcels with water' % level] = wet
    st['wrong'] = len(bad)
    return st, bad


def check_bays(labels, parcels, seas, names, codec, levels, every=False, slots=(), base=()):
    """(counts, missing, gave way) of the bays a level owes a name: missing [(level, name, lon,
    lat, why)], gave way [(level, name, the label that has its place)]. every: --bays all."""
    import math
    import shapely
    from shapely.geometry import Point, Polygon, box
    st, bad, gave = collections.Counter(), [], []
    codes = (bg_osm.BAY_LABEL, SEA_LABEL)
    bay_texts = {spelling(name, codec, slots) for name, _g in names.bays}
    rect = box(0, 0, bg_osm.UNITS - 1, bg_osm.UNITS - 1)
    at, others = collections.defaultdict(list), collections.defaultdict(list)
    for level, lon, lat, raw, typ, *_ in labels:
        text = raw.decode(codec, 'replace')
        if typ & 0xff in codes:
            at[level, text].append((lon, lat, typ))
        if typ & 0xff != SEA_LABEL or text in bay_texts:      # the sea's own name gives way to a bay's
            others[bg_osm.parcel_key(level, lon, lat)].append((lon, lat, text, typ))
    on_card = {l[:4] for l in labels}
    own = {(*bg_osm.parcel_key(b[0], b[1], b[2]), b[3].decode(codec, 'replace'))
           for b in base if b[4] & 0xff in codes and b[:4] in on_card}
    lands = {}

    def land(key):
        """A record's land in units from mesh 0, as check_sea reads it; None where no record was read."""
        if key not in lands:
            ps = [Polygon(r) for r in seas.get(key, (None, ()))[0] or () if len(r) >= 4]
            sea = shapely.union_all([q if q.is_valid else q.buffer(0) for q in ps])
            lands[key] = shapely.affinity.translate(rect.difference(sea.buffer(1.5)), key[1] * bg_osm.UNITS, key[2] * bg_osm.UNITS) if key in parcels else None
        return lands[key]

    def room(level, px, py, nudge, clear=bg_osm.BAY_CLEAR):
        """Whether a name fits at a spot, or with nudge at one the build may move it to."""
        for qx, qy in bg_osm.bay_spots(px, py, nudge):
            col, r = math.floor(qx / bg_osm.UNITS), math.floor(qy / bg_osm.UNITS)
            around = [land((level, col + i, r + j)) for i in (-1, 0, 1) for j in (-1, 0, 1)]
            # a record that is all sea has no land to keep off
            if around[4] is not None and all(g is None or g.is_empty or g.distance(Point(qx, qy)) >= clear for g in around):
                return True
        return False

    lengths = bg_osm.whole_lengths([(g, name) for name, g in names.bays])
    twins = bg_osm.bay_areas(lengths)
    for level in sorted(set(levels) & set(bg_osm.BAY_KM)):
        w, h = bg_osm.PARCEL[level]
        reach = max(bg_osm.BAY_NUDGE) + 5
        for g, name, km in lengths:
            if not (every and level in bg_osm.BAY_ALL) and bg_osm.bay_km(g, km) < bg_osm.BAY_KM[level]:
                continue
            spots = bg_osm.bay_points(level, g, False)[0]
            if not spots or bg_osm.bay_twice(g, name, twins):
                continue
            lon, lat, _wide = spots[0]
            key = bg_osm.parcel_key(level, lon, lat)
            if key not in parcels:
                st['off the files read'] += 1
                continue
            st['owed'] += 1
            text = spelling(name, codec, slots)
            x0, y0, x1, y1 = g.bounds
            mx, my = MARGIN[level] + reach * w / bg_osm.UNITS, MARGIN[level] + reach * h / bg_osm.UNITS
            wide = bg_osm.CHAR_W * bg_osm.stretch(lat) * w / bg_osm.UNITS
            high = bg_osm.CHAR_H * h / bg_osm.UNITS

            def beside(x, y, band=0xffff):
                """Another name of the band whose text would meet this one's there, wherever either starts."""
                k = bg_osm.parcel_key(level, x, y)
                return next((t for i in (-1, 0, 1) for j in (-1, 0, 1) for ox, oy, t, typ in others.get((level, k[1] + i, k[2] + j), ())
                             if (t != text or typ & 0xff not in codes) and typ & band and abs(ox - x) < max(len(t), len(text)) * wide + mx and abs(oy - y) < high + my), None)

            mine = [(x, y, typ) for x, y, typ in at.get((level, text), ()) if x0 - mx <= x <= x1 + mx and y0 - my <= y <= y1 + my]
            if mine:
                st['named'] += 1
                far = bg_osm.LABEL_BANDS[level][1]
                if every and level in bg_osm.BAY_ALL and far is not None:
                    if any(typ & far for _x, _y, typ in mine):
                        st['on the wide band'] += 1
                    elif any(room(level, (x + 924) / w * bg_osm.UNITS, y / h * bg_osm.UNITS, False, bg_osm.BAY_CLEAR_WIDE)
                             and beside(x, y, far) is None for x, y, _typ in mine):
                        bad.append((level, name, lon, lat, 'room on the wide band and no name there'))
                    else:
                        st['near band alone'] += 1
                continue
            # the build leaves a name the base card has in a parcel beside it (bg_osm.place_labels)
            if any((level, key[1] + i, key[2] + j, text) in own for i in (-1, 0, 1) for j in (-1, 0, 1)):
                st['named by the base card\'s label'] += 1
                continue
            if not any(room(level, (x + 924) / w * bg_osm.UNITS, y / h * bg_osm.UNITS, True) for x, y, _ in spots):
                st['no water wide enough'] += 1
                continue
            other = beside(lon, lat)
            if other is not None:
                st['gave way'] += 1
                gave.append((level, name, other))
                continue
            bad.append((level, name, lon, lat, 'no name'))
    st['missing'] = len(bad)
    return st, bad, gave


def check_airports(labels, icons, parcels, names, codec, levels, slots=()):
    """(counts, missing) of the airports inside the outlines against the levels that name them:
    [(level, name, lon, lat, why)]. levels: the levels the files given hold."""
    import math
    import numpy
    st, bad = collections.Counter(), []
    row = next(r for r in bg_osm.LABELS if AIRPORT in r[0])
    here = names.inside(numpy.array([a[1] for a in names.airports]), numpy.array([a[2] for a in names.airports])) if names.airports else []
    at, marks = collections.defaultdict(list), collections.defaultdict(list)
    for level, lon, lat, raw, typ, *_ in labels:
        if typ & 0xff == row[1]:
            at[level, raw.decode(codec, 'replace')].append((lon, lat, typ))
    for level, lon, lat, typ in icons:
        if typ & 0xff == row[6]:
            marks[level].append((lon, lat, typ))
    def km(a, b):
        return 111.2 * math.hypot((a[1] - b[1]) * math.cos(math.radians(a[2])), a[2] - b[2])

    def drawn(level, a, what):
        _name, lon, lat = a
        m = MARGIN[level]
        return [t for x, y, t in what if abs(x - lon) <= m and abs(y - lat) <= m and t & bg_osm.LABEL_BANDS[level][0]]

    for level in sorted(set(levels) & set(row[4])):
        near, far = bg_osm.LABEL_BANDS[level]
        m = MARGIN[level]
        for (name, lon, lat), ours in zip(names.airports, here):
            if not ours:
                continue
            st['owed'] += 1
            text = spelling(name, codec, slots)
            got = [t for x, y, t in at.get((level, text), ()) if abs(x - lon) <= m and abs(y - lat) <= m]
            icon = [t for x, y, t in marks[level] if abs(x - lon) <= m and abs(y - lat) <= m]
            if bg_osm.parcel_key(level, lon, lat) not in parcels:
                bad.append((level, name, lon, lat, 'no background record read there'))
            elif not got and any(a != (name, lon, lat) and km(a, (name, lon, lat)) <= AIRFIELD_KM
                                 and drawn(level, a, at.get((level, spelling(a[0], codec, slots)), ()))
                                 and drawn(level, a, marks[level]) for a in names.airports):
                st['named by the airfield\'s other name'] += 1
            elif not any(t & near for t in got):
                bad.append((level, name, lon, lat, 'no name'))
            elif not any(t & near for t in icon):
                bad.append((level, name, lon, lat, 'no icon'))
            else:
                st['named'] += 1
                wide = far is not None and AIRPORT not in bg_osm.QY8_NEAR_ONLY_AT.get(level, ())
                st['on the near band alone'] += wide and not any(t & far for t in got)
    st['missing'] = len(bad)
    return st, bad


FORMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'label_forms.json')


def stock_forms(fmt_name, path=FORMS):
    """{level: (set of (type, flags), set of offset words)} of a format's stock card, or None
    where no stock card of the format was scanned."""
    with open(path) as f:
        table = json.load(f).get(fmt_name)
    if table is None:
        return None
    return {int(level): ({tuple(int(v, 16) for v in form.split(':')) for form in t['forms']}, {int(v, 16) for v in t['offsets']})
            for level, t in table['levels'].items()}


def scan_forms(labels):
    """The label_forms.json table of one format's labels: per level the type and flags pairs and
    the offset words, as sorted hex."""
    forms, offsets = collections.defaultdict(set), collections.defaultdict(set)
    for level, _lon, _lat, _raw, typ, flags, off in labels:
        forms[level].add('%04x:%04x' % (typ, flags))
        if off is not None:
            offsets[level].add('%04x' % off)
    return {str(level): dict(forms=sorted(forms[level]), offsets=sorted(offsets[level])) for level in sorted(forms)}


def check_forms(labels, stock, base=()):
    """(counts, {(level, what): (how many, an example label)}) of the labels, the base card's own
    left out, whose type and flags or whose offset word the stock card never has on that level."""
    st, bad = collections.Counter(), {}
    base = {b[:4] for b in base}
    for level, lon, lat, raw, typ, flags, off in labels:
        if (level, lon, lat, raw) in base:
            continue
        st['labels'] += 1
        forms, offsets = stock.get(level, (set(), set()))
        what = []
        if (typ, flags) not in forms:
            what.append('type %04x flags %04x' % (typ, flags))
        if (off is None) != (not flags & 0x4000) or (off is not None and off not in offsets):
            what.append('offset word %s' % ('none' if off is None else '%04x' % off))
        for w in what:
            n, example = bad.get((level, w), (0, (lon, lat, raw)))
            bad[level, w] = (n + 1, example)
        st['in a form stock never has'] += bool(what)
    return st, bad


def counts(st):
    return ' '.join('%s=%d' % (k.replace(' ', '_').replace("'", ''), v) for k, v in st.items())


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--names', nargs='+', help='the bg_osm extract of each built country')
    ap.add_argument('--tiles', nargs='*', default=[])
    ap.add_argument('--lev')
    ap.add_argument('--base-tiles', nargs='*', default=[], help='the base card\'s tiles of the same cells')
    ap.add_argument('--base-lev')
    ap.add_argument('--before-tiles', nargs='*', default=[], help='the build\'s tiles before its background step')
    ap.add_argument('--before-lev')
    ap.add_argument('--bays', choices=['all'], help='the build\'s [build] background_bays')
    ap.add_argument('--scan', action='store_true', help='print the label_forms.json table of stock files')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    labels, base, before, parcels, levels, fmt, icons, seas = [], [], [], set(), set(), None, [], {}
    for path, lev in [(p, False) for p in args.tiles] + [(args.lev, True)] * bool(args.lev):
        fmt, got, cells, marks, water = card_labels(path, lev)
        labels += got
        icons += marks
        seas.update(water)
        parcels |= cells
        levels |= {3, 4, 5} if lev else {1, 2}
    if fmt is None:
        ap.error('no tile and no --lev')
    if args.scan:
        print(json.dumps({fmt.name: dict(levels=scan_forms(labels))}, indent=1))
        return 0
    if not args.names:
        ap.error('--names is needed')
    for path, lev in [(p, False) for p in args.base_tiles] + [(args.base_lev, True)] * bool(args.base_lev):
        base += card_labels(path, lev)[1]
    for path, lev in [(p, False) for p in args.before_tiles] + [(args.before_lev, True)] * bool(args.before_lev):
        before += card_labels(path, lev)[1]
    slots = set(clarion_format.MAP_LETTERS.values())
    names = Names(args.names, fmt.codec, slots)
    st, bad = check(labels, names, fmt.codec, base + before)
    ok = not bad
    print('[%s] label_letters  %s' % ('PASS' if ok else 'FAIL', counts(st)))
    lost = [b for b in bad if b[4]]
    for level, lon, lat, text, name in lost[:30]:
        print('    level %d %.4f,%.4f: %s drawn for %s (want %s)' % (level, lat, lon, text, name, spelling(name, fmt.codec, slots)))
    if len(lost) > 30:
        print('    ... and %d more with letters lost or changed' % (len(lost) - 30))
    rest = [b for b in bad if not b[4]]
    for level, lon, lat, text, _ in rest[:30]:
        print('    level %d %.4f,%.4f: %s has no shape of that name there' % (level, lat, lon, text))
    if len(rest) > 30:
        print('    ... and %d more with no shape of that name' % (len(rest) - 30))
    pst, missing, gave = check_places(labels, parcels, names, fmt.codec, levels, slots, base)
    print('[%s] label_places   %s' % ('FAIL' if missing else 'PASS', counts(pst)))
    for level, kind, name, _lon, _lat, people, beside in gave[:40]:
        print('    level %d: %s %s (%s people) gave way to %s' % (level, kind, name, people if people is not None else 'no count of', beside))
    if len(gave) > 40:
        print('    ... and %d more gave way' % (len(gave) - 40))
    for level, kind, name, lon, lat, people, why in missing[:60]:
        print('    level %d %.4f,%.4f: %s %s (%s people): %s' % (level, lat, lon, kind, name, people if people is not None else 'no count of', why))
    if len(missing) > 60:
        print('    ... and %d more' % (len(missing) - 60))
    stock = stock_forms(fmt.name)
    if stock is None:
        fst, odd = collections.Counter(), {(0, 'no stock card of format %s in label_forms.json' % fmt.name): (len(labels), (0.0, 0.0, b''))}
    else:
        fst, odd = check_forms(labels, stock, base)
    print('[%s] label_forms    %s' % ('FAIL' if odd else 'PASS', counts(fst)))
    for (level, what), (n, (lon, lat, raw)) in sorted(odd.items()):
        print('    level %d: %s on %d labels, such as %s at %.4f,%.4f' % (level, what, n, raw.decode(fmt.codec, 'replace'), lat, lon))
    ast, lacking = check_airports(labels, icons, parcels, names, fmt.codec, levels, slots)
    print('[%s] label_airports %s' % ('FAIL' if lacking else 'PASS', counts(ast)))
    for level, name, lon, lat, why in lacking[:60]:
        print('    level %d %.4f,%.4f: %s: %s' % (level, lat, lon, name, why))
    if len(lacking) > 60:
        print('    ... and %d more' % (len(lacking) - 60))
    sst, wrong = check_sea(seas, base)
    print('[%s] label_sea      %s' % ('FAIL' if wrong else 'PASS', counts(sst)))
    for line in wrong:
        print('    ' + line)
    bst, unnamed, yielded = check_bays(labels, parcels, seas, names, fmt.codec, levels, args.bays == 'all', slots, base)
    print('[%s] label_bays     %s' % ('FAIL' if unnamed or names.no_bays else 'PASS', counts(bst)))
    for path in names.no_bays:
        print('    %s was made before bays were read: run from the background step' % path)
    for level, name, beside in yielded[:40]:
        print('    level %d: %s gave way to %s' % (level, name, beside))
    if len(yielded) > 40:
        print('    ... and %d more gave way' % (len(yielded) - 40))
    for level, name, lon, lat, why in unnamed[:60]:
        print('    level %d %.4f,%.4f: %s: %s' % (level, lat, lon, name, why))
    if len(unnamed) > 60:
        print('    ... and %d more' % (len(unnamed) - 60))
    ok = ok and not missing and not odd and not lacking and not wrong and not unnamed and not names.no_bays
    if args.json:
        print(json.dumps(dict(passed=ok, counts=st, bad=bad[:1000], places=pst, missing=missing[:1000], gave_way=gave[:1000], forms=fst,
                              odd=[[level, what, n] for (level, what), (n, _) in sorted(odd.items())], airports=ast, airports_missing=lacking[:1000], sea=sst, sea_wrong=wrong,
                              bays=bst, bays_missing=unnamed[:1000], bays_gave_way=yielded[:1000]),
                         ensure_ascii=False))
    return 0 if ok else 1


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    sys.exit(main(sys.argv[1:]))
