#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One country's ZCODE postcode search (REFER001/ZCODE<nnn>.DAT) merged with OSM postcodes.

Keeps every postcode and ladder record from the card's own ZCODE file verbatim (remapped
through moves.json when the area tree was rebuilt by the icode step). New postcodes found on
OSM addr:postcode / postal_code tags inside the area's relations are normalized to match the
stock file's own postcode shape (lengths, alphabet, separators) and assigned the most
frequent nearby ladders (from street_ladders.json when available, else the card's POINT file).

    build_zcode.py OUTDIR --profile NAME --area AREA --card CARD.img --pbf FILE
                   [--icode ICODE_DIR] [--streets STREET_LADDERS.json]

Writes ZCODE<ordinal + 1>.DAT, as a .cmp/.ind pair too when the card stores it packed, and
card.json naming what goes on the card.
"""
import argparse
import collections
import json
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'addr'))
import addre_io  # noqa: E402
import card_pack  # noqa: E402
import clarion_bg  # noqa: E402
import clarion_profile  # noqa: E402
import fatread  # noqa: E402
import icode_io  # noqa: E402
import icode_remap  # noqa: E402
import osm_roads  # noqa: E402
import point_io  # noqa: E402
import point_v5  # noqa: E402
import zcode_io  # noqa: E402

_ISO_PREFIX = re.compile(r'^[A-Z]{1,3}[- ]+')
_ISO2_PREFIX = re.compile(r'^[A-Z]{2}[- ]+')
MAX_LADDERS = 4


def card_file(fs, path):
    """(plain bytes, stored packed) of a card file that may be a .cmp/.ind pair."""
    try:
        return fs.read(path), False
    except FileNotFoundError:
        return card_pack.unwrap(fs.read(path + '.cmp'), fs.read(path + '.ind')), True


@dataclass(frozen=True)
class PostcodeFormat:
    """Postcode shape inferred from the keys of a card's own ZCODE file."""
    lengths: frozenset[int]
    chars: frozenset[str]
    has_hyphen: bool
    has_space: bool
    has_alpha: bool
    hyphen_pos: int | None = None

    @classmethod
    def from_codes(cls, codes: Iterable[str]) -> 'PostcodeFormat':
        code_list = [c for c in codes if c]
        if not code_list:
            return cls(frozenset(), frozenset('0123456789'), False, False, False, None)
        lengths = frozenset(len(c) for c in code_list)
        observed = frozenset(ch for c in code_list for ch in c)
        has_hyphen = '-' in observed
        has_space = ' ' in observed
        has_alpha = any('A' <= ch <= 'Z' for ch in observed)
        allowed = set(observed)
        if any('0' <= ch <= '9' for ch in observed):
            allowed.update('0123456789')
        if has_alpha:
            allowed.update('ABCDEFGHIJKLMNOPQRSTUVWXYZ')
        hyphen_positions = {c.index('-') for c in code_list if c.count('-') == 1}
        hyphen_pos = next(iter(hyphen_positions)) if has_hyphen and len(hyphen_positions) == 1 else None
        return cls(lengths, frozenset(allowed), has_hyphen, has_space, has_alpha, hyphen_pos)

    def _valid(self, cand: str) -> bool:
        return bool(cand) and len(cand) in self.lengths and all(ch in self.chars for ch in cand)

    def _normalize_one(self, s: str) -> list[str]:
        base = s
        if not self.has_hyphen:
            s = s.replace('-', '')
        if not self.has_space:
            s = s.replace(' ', '')
        if self.has_hyphen and '-' not in s and self.hyphen_pos is not None and len(s) + 1 in self.lengths:
            s = s[:self.hyphen_pos] + '-' + s[self.hyphen_pos:]
        if self._valid(s):
            return [s]
        if '-' in base:
            head = base.split('-', 1)[0].strip()
            if not self.has_space:
                head = head.replace(' ', '')
            if self._valid(head):
                return [head]
        return []

    def normalize(self, raw: str) -> list[str]:
        """Normalize one OSM postcode value to matching stock-format key(s)."""
        s = (raw or '').strip().upper()
        if not s or not s.isascii() or not self.lengths:
            return []
        if not self.has_alpha:
            m = _ISO_PREFIX.match(s)
            if m:
                s = s[m.end():].strip()
            return self._normalize_one(s)
        got = self._normalize_one(s)
        if got:
            return got
        m = _ISO2_PREFIX.match(s)
        if m:
            return self._normalize_one(s[m.end():].strip())
        return []


def _parcel_latlon(la: int, lo: int, x: int, y: int) -> tuple[float, float]:
    row, col = clarion_bg.parcel_rowcol(1, la, lo)
    return (row + y / 2048) / 48, (col + x / 2048) / 32 - 924


class PointLadders:
    """Nearest ladder lookup from a stock POINT file (supports both X08-03 and X08-02)."""

    def __init__(self, point_bytes: bytes):
        import addr_links
        from shapely import STRtree
        is_v8 = len(point_bytes) >= 0x101c and int.from_bytes(point_bytes[0x101a:0x101c], 'big') != 0
        records: list[tuple[int, int, int, int, int, tuple[int, ...]]] = []
        if is_v8:
            p8 = point_io.Point(point_bytes)
            for nr in p8.names:
                f = point_io.parse_name_record(nr)
                records.append((int(f['category']), int(f['lat']), int(f['lon']), int(f['x']), int(f['y']), tuple(int(v) for v in f['levels'])))
            settlement = point_io.SETTLEMENT
        else:
            p5 = point_v5.Point(point_bytes)
            for nr in p5.names:
                f = point_v5.parse_name_record(nr)
                records.append((int(f['category']), int(f['lat']), int(f['lon']), int(f['xw']) & 0x7ff, int(f['y']), tuple(int(v) for v in f['levels'])))
            settlement = point_v5.SETTLEMENT
        towns = [r for r in records if r[0] == settlement]
        chosen = towns or records
        lvs: list[tuple[int, ...]] = []
        lats: list[float] = []
        lons: list[float] = []
        for _cat, la, lo, x, y, lv in chosen:
            try:
                lat, lon = _parcel_latlon(la, lo, x, y)
            except Exception:
                continue
            lvs.append(lv)
            lats.append(lat)
            lons.append(lon)
        if not lvs:
            raise SystemExit('POINT file has no positioned records to assign postcode ladders')
        self.lvs = lvs
        self.plane = addr_links.Plane(lons, lats)
        self.tree = STRtree(self.plane.points(lons, lats))

    def __call__(self, lat: float, lon: float) -> tuple[int, ...]:
        return self.lvs[int(self.tree.nearest(self.plane.points(lon, lat)[0]))]


def extract_osm_postcodes(pbf: str | Path, box: tuple[float, float, float, float] | None, outline) -> list[tuple[str, float, float]]:
    """Extract (raw_postcode, lat, lon) from OSM nodes and areas inside `box` and `outline`."""
    import numpy as np
    import osmium
    import osmium.filter
    import osmium.osm
    import shapely

    key = osmium.filter.KeyFilter('addr:postcode', 'postal_code')
    fp = osmium.FileProcessor(str(pbf)).with_areas(key).with_filter(key)
    raw_rows: list[tuple[str, float, float]] = []
    for o in fp:
        pc = (o.tags.get('addr:postcode') or o.tags.get('postal_code') or '').strip()
        if not pc:
            continue
        if isinstance(o, osmium.osm.Node):
            if not o.location.valid():
                continue
            lat, lon = o.location.lat, o.location.lon
        elif isinstance(o, osmium.osm.Area):
            ring = next(iter(o.outer_rings()), None)
            pts = [(n.lat, n.lon) for n in ring] if ring is not None else []
            if not pts:
                continue
            lat = sum(pt[0] for pt in pts) / len(pts)
            lon = sum(pt[1] for pt in pts) / len(pts)
        else:
            continue
        if box is not None and not (box[0] <= lon <= box[2] and box[1] <= lat <= box[3]):
            continue
        raw_rows.append((pc, lat, lon))
    if not raw_rows or outline is None:
        return raw_rows
    shapely.prepare(outline)
    kept: list[tuple[str, float, float]] = []
    for i in range(0, len(raw_rows), 8192):
        batch = raw_rows[i:i + 8192]
        inside = shapely.contains_xy(outline, np.array([r[2] for r in batch]), np.array([r[1] for r in batch]))
        kept.extend(r for r, ok in zip(batch, inside) if ok)
    return kept


def merge_postcodes(
    stock_entries: dict[str, list[tuple[int, ...]]],
    osm_points: Iterable[tuple[str, float, float]],
    fmt: PostcodeFormat,
    ladder_fn: Callable[[float, float], tuple[int, ...]],
    ordinal: int,
    max_ladders: int = MAX_LADDERS,
) -> tuple[dict[str, list[tuple[int, ...]]], collections.Counter[str]]:
    """Merge normalized OSM postcodes into stock ZCODE entries without altering stock keys."""
    st: collections.Counter[str] = collections.Counter()
    merged: dict[str, list[tuple[int, ...]]] = {k: list(v) for k, v in stock_entries.items()}
    candidates: dict[str, list[tuple[float, float]]] = collections.defaultdict(list)
    for raw_pc, lat, lon in osm_points:
        st['osm tags seen'] += 1
        norm = fmt.normalize(raw_pc)
        if not norm:
            st['osm tags skipped: format mismatch'] += 1
            continue
        for code in norm:
            if code in merged:
                st['osm tags already in stock'] += 1
                continue
            candidates[code].append((lat, lon))
    for code in sorted(candidates):
        counts: collections.Counter[tuple[int, ...]] = collections.Counter()
        for lat, lon in candidates[code]:
            lad = tuple(int(v) for v in ladder_fn(lat, lon))
            if 1 <= len(lad) <= 7 and lad[0] == ordinal:
                counts[lad] += 1
        if not counts:
            st['new postcodes skipped: no valid ladder'] += 1
            continue
        chosen = [lad for lad, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:max_ladders]]
        merged[code] = chosen
        st['new postcodes added'] += 1
        st['new ladder records added'] += len(chosen)
    st['stock postcodes kept'] = len(stock_entries)
    st['total postcodes'] = len(merged)
    st['total ladder records'] = sum(len(v) for v in merged.values())
    return merged, st


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('outdir')
    ap.add_argument('--profile', required=True)
    ap.add_argument('--area', required=True)
    ap.add_argument('--card', required=True, help='the base card image; read for ICODE001.DAT and its ZCODE file')
    ap.add_argument('--pbf', required=True)
    ap.add_argument('--icode', help="the icode step's folder: its area tree (ICODE001.DAT, moves.json) in place of the card's")
    ap.add_argument('--streets', help="the addr step's street_ladders.json: ladder of the nearest addresses")
    a = ap.parse_args()

    P = clarion_profile.load(a.profile)
    area = P.areas[a.area]
    with fatread.Fat32(a.card) as fs:
        card_ic, _ = card_file(fs, '/REFER001/ICODE001.DAT')
        ic, remap = icode_remap.area_icode(a.icode, card_ic)
        ordinal = icode_io.iso_ordinal(ic, P.country)
        labels = icode_io.iso_entry(ic, ordinal)[1]
        name = 'ZCODE%03d.DAT' % (ordinal + 1)
        try:
            factory, packed = card_file(fs, '/REFER001/' + name)
        except FileNotFoundError:
            raise SystemExit('the card has no %s to update' % name)
        point_bytes = None
        if not (a.streets and Path(a.streets).exists()):
            point_name = 'POINT%03d.DAT' % (ordinal + 1)
            point_bytes, _ = card_file(fs, '/REFER001/' + point_name)

    try:
        old = zcode_io.Zcode(factory)
    except ValueError as e:
        raise SystemExit('%s: %s' % (name, e))
    if old.area != ordinal:
        raise SystemExit('%s on the card is area %d, not country %d (ordinal %d)' % (name, old.area, P.country, ordinal))

    stock_entries = old.entries
    if remap.rebuilt:
        old_counts = icode_remap.child_counts(card_ic, ordinal, len(labels))
        new_counts = icode_remap.tree_counts(remap)
        stock_entries = {
            code: [icode_remap.remap_ladder(remap, lad, old_counts, new_counts) for lad in lads]
            for code, lads in stock_entries.items()
        }

    if a.streets and Path(a.streets).exists():
        from build_point import StreetLadders
        ladder_fn: Callable[[float, float], tuple[int, ...]] = StreetLadders(a.streets)
    else:
        assert point_bytes is not None
        ladder_fn = PointLadders(point_bytes)

    fmt = PostcodeFormat.from_codes(stock_entries)
    box = tuple(area['bbox']) if area.get('bbox') else None
    outline = osm_roads.region(a.pbf, relations=set(area['relations'])) if area.get('relations') else None
    osm_points = extract_osm_postcodes(a.pbf, box, outline)
    merged, st = merge_postcodes(stock_entries, osm_points, fmt, ladder_fn, ordinal)

    out = zcode_io.assemble(old.prefix, sorted(merged), merged, cr=old.cr, kw=old.kw, frame_off=old.frame_off)
    if len(out) % addre_io.ALIGN != 0:
        raise SystemExit('%s is not 256-byte aligned: %d bytes' % (name, len(out)))
    back = zcode_io.Zcode(out)
    assert back.entries == merged, 'ZCODE round-trip mismatch'

    od = Path(a.outdir)
    od.mkdir(parents=True, exist_ok=True)
    (od / name).write_bytes(out)
    files = {'REFER001/' + name: name}
    if packed:
        c, i = card_pack.wrap(out)
        (od / (name + '.cmp')).write_bytes(c)
        (od / (name + '.ind')).write_bytes(i)
        files = {'REFER001/%s.%s' % (name, x): '%s.%s' % (name, x) for x in ('cmp', 'ind')}
    (od / 'card.json').write_text(json.dumps(dict(files=files, index={'REFER001:' + name: len(out)}), indent=1))
    print('%s: ordinal %d; %s' % (name, ordinal, ', '.join('%s %d' % kv for kv in sorted(st.items()))))
    print('%s %d B (factory %d B), %d postcodes, %d records%s'
          % (name, len(out), len(factory), len(merged), sum(len(v) for v in merged.values()),
             ', packed' if packed else ''))


if __name__ == '__main__':
    main()
