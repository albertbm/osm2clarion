#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Follow every record of a card's X08-02 FRWAY files into the card's road tiles.

An entrance or exit record lists every point of one link, as references (tag, flag, v) to
the x word unit + v of a point in the level-1 0x00fa record its (GLAT, GLON) names. For
each record this reads the card's own tile and checks:

    lands      every word is a point x word of one shape, and they are one link from end to end
    flag       0x40 on the first and last reference, 0x00 between
    order      tags 2 ... 3 where the words ascend, 4 ... 5 where they descend
    kind       the attribute is an entrance's or an exit's

Reads tiles with clarion_tile.read_tile, so it is for our own cards: whole parcels only.

    frway_resolve.py CARD.img [--verbose] [--country N] [--cells B58R050R,...] [--only FRWAY007.DAT ...]

CARD.img may be a folder laid out as the card. With --country N a record must be on a road of
that country. With --cells only the records in those cells are followed: a build of part of
a country keeps the card's own records outside them, on the card's own tiles.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_bg, frway_io, shape_index
from addr_resolve import Card, code_rc, take_country, unpack_cmp


def frway_files(card, only=()):
    out = {}
    for p in sorted(card.files):
        d, n = os.path.split(p)
        if d != 'REFER001' or not n.startswith('FRWAY'): continue
        if only and n.split('.DAT')[0] + '.DAT' not in only: continue
        if n.endswith('.DAT'): out[n] = card.read(p)
        elif n.endswith('.DAT.cmp'): out[n[:-4]] = unpack_cmp(card.read(p), card.read(p[:-4] + '.ind'))
    return out


def resolve(card, f, cells=()):
    """Failures of one record's references; None for a record outside these cells."""
    glat, glon = f.get('glat'), f.get('glon')
    if glat is None or glon is None: return ['no parcel named for its references']
    rc = code_rc(glat, glon)
    if rc is None:
        return None if cells else ['sub-parcel code %04x %04x' % (glat, glon)]
    if cells and not any(yb <= rc[0] // 32 < yb + 8 and xb <= rc[1] // 32 < xb + 8 for yb, xb in cells):
        return None
    tile, recs = card.records(*rc)
    code = clarion_bg.parcel_code(1, *rc)
    if code not in recs: return ['no 0x00fa record %04x %04x' % code]
    plain, bg = recs[code]
    _, unit, shapes = shape_index.shapes_of(plain, bg, card.codec[tile])
    return link_problems(f, unit, shapes, getattr(card, 'country', None))


def link_problems(f, unit, shapes, land=None):
    """Failures of a record against the shapes of its parcel."""
    bad = []
    if f['attr'] not in (frway_io.EXIT, frway_io.ENTRANCE): bad.append('attribute 0x%04x' % f['attr'])
    refs = f['refs']
    if len(refs) < 2: return bad + ['%d references, not a link' % len(refs)]
    ws = [unit + v for _tag, _flag, v in refs]
    s = next((s for s in shapes if s['at'] <= ws[0] < s['at'] + s['length']), None)
    roles = [s['points'].get(w) if s else None for w in ws]
    if s is None or None in roles: return bad + ['a word that is no point x word of the first one\'s shape']
    if land and s.get('country') not in (None, land): bad.append('a road of country %d' % s['country'])
    up = ws == sorted(ws) and len(set(ws)) == len(ws)
    down = ws == sorted(ws, reverse=True) and len(set(ws)) == len(ws)
    tags = [t for t, _f, _v in refs]
    want = [2] * (len(refs) - 1) + [3] if up else [4] * (len(refs) - 1) + [5] if down else None
    if tags != want: bad.append('order does not match the tags')
    if [fl for _t, fl, _v in refs] != [0x40] + [0] * (len(refs) - 2) + [0x40]: bad.append('flags are not 0x40 at the two ends alone')
    lo, hi = min(ws), max(ws)
    start, end = s['points'][lo], s['points'][hi]
    inner = [r for q, r in s['points'].items() if lo < q < hi]
    if end[0] != 'end' or start[0] == 'vertex' or any(r[1] != end[1] for r in inner) or \
            (start[0] == 'start' and start[1] != end[1]):
        bad.append('the references are not one link from end to end')
    return bad


def main(argv):
    if not argv: sys.exit(__doc__)
    card = Card(argv[0], take_country(argv)); verbose = '--verbose' in argv
    cells = []
    if '--cells' in argv:
        i = argv.index('--cells')
        cells = [clarion_bg.tile_cell(c) for c in argv[i + 1].split(',')]
        del argv[i:i + 2]
    only = argv[argv.index('--only') + 1:] if '--only' in argv else ()
    total = ok = 0
    for fn, d in frway_files(card, only).items():
        good = n = kept = 0
        for route, recs in frway_io.Frway(d).routes:
            for f in recs:
                bad = resolve(card, f, cells)
                if bad is None:
                    kept += 1
                    continue
                n += 1; good += not bad
                if bad or verbose:
                    print('  %-5s %-30s %04x %04x' % (route.decode('latin-1'), f['name'].decode('latin-1'), f['lat'], f['lon']))
                    for b in bad[:3]: print('      FAIL ' + b)
        print('%s: %d of %d entrances and exits land on a link of our roads%s'
              % (fn, good, n, '; %d outside the cells not followed' % kept if kept else ''))
        total += n; ok += good
    passed = total and ok == total
    print('all: %d of %d (%s)' % (ok, total, 'PASS' if passed else 'FAIL'))
    return 0 if passed else 1


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    sys.exit(main(sys.argv[1:]))
