#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Take the search files of countries whose roads a build removed off the card.

    stale_search.py CARD.img --listed ISO,ISO --tiles FACTORY_TILE.DAT ... [--dry-run]
    stale_search.py CARD.img --files N,N [--kinds ADDRE,POINT,FRWAY] [--dry-run]

A build that joins countries rebuilds whole cells. A country that shares one of them and is
not built loses its roads there, and its street, crossing, POI and motorway exit files still
point at them. The countries are read from the cells' factory tiles: words 20 to 23 of each
level-1 road record that draws a road and not only a ferry line. For each one not in --listed
its ADDRE, INTER, POINT and FRWAY files in REFER001 are deleted, with their index rows. The area tree and the
postcode files point at no road and stay.

--files is for a North American card, which has one file for each state (ADDRE025 is Hawaii's).
--kinds narrows what goes: an INTER file has no road references and can stay. The CMP.LST
entries go with the files.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drstr_add  # noqa: E402
import fa_encode  # noqa: E402
import fatedit  # noqa: E402
import fatread  # noqa: E402
import icode_io  # noqa: E402
import card_pack  # noqa: E402
from card_pack import ed_read  # noqa: E402
from tile_scan import TileScan  # noqa: E402

KINDS = ('ADDRE', 'INTER', 'POINT', 'FRWAY')


FERRY = 10      # the road class of a ferry line


def lands(words, classes):
    """The ISO numbers a road record's head lists, or none where it draws ferry lines only:
    the sea parcels along a ferry line name the country it sails to."""
    if all(c == FERRY for c in classes):
        return set()
    return {v for v in words[20:22] + (words[22:24] if words[7] not in (11, 0xffff) else ()) if v}


def tile_countries(path):
    """The ISO numbers of the countries with a road in a factory tile (level 1)."""
    out = set()
    with TileScan(path) as t:
        for r in t.records(section=1, level=1):
            if r.sub or not r.is_road_pair: continue
            try:
                p = r.plain()
                if len(p) < 48 or struct.unpack_from('>H', p, 4)[0] != 0x00fa: continue
                shapes = fa_encode.parse_record(p)[2]
            except Exception:       # a record this reader does not walk names no country here
                continue
            out |= lands(struct.unpack_from('>24H', p), [s['cls'] for s in shapes])
    return out


def stale_files(names, ordinals, kinds=KINDS):
    """The REFER001 file names of the search kinds that belong to the ordinals."""
    want = {'%s%03d.DAT' % (k, o + 1) for k in kinds for o in ordinals}
    return sorted(n for n in names if (n[:-4] if n.endswith(('.cmp', '.ind')) else n) in want)


def unlisted(lst, gone):
    """CMP.LST without the entries of deleted .cmp files, the rest as it was; None when none is listed."""
    drop = {b'\\SystemSD\\REFER001\\' + n[:-4].encode('ascii') for n in gone if n.endswith('.cmp')}
    rows = lst.split(b'\0')
    kept = [r for r in rows if r not in drop]
    return b'\0'.join(kept) if len(kept) != len(rows) else None


def main(argv):
    dry = '--dry-run' in argv
    if dry: argv.remove('--dry-run')
    kinds = KINDS
    if '--kinds' in argv:
        i = argv.index('--kinds'); kinds = tuple(argv[i + 1].split(',')); del argv[i:i + 2]
        if set(kinds) - set(KINDS): raise SystemExit('--kinds takes %s' % ', '.join(KINDS))
    numbers, found = None, set()
    if '--files' in argv:
        i = argv.index('--files'); numbers = sorted({int(v) for v in argv[i + 1].split(',')}); del argv[i:i + 2]
    elif '--listed' not in argv or '--tiles' not in argv: raise SystemExit(__doc__)
    else:
        i = argv.index('--listed'); listed = {int(v) for v in argv[i + 1].split(',')}; del argv[i:i + 2]
        i = argv.index('--tiles'); tiles = argv[i + 1:]; del argv[i:]
        found = set().union(*(tile_countries(t) for t in tiles)) - listed
    img, = argv
    with fatread.Fat32(img) as fs:
        try:
            ic = fs.read('/REFER001/ICODE001.DAT')
        except FileNotFoundError:
            ic = card_pack.unwrap(fs.read('/REFER001/ICODE001.DAT.cmp'), fs.read('/REFER001/ICODE001.DAT.ind'))
        names = [p.strip('/').split('/')[1] for p, sz, _, _ in fs.walk()
                 if sz is not None and p.strip('/').startswith('REFER001/')]
    ordinals = {}
    if numbers is not None:
        ordinals = {n - 1: n for n in numbers}
        print('search files of the rebuilt area: %s of %s' % (', '.join(kinds), ', '.join('%03d' % n for n in numbers)))
    else:
        for iso in sorted(found):
            try:
                ordinals[icode_io.iso_ordinal(ic, iso)] = iso
            except KeyError:
                print('country %d is in the cells and has no search files on the card' % iso)
        print('countries sharing the rebuilt cells and not built: %s' % (', '.join(map(str, sorted(ordinals.values()))) or 'none'))
    gone = stale_files(names, ordinals, kinds)
    for n in gone:
        if dry: print('would delete REFER001/%s' % n)
    if gone and not dry:
        ed = fatedit.Editor(img)
        ed.load('REFER001'); ed.load('')
        for n in gone:
            ed.delete('REFER001', n)
            print('deleted REFER001/%s' % n)
        drs = ed_read(ed, '', 'DRSTR001.DAT')
        rec = [r for r in drstr_add.dir_records(drs) if r['name'] == 'REFER001'][0]
        have = {n for n, _, _ in drstr_add.children(drs, rec)}
        rows = {n[:-4] if n.endswith('.cmp') else n for n in gone if not n.endswith('.ind')} & have
        if rows: ed.write('', 'DRSTR001.DAT', drstr_add.remove(drs, 'REFER001', sorted(rows)))
        if numbers is not None:
            lst = unlisted(ed_read(ed, '', 'CMP.LST'), gone)
            if lst is not None: ed.write('', 'CMP.LST', lst)
        ed.close()
    print('%d files of %d %s %s' % (len(gone), len(ordinals), 'countries' if numbers is None else 'areas', 'would go' if dry else 'deleted'))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
