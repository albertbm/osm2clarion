#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Say what a card image is: QY7 or QY8, which generation, which market, which map.

    cardinfo.py IMAGE [IMAGE ...] [--profile NAME] [--json]

IMAGE is a whole-card copy (`dd` of the device, not of one partition). Nothing is mounted and
nothing is written. What it reads:

  series      QY8 cards carry VER_INFO/DB_INFO.TXT, QY7 cards VER_INFO/HDD_INFO.TXT.
  generation  the unit's software version, from the name that ends SkinChange/NNN/*.skn,
              for example SK14ELNI.062: 14 is generation G214 (ZE0, AZE0, e-NV200), 18 is G218
              (ZE1), the letter after it the market (E Europe, N North America, J Japan) and
              .062 the application version. QY7 cards have no such name.
  map         DB_INFO.TXT line 1 (GEURX-30-105-100: market, then the database), the year and
              release number on line 3, and the DATA VERSION stamped into the map tiles, which is the
              value a profile's [units.NAME] version names.
  free space  unused clusters of the FAT volume that holds the map.

With --profile, the profile's units that this card can serve are listed.

    import cardinfo
    info = cardinfo.read('IS-000-ZE1-base.img')
    info.series, info.generation, info.data_version
"""
import array
import json
import os
import re
import struct
import sys
from dataclasses import asdict, dataclass, field

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cws_sys

GIB = 1 << 30
STAMP = 'DATA VERSION '.encode('utf-16-be')
STAMP_AT = 512         # the stamp sits near byte 224 of a tile header
SKIN = re.compile(rb'SK(\d\d)([A-Z])([A-Z])NI\.(\d{3})')
MARKETS = {'E': 'Europe', 'N': 'North America', 'J': 'Japan'}
DB_MARKETS = {'EUR': 'Europe', 'NAM': 'North America', 'JPN': 'Japan'}
# the generation each profile unit name belongs to; the units differ in what they were sold
# as, and the DATA VERSION tells ZE0 from ME0 where both are G214
UNIT_GENERATION = {'ZE0': 214, 'ME0': 214, 'ZE1': 218}
# whole-card size in GiB of the stock cards seen so far, by series
STOCK_GIB = {'QY8': (14.0, 16.0), 'QY7': (7.0, 8.0)}


class CardError(Exception):
    """The file is not a card image this tool can read."""


@dataclass
class CardInfo:
    path: str
    size: int
    series: str | None = None            # 'QY7' or 'QY8'
    generation: int | None = None        # 214 or 218
    app_version: str | None = None       # '062'
    app_code: str | None = None          # 'ELNI' as it follows the generation in the skin name
    market: str | None = None
    japanese: bool = False
    db_code: str | None = None           # GEURX-30-105-100 (QY8) or QSD-302-100 (QY7)
    db_year: int | None = None
    db_release: int | None = None     # the number after the year, not a week
    data_version: str | None = None      # 17/09/01/01
    data_versions: list = field(default_factory=list)
    tiles: int = 0
    free_bytes: int | None = None
    notes: list = field(default_factory=list)

    @property
    def gib(self):
        return self.size / GIB

    @property
    def stock_size(self):
        lo, hi = STOCK_GIB.get(self.series or '', (14.0, 16.0))
        return lo <= self.gib <= hi

    @property
    def app(self):
        """The version name the unit prints, such as G214ELNI.062."""
        if self.generation is None or not self.app_version:
            return None
        return 'G2%02d%s.%s' % (self.generation - 200, self.app_code, self.app_version)

    def units(self, units):
        """Names among `units` ({NAME: {'version': DATA VERSION}}, a profile's [units] tables)
        that this card can be the base of: the same generation and the same DATA VERSION."""
        out = []
        for name, u in units.items():
            gen = UNIT_GENERATION.get(name)
            if gen is not None and self.generation not in (None, gen):
                continue
            if u.get('version') and self.data_version and u['version'] != self.data_version:
                continue
            out.append(name)
        return out


def find_dir(v, path):
    """(first cluster, size, contiguous) of the directory at path, or None."""
    c, size, contig = v.root, None, False
    for part in path:
        hit = [e for e in v.entries(c, size, contig) if e[1] and e[0].upper() == part.upper()]
        if not hit:
            return None
        _, _, c, size, contig = hit[0]
    return c, size, contig


def read_file(v, path):
    """The bytes of one file by path in the volume, or None."""
    hit = v.find(path)
    if not hit:
        return None
    c, size, contig = hit
    return b''.join(v.rd(v.coff(k), v.csz) for k in v.chain(c, size, contig))[:size]


def read_tail(v, path, n=64):
    """The last n bytes of a file and its size, without reading the rest."""
    hit = v.find(path)
    if not hit:
        return None, 0
    c, size, contig = hit
    if size <= 0:
        return b'', 0
    first = max(0, size - n)
    chain = v.chain(c, size, contig)
    out = b''
    for i in range(first // v.csz, (size - 1) // v.csz + 1):
        out += v.rd(v.coff(chain[i]), v.csz)
    skip = first - (first // v.csz) * v.csz
    return out[skip:skip + (size - first)], size


def free_bytes(v):
    """Unused space of a FAT volume, counted off its allocation table; None for exFAT."""
    if v.exfat:
        return None
    b = v.rd(0, 512)
    spc = b[13]
    tot = struct.unpack_from('<H', b, 19)[0] or struct.unpack_from('<I', b, 32)[0]
    nclus = (tot * 512 - v.heap) // v.csz
    wide = v.fat32
    n = nclus + 2
    raw = v.rd(v.fat, n * (4 if wide else 2))
    a = array.array('I' if wide else 'H')
    a.frombytes(raw[:len(raw) // a.itemsize * a.itemsize])
    if sys.byteorder == 'big':
        a.byteswap()
    free = a[2:n].count(0)
    return free * spc * 512


def tile_stamps(v, limit=5):
    """DATA VERSION stamps of up to `limit` tiles spread over MAPAL001, and the tile count."""
    hit = find_dir(v, ['MAPAL001'])
    if not hit:
        return [], 0
    c, size, contig = hit
    tiles = sorted(e for e in v.entries(c, size, contig)
                   if not e[1] and re.fullmatch(r'B[0-9A-F]{2}R[0-9A-F]{3}R\.DAT', e[0].upper()))
    if not tiles:
        return [], 0
    n = len(tiles)
    picks = tiles if n <= limit else [tiles[round(i * (n - 1) / (limit - 1))] for i in range(limit)]
    found = set()
    for name, _, cl, sz, ct in picks:
        head = v.rd(v.coff(cl), v.csz)[:STAMP_AT]
        i = head.find(STAMP)
        if i >= 0:
            raw = head[i + len(STAMP):i + len(STAMP) + 22]
            try:
                text = raw.decode('utf-16-be')
            except UnicodeDecodeError:
                continue
            if re.fullmatch(r'\d\d/\d\d/\d\d/\d\d', text):
                found.add(text)
    return sorted(found), len(tiles)


def parse_db_info(text, info):
    lines = [x.strip() for x in text.splitlines()]
    if not lines or not lines[0]:
        return
    info.db_code = lines[0]
    m = re.match(r'G([A-Z]{3})X-', lines[0])
    if m:
        info.market = DB_MARKETS.get(m.group(1), info.market)
        if m.group(1) == 'JPN':
            info.japanese = True
    if len(lines) > 2 and (m := re.fullmatch(r'(\d\d)-(\d\d)', lines[2])):
        info.db_year, info.db_release = 2000 + int(m.group(1)), int(m.group(2))


def parse_hdd_info(text, info):
    lines = [x.strip() for x in text.splitlines()]
    if lines:
        info.db_code = lines[0]
    for x in lines:
        if x.startswith('SDC'):
            tag = x.split('-', 1)[-1]
            for code, market in DB_MARKETS.items():
                if code in tag:
                    info.market = market
                    info.japanese = info.japanese or code == 'JPN'
    if len(lines) > 4 and (m := re.fullmatch(r'(\d\d)-(\d\d)', lines[4])):
        info.db_year, info.db_release = 2000 + int(m.group(1)), int(m.group(2))


def parse_skin(tail, info):
    m = SKIN.search(tail or b'')
    if not m:
        return False
    info.generation = 200 + int(m.group(1))
    info.market = MARKETS.get(m.group(2).decode(), info.market)
    info.japanese = info.japanese or m.group(2) == b'J'
    info.app_code = (m.group(2) + m.group(3)).decode() + 'NI'
    info.app_version = m.group(4).decode()
    return True


def read(path):
    """CardInfo of a card image; a CardError says why the file is not one."""
    try:
        size = os.path.getsize(path)
        f = open(path, 'rb')
    except OSError as e:
        raise CardError('cannot read %s: %s' % (path, e.strerror or e))
    with f:
        head = f.read(512)
        if len(head) < 512 or head[510:512] != b'\x55\xaa':
            raise CardError('%s has no partition table; it is not a whole-card copy' % path)
        info = CardInfo(path, size)
        vols = []
        for lba in cws_sys.partitions(f):
            try:
                vols.append(cws_sys.Volume(f, lba))
            except (ValueError, struct.error):
                continue
        if not vols:
            raise CardError('%s holds no FAT or exFAT partition' % path)
        for v in vols:
            if v.exfat:
                continue
            for name in ('DB_INFO.TXT', 'HDD_INFO.TXT'):
                data = read_file(v, ['VER_INFO', name])
                if data is None:
                    continue
                info.series = 'QY8' if name == 'DB_INFO.TXT' else 'QY7'
                text = data.decode('latin1')
                (parse_db_info if info.series == 'QY8' else parse_hdd_info)(text, info)
                info.data_versions, info.tiles = tile_stamps(v)
                info.free_bytes = free_bytes(v)
                break
            if info.series:
                break
        if not info.series:
            raise CardError('%s has no VER_INFO/DB_INFO.TXT or HDD_INFO.TXT; not a Clarion map card' % path)
        for v in vols:
            hit = find_dir(v, ['SkinChange'])
            if not hit:
                continue
            for name, isdir, c, sz, ct in v.entries(hit[0], hit[1], hit[2]):
                if not isdir:
                    continue
                for n, d, c2, sz2, ct2 in v.entries(c, sz, ct):
                    if not d and n.lower().endswith('.skn'):
                        tail, _ = read_tail(v, ['SkinChange', name, n])
                        if parse_skin(tail, info):
                            break
                if info.generation:
                    break
            if info.generation:
                break
    if info.data_versions:
        info.data_version = info.data_versions[0]
        if len(info.data_versions) > 1:
            info.notes.append('tiles carry more than one DATA VERSION: %s' % ', '.join(info.data_versions))
    if not info.tiles:
        info.notes.append('no map tiles in MAPAL001')
    return info


def lines(info, units=None):
    """The report, one 'label  text' pair per line."""
    gen = 'G%d' % info.generation if info.generation else 'unknown'
    out = [('series', info.series),
           ('generation', gen + (' (%s)' % ', '.join(n for n, g in UNIT_GENERATION.items()
                                                      if g == info.generation) if info.generation else '')),
           ('app version', info.app or ('not stored on QY7 cards' if info.series == 'QY7' else 'not found on the card')),
           ('market', (info.market or 'unknown') + ('  (Japanese cards are not supported)' if info.japanese else '')),
           ('map database', info.db_code or 'unknown'),
           ('map release', '%d, release %d' % (info.db_year, info.db_release) if info.db_year else 'unknown'),
           ('DATA VERSION', ', '.join(info.data_versions) or 'none found'),
           ('map tiles', str(info.tiles)),
           ('size', '%.2f GiB, %s' % (info.gib, 'stock size' if info.stock_size else 'not a stock size')),
           ('free space', '%.2f GiB' % (info.free_bytes / GIB) if info.free_bytes is not None else 'not counted')]
    if units:
        out.append(('can be the base of', ', '.join(info.units(units)) or 'none of the profile\'s units'))
    out += [('note', n) for n in info.notes]
    return out


def main(argv):
    import cli_help
    cli_help.help_exit(__doc__)
    import clarion_profile
    as_json = '--json' in argv
    if as_json:
        argv.remove('--json')
    units = None
    if '--profile' in argv:
        P = clarion_profile.take_arg(argv)
        units = P.raw.get('units', {})
    if not argv:
        raise SystemExit(__doc__)
    code, report = 0, []
    for path in argv:
        try:
            info = read(path)
        except CardError as e:
            print('%s: %s' % (path, e), file=sys.stderr)
            code = 1
            continue
        if as_json:
            report.append(dict(asdict(info), app=info.app, stock_size=info.stock_size))
        else:
            print(os.path.basename(path))
            for k, t in lines(info, units):
                print('  %-18s %s' % (k, t))
    if as_json:
        print(json.dumps(report, indent=1))
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
