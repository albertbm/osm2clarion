#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""MMAIN001.DAT for a rebuilt database.

MMAIN001.DAT is the 4 KiB master file: the tile header block with the database
bounds at 0x184 and 0x5d0, and a level table at 0x1ac whose counts are the sums
of every tile's level table (plus LEV3456R.DAT's). Everything else is copied
from the card's own MMAIN001.DAT.

    ./make_mmain.py --profile iceland CARD_MMAIN001.DAT OUT.DAT TILE.DAT... [--lev LEV3456R.DAT]
    --bounds latmax,latmin,lonmin,lonmax   overrides the profile's
    --house-count N   sets section 5 level 0 (HOUSE001 file count) to N
    --map-year YY   the year in this file's DATA VERSION stamp. A 2011 QY7 unit builds the
                    "Map Version" line of Information > Navigation Version from it and nothing
                    else: stamp year 11 reads "11-12YEAR", 26 reads "26-27YEAR" (measured).
"""
import struct, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_profile
from clarion_tile import walk


STAMP = 'DATA VERSION '.encode('utf-16-be')


def map_year(d, year):
    """d with the year of its DATA VERSION stamp (YY/MM/DD/NN, UTF-16BE) set to `year`."""
    if not 0 <= year <= 98: raise SystemExit('--map-year wants 0..98, not %r' % year)
    at = bytes(d).find(STAMP)
    if at < 0: raise SystemExit('MMAIN001.DAT carries no DATA VERSION stamp')
    at += len(STAMP)
    old = bytes(d[at:at + 6]).decode('utf-16-be')
    if not (old[:2].isdigit() and old[2] == '/'): raise SystemExit('unexpected DATA VERSION %r' % old)
    d = bytearray(d); d[at:at + 4] = ('%02d' % year).encode('utf-16-be')
    print('DATA VERSION year %s -> %02d' % (old[:2], year))
    return d


def main():
    argv = sys.argv[1:]
    BOUNDS = clarion_profile.take_arg(argv).bounds
    lev = None
    if '--lev' in argv:
        i = argv.index('--lev'); lev = argv[i + 1]; del argv[i:i + 2]
    if '--bounds' in argv:
        i = argv.index('--bounds'); BOUNDS = tuple(int(v) for v in argv[i + 1].split(',')); del argv[i:i + 2]
    house_count: int | None = None
    if '--house-count' in argv:
        i = argv.index('--house-count'); house_count = int(argv[i + 1]); del argv[i:i + 2]
    year = None
    if '--map-year' in argv:
        i = argv.index('--map-year'); year = int(argv[i + 1]); del argv[i:i + 2]
    args = argv
    src, dest, tiles = args[0], args[1], args[2:]
    d = bytearray(open(src, 'rb').read())

    totals = {}   # (section, level) -> (type, count)
    for fn in tiles + ([lev] if lev else []):
        h = open(fn, 'rb').read(0x400)
        for sid, ents in walk(h, 0x1ac, 4)[0]:
            for e in ents:
                level, typ, cnt = e[0], e[1], struct.unpack('>H', e[2:])[0]
                t, c = totals.get((sid, level), (typ, 0))
                totals[(sid, level)] = (typ, c + cnt)

    card, end = walk(d, 0x1ac, 4)
    out = struct.pack('>H', len(card))
    for sid, ents in card:
        out += bytes([sid, len(ents)])
        for e in ents:
            level, typ = e[0], e[1]
            if sid == 5 and level == 0 and house_count is not None:
                cnt = house_count
            elif not any(k[0] == sid for k in totals):   # section absent from our files: leave the card's value
                cnt = struct.unpack('>H', e[2:])[0]
            else:
                _, cnt = totals.get((sid, level), (typ, 0))
            out += struct.pack('>BBH', level, typ, cnt)
            print(f'section {sid} level {level} type {typ:#x}: {struct.unpack(">H", e[2:])[0]} -> {cnt}')
    d[0x1ac:0x1ac + len(out)] = out
    d[0x1ac + len(out):end] = b'\0' * (end - 0x1ac - len(out)) if end > 0x1ac + len(out) else b''
    struct.pack_into('>hhhh', d, 0x184, *BOUNDS)
    struct.pack_into('>hh', d, 0x5d0, BOUNDS[1], BOUNDS[2])
    if year is not None: d = map_year(d, year)
    open(dest, 'wb').write(d)
    print('wrote', dest, len(d))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main()
