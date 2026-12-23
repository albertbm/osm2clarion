#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Hold the place, water and POI labels a build drew from OSM against the names they came from.

    label_check.py --names BG.pickle ... --tiles TILE ... [--lev LEV3456R.DAT]
                   [--base-tiles TILE ... [--base-lev LEV3456R.DAT]] [--json]

BG.pickle is the bg_osm extract of a built country: its outline and its named shapes. With
background names from OSM, a label inside an outline that is not a road's was written by the
background step from one of those shapes, unless the base card has the same label at the same
point (--base-tiles, --base-lev: the card's own, left where no record was redrawn). A label
passes when a shape at its place has a name that reads as the label, letter for letter, once
spelt the way the card spells (spelling()). A Danish card that drew VGGEN for Væggen fails here.

A label with no such shape is listed with the name it was most likely drawn for: a shape at
its place whose name has the same plain letters.

Exit status: 0 when every label has its name, 1 otherwise.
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
    """[(level, lon, lat, text bytes)] of the labels of a tile's or the coarse file's background
    records, road labels left out."""
    with TileScan(path) as t:
        fmt = t.fmt
    with open(path, 'rb') as f:
        d = f.read()
    out = []
    for level, (lon0, lat0, w, h), rec, _store in bg_osm.read_file(d, lev, fmt)[0]:
        for x, y, _off, text in bg_osm.card_labels(rec):
            out.append((level, lon0 + x / bg_osm.UNITS * w, lat0 + y / bg_osm.UNITS * h, text))
    return fmt, out


class Names:
    """The named shapes of the extracts the background step drew labels from."""

    def __init__(self, paths, codec, slots=()):
        import numpy
        import shapely
        self.outlines, self.names, boxes = [], [], []
        kinds = {k for r in bg_osm.LABELS for k in r[0]}
        for p in paths:
            with open(p, 'rb') as f:
                d = pickle.load(f)
            g = shapely.from_wkb(d['inside'])
            shapely.prepare(g)
            self.outlines.append(g)
            named = [(it[1], it[2]) for it in d['items'] if len(it) > 2 and it[2] and it[0] in kinds]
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


def check(labels, names, codec, base=()):
    """(counts, [(level, lon, lat, label, the name it was drawn for or None)]) of the labels
    inside the outlines that no shape at their place is named for. base: the base card's labels."""
    import numpy
    st, bad = collections.Counter(labels=len(labels)), []
    if not labels:
        return st, bad
    inside = names.inside(numpy.array([l[1] for l in labels]), numpy.array([l[2] for l in labels]))
    base = set(base)
    for (level, lon, lat, raw), ours in zip(labels, inside):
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
        lost = sorted(n for n in near if plain(n) == plain(text) or plain(names.spelt[n]) == plain(text))
        st['letters lost or changed' if lost else 'no shape of that name there'] += 1
        bad.append((level, lon, lat, text, lost[0] if lost else None))
    return st, bad


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--names', nargs='+', required=True, help='the bg_osm extract of each built country')
    ap.add_argument('--tiles', nargs='*', default=[])
    ap.add_argument('--lev')
    ap.add_argument('--base-tiles', nargs='*', default=[], help='the base card\'s tiles of the same cells')
    ap.add_argument('--base-lev')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    labels, base, fmt = [], [], None
    for path, lev in [(p, False) for p in args.tiles] + [(args.lev, True)] * bool(args.lev):
        fmt, got = card_labels(path, lev)
        labels += got
    if fmt is None:
        ap.error('no tile and no --lev')
    for path, lev in [(p, False) for p in args.base_tiles] + [(args.base_lev, True)] * bool(args.base_lev):
        base += card_labels(path, lev)[1]
    slots = set(clarion_format.MAP_LETTERS.values())
    st, bad = check(labels, Names(args.names, fmt.codec, slots), fmt.codec, base)
    ok = not bad
    print('[%s] label_letters  %s' % ('PASS' if ok else 'FAIL', ' '.join('%s=%d' % (k.replace(' ', '_').replace("'", ''), v) for k, v in st.items())))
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
    if args.json:
        print(json.dumps(dict(passed=ok, counts=st, bad=bad[:1000]), ensure_ascii=False))
    return 0 if ok else 1


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    sys.exit(main(sys.argv[1:]))
