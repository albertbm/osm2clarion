#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One country's ADDRE file for a factory card whose roads were rebuilt in one area.

The card keeps its ICODE area tree, so nothing but street search changes. Two ways to place
an address in that tree:

- the area names none: each address goes to the kunta and settlement the card's own factory
  street file points to (settle.py), from the municipality number a register row carries.
  This is what the Finland profile does, for one town or the whole country;
- the area names a municipality ([areas.NAME] municipality): every record carries the ladder
  the tree has for it, and the settlement under it that the address's town names (the one
  named like the municipality when it names none).

The addresses come from [addr] source: "osm" reads the pbf, "register" the CSV at [data]
addresses in the [addr] register layout. Only addresses inside the area's relations are read,
since only those roads were rebuilt. A register row with a Swedish street name as well
(Ryhti's street_swe) gives a street under each name, as the factory file lists both.

A street gets one row per road link, both sides of the road in the one row as the factory
writes them. Its numbers run on from link to link: those no address has are laid between
the houses by distance, and below the lowest house from the street's end (addr_links.join).
A street is placed whole in its municipality and each row listed under the settlements of
the addresses on its link, the same numbers under each. A street with no numbers, and a
named road with no address at all, gets one plain row on one link.
Each row points at a link of the street's own drawn shape in the rebuilt tile, through the
shape index rd_build.py --shape-index wrote. A street with no road of its name in the tile
is left out and listed in addr_skipped.json; one whose road carries its name in the other
language is listed on that road's links (addr_other_language.json, other_names.json).
No other address file is written here: ZCODE stays the card's, and build_inter.py and
build_point.py write INTER and POINT.

    build_addr_country.py OUTDIR --profile NAME --area AREA --card CARD.img --shapes TILE.shapes.json
                          --pbf FILE [--addresses FILE.csv]

Writes ADDRE<ordinal + 1>.DAT, as a .cmp/.ind pair too when the card stores it packed, and
card.json naming what goes on the card.
"""
import argparse
import collections
import json
import os
import sys
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'addr'))
import addr_links  # noqa: E402
import addr_sources  # noqa: E402
import addre_io  # noqa: E402
import card_pack  # noqa: E402
import clarion_profile  # noqa: E402
import fatread  # noqa: E402
import frames  # noqa: E402
import icode_io  # noqa: E402
import osm_roads  # noqa: E402
import shape_index  # noqa: E402
import icode_remap  # noqa: E402
import settle  # noqa: E402

MAX_NUMBER = 9999      # a longer house number is a mistagged postcode or phone number


PLACE_STREETS = 'place_streets.json'

def card_file(fs, path):
    """(plain bytes, stored packed) of a card file that may be a .cmp/.ind pair."""
    try:
        return fs.read(path), False
    except FileNotFoundError:
        return card_pack.unwrap(fs.read(path + '.cmp'), fs.read(path + '.ind')), True


def ladder(ic, iso, municipality, codec):
    """(ordinal, the municipality's ladder, {settlement name: index}, tier labels).

    The municipality is the row one level above the deepest, wherever it sits in the country."""
    ordinal = icode_io.iso_ordinal(ic, iso)
    labels = icode_io.iso_entry(ic, ordinal)[1]
    _lang, base = icode_io.area_frames(ic)[0]
    found = []

    def walk(row, path):
        for r in icode_io.children(ic, base, row):
            if len(path) + 2 < len(labels):
                walk(r, path + [r.idx])
            elif r.name.decode(codec) == municipality:
                found.append((path + [r.idx], r))
    walk(icode_io.read_list(ic, base)[ordinal], [ordinal])
    if len(found) != 1:
        raise SystemExit('%d rows named %s at the %s level of country %d' % (len(found), municipality, labels[-2], iso))
    path, row = found[0]
    return ordinal, tuple(path), {r.name.decode(codec): r.idx for r in icode_io.children(ic, base, row)}, labels


def rows(P, pbf, area, addresses=None, municipalities=None):
    """(the address rows inside the area's relations, from the profile's address source;
    the area's outline)."""
    import numpy as np
    import shapely
    cfg = P.raw['addr']
    kind, layout = addr_sources.source(cfg, default='osm')
    if kind == 'osm':
        found = list(addr_sources.osm_addresses(pbf, tuple(cfg['box']), municipalities, places=bool(cfg.get('place_streets'))))
    elif layout in addr_sources.COMMON:
        if not addresses or not os.path.exists(addresses):
            raise SystemExit('[addr] register "%s" needs the CSV ([data] addresses or --addresses): %s' % (layout, addresses))
        box = area.get('bbox')      # lon_min, lat_min, lon_max, lat_max: skips most of a country's rows
        found = list(addr_sources.ryhti_addresses(addresses, box and (box[1], box[3], box[0], box[2])))
        fill_municipalities(found, municipalities)
    else:
        raise SystemExit('[addr] register %r: area mode reads %s or OSM' % (layout, ', '.join(addr_sources.COMMON)))
    g = osm_roads.region(pbf, relations=set(area['relations']))
    shapely.prepare(g)
    inside = shapely.contains_xy(g, np.array([r['lon'] for r in found]), np.array([r['lat'] for r in found]))
    return [r for r, ok in zip(found, inside) if ok and int(r['num']) <= MAX_NUMBER], g


def spell_long(found, links, text, words, reach):
    """Give a street the register writes short the long spelling of the road by its houses.

    words is [addr.long_words], {GL.: [GAMMEL, GAMLE]}: DAR writes Gl. Århusvej where OSM and
    the factory card write GAMMEL ÅRHUSVEJ. A name with a road of its own spelling keeps it.
    Returns the addresses renamed."""
    label = lambda name: shape_index.label_text(text(name.upper()))
    groups = collections.defaultdict(list)
    for r in found:
        first, _, rest = r['street'].partition(' ')
        if rest and first.upper() in words:
            # a kommune at a time: the same short name may be GAMMEL in one town and GAMLE in the next
            groups[(r['street'], r['svf'], round(r['lat'], 1), round(r['lon'], 1))].append(r)
    n = 0
    for (street, *_), rows in groups.items():
        first, _, rest = street.partition(' ')
        lons, lats = [r['lon'] for r in rows], [r['lat'] for r in rows]
        if links.named_near(label(street), lons, lats, reach):
            continue
        for long in words[first.upper()]:
            if links.named_near(label(long + ' ' + rest), lons, lats, reach):
                for r in rows:
                    r['street'] = long + ' ' + rest
                n += len(rows)
                break
    return n


def fill_municipalities(found, municipalities):
    """A register row with no municipality (Denmark's file has none) takes the OSM boundary's key."""
    blank = [r for r in found if not r['svf']]
    if not blank or municipalities is None:
        return
    for i in range(0, len(blank), 4096):
        batch = blank[i:i + 4096]
        for r, key in zip(batch, municipalities.lookup((r['lat'] for r in batch), (r['lon'] for r in batch))):
            r['svf'] = key
    print_municipality_counts('register addresses', (r['svf'] for r in blank))


def names_of(r, fold):
    """The street names an address is found under: its own, and a second-language one."""
    out = [r['street']]
    other = r.get('street_swe') or ''
    if other and fold(other) != fold(r['street']):
        out.append(other)
    return out


def entries(found, settlements, home, text):
    """One entry per street and settlement, sorted by search key. `text` spells a name as the card does."""
    def town_of(r):
        town = text(r['town'].upper())
        return (town if town in settlements else home), None
    return group(found, town_of, text, lambda r: [r['street']])


def group(found, town_of, text, names):
    """Entries by street name and (town, ladder) from town_of(r); names(r) lists the names an
    address is found under."""
    groups = collections.defaultdict(list)
    for r in found:
        town, lad = town_of(r)
        for nm in names(r):
            groups[(text(nm.upper()), town, lad)].append(r)
    out, odd = [], []
    for (name, town, lad), rs in groups.items():
        key = addre_io.fold_key(name).upper()
        if not key.isascii() or not addr_links.word_keys(key):
            odd.append(dict(street=name, town=town, addresses=len(rs), why='no key the keyboard can type'))
            continue
        nums = sorted({int(r['num']) for r in rs if r['num'].isdigit() and int(r['num'])})
        low = [r for r in rs if nums and r['num'] == str(nums[0])] or rs
        lat, lon = sum(r['lat'] for r in rs) / len(rs), sum(r['lon'] for r in rs) / len(rs)
        out.append(dict(street=name, name=name, key=key, town=town, ladder=lad, nums=nums, addresses=rs, n=len(rs),
                        posts=sorted({r['post'] for r in rs if r['post']}), lat=lat, lon=lon,
                        anchor=(lon, lat), low=(low[0]['lon'], low[0]['lat'])))
    return sorted(out, key=lambda e: (e['key'], e['ladder'] or (), e['town'] or '')), odd


def place(links, ents, reach=None, join_up=False, points=True):
    """Give each entry its ranges or its link. Returns (placed, skipped). With `reach` only a
    road of the name that close to an address counts (a whole country has many of each name).
    `join_up` makes the ranges run on from link to link (addr_links.join). points=False
    leaves out each range's houses, which nothing here writes (addr_links.records)."""
    placed, skipped = [], []
    rows, owners = {}, collections.defaultdict(list)       # owners: the entries with a house on a link
    for e in ents:
        rows[id(e)] = grouped, _, e['unmatched'] = addr_links.house_rows(links, e, reach)
        for link in grouped:
            owners[link].append(e)
    taken = {}      # a link with no house: the entry whose numbers reached it first
    for e in ents:
        grouped, cands, _ = rows[id(e)]
        if grouped and join_up:
            addr_links.join(addr_links.Street(links, cands, addr_links.Others(owners, set(grouped))), grouped)
            for link in [k for k in grouped if k not in owners]:
                if taken.setdefault(link, e) is not e:
                    del grouped[link]
        rows[id(e)] = grouped, None, None    # the candidate links are done with
    # a link with houses of two entries, one road in two municipalities, reads the same in both,
    # joined numbers included
    shared = {link: [r for e in es for r in rows[id(e)][0][link]] for link, es in owners.items() if len(es) > 1}
    for e in ents:
        grouped = rows.pop(id(e))[0]        # shared holds what another entry still needs
        grouped.update((link, shared[link]) for link in grouped if link in shared)
        ranges = addr_links.records(links, e, grouped, points, shared)
        del grouped
        if ranges:
            e['ranges'] = sorted(ranges, key=lambda r: (r['lo'], r['hi']))    # the factory's order
    for e in ents:
        if 'ranges' not in e:
            got = addr_links.pick(links, e, local=reach is not None)
            got = got if got and got[0] == 'name' else None
            numbered = got and addr_links.range_on(links, got[2])
            link = addr_links.link_refs(links, e, *got) if got and not numbered else None
            if numbered:
                e['ranges'] = [numbered]     # a link reads the same under every street entry
            elif link is None:
                skipped.append(dict(street=e['name'], town=e['town'], ladder=e['ladder'], addresses=e['n'],
                                    lat=e['lat'], lon=e['lon'], why='no road of this name in the rebuilt tile',
                                    rows=e['addresses'], entry=e))
                continue
            else:
                e['link'] = link
                e['nums'] = []      # a factory row with no link per number holds no numbers
        placed.append(e)
    return placed, skipped


def under_settlements(streets, places):
    """Entries by street and settlement from streets placed whole. places(address) lists its
    (town, ladder), and a range goes under every settlement an address on its link has, so
    a link reads the same wherever it is listed: the factory's 59,950 links under two or
    more settlements hold the same numbers under each."""
    def of(rows, kunta):
        return sorted({at for a in rows for at in places(a) if at[1][:-1] == kunta})
    out = []
    for e in streets:
        parts = collections.defaultdict(list)
        for r in e.get('ranges', ()):
            # only its own kunta's settlements; a range borrowed from the next kunta's link goes under the street's own
            for at in of(r['of'], e['ladder']) or of(e['addresses'], e['ladder']):
                parts[at].append(r)
        if 'ranges' not in e:
            parts = dict.fromkeys(of(e['addresses'], e['ladder']))
        for at, ranges in parts.items():
            new: dict[str, Any] = dict(street=e['name'], name=e['name'], key=e['key'], town=at[0], ladder=at[1], posts=e['posts'],
                       n=sum(at in places(a) for a in e['addresses']))
            new.update(dict(link=e['link'], nums=[]) if ranges is None else dict(ranges=ranges))
            out.append(new)
    return sorted(out, key=lambda e: (e['key'], e['ladder'], e['town'] or ''))


def bare_roads(links, ents, municipalities, places, text, inside):
    """(plain entries, names with no typeable key) for the named roads of the area that no
    entry lists in their settlement: one record on one link and a plain row, the factory's
    form for a street with no numbers (32,787 streets of the QY7 file, 1,506 of them
    numbered under another settlement). Its midpoint supplies the containing municipality."""
    import shapely
    roads = addr_links.named_roads(links, lambda s: text(s.upper()), midpoint=True)
    keep = shapely.contains_xy(inside, [r[1] for r in roads], [r[2] for r in roads]) if roads else []
    roads = [r for r, ok in zip(roads, keep) if ok]
    keys = municipalities.lookup((r[2] for r in roads), (r[1] for r in roads))
    print_municipality_counts('bare road links', keys)
    if not roads:
        return [], []
    at = places([dict(street=name, street_swe='', svf=key, lat=la, lon=lo)
                 for (name, lo, la, _), key in zip(roads, keys)], boundary_keys=True)
    have = {(e['name'], e['ladder']) for e in ents}
    groups = collections.defaultdict(list)
    for (name, lo, la, it), pl in zip(roads, at):
        for town, ladder in pl:
            if (name, ladder) not in have:
                groups[(name, town, ladder)].append((lo, la, it))
    out, odd = [], set()
    for (name, town, ladder), rs in groups.items():
        key = addre_io.fold_key(name).upper()
        if not key.isascii() or not addr_links.word_keys(key):
            odd.add(name)
            continue
        e = addr_links.bare_entry(links, name, town, rs)
        if e:
            out.append(dict(e, key=key, ladder=ladder))
    return out, sorted(odd)


def other_language(skipped, placed, text, fold):
    """(no road of the name, a road with the street's other-language name, the entries to add):
    skipped entries split by whether the same addresses were placed under their other name.
    Such a street is listed under this name too, on the links its other name was placed on:
    the factory lists MANNERHEIMINTIE and MANNERHEIMVÄGEN, both on the road's one label."""
    have = {(e['name'], e['ladder']): e for e in placed}
    missing, other, more = [], [], []
    for s in skipped:
        rs, entry = s.pop('rows'), s.pop('entry', None)
        # either language: in a Swedish-speaking town the road carries the Swedish name
        partner = next((have[(text(n.upper()), s['ladder'])] for r in rs for n in names_of(r, fold)
                        if text(n.upper()) != s['street'] and (text(n.upper()), s['ladder']) in have), None)
        (other if partner else missing).append(s)
        if partner and entry:
            s['road'] = partner['name']
            more.append(dict(entry, unmatched=[], **({'ranges': partner['ranges']} if 'ranges' in partner
                                                     else {'link': partner['link'], 'nums': []})))
    return missing, other, more


def print_municipality_counts(label, keys):
    total = hits = 0
    for key in keys:
        total += 1
        hits += bool(key)
    print('%s by boundary: %d, by fallback: %d' % (label, hits, total - hits))


STREET_LADDERS = 'street_ladders.json'
OTHER_NAMES = 'other_names.json'


def ladders_by_street(found, at):
    """[[street, ladder, lat, lon, addresses]]: where each street's addresses lie (mean per
    0.01 degree cell) and the settlement they went to. The inter, point, ev and frway steps
    of a tree written anew take a ladder from here: the settlement the addresses around a
    point belong to, rather than the 2011 card's nearest record (icode_rebuild.py)."""
    acc = collections.defaultdict(lambda: [0.0, 0.0, 0])
    for r in found:
        pl = at.get(id(r))
        if not pl:
            continue
        a = acc[(r['street'], pl[0][1], round(r['lat'], 2), round(r['lon'], 2))]
        a[0] += r['lat']
        a[1] += r['lon']
        a[2] += 1
    return [[st, list(lad), round(la / n, 5), round(lo / n, 5), n] for (st, lad, _a, _b), (la, lo, n) in acc.items()]


def by_settlement(P, ic, factory, found, fmt, municipalities, osm, remap=None):
    """(places, names, report lines) for a whole country, each address placed by settle.py.
    places(rows) gives each row its ((town, ladder), ...): its own settlement, then the
    others that list its links."""
    fold = settle.folder(fmt)
    if remap and remap.rebuilt:
        # the tree's own places, by its local-language frame, not the card's streets
        tree, _ = settle.area_tree(ic, P.country, fmt.codec, lang=icode_remap.LOCAL)
        recs = settle.tree_records(remap, tree)
    else:
        tree, _ = settle.area_tree(ic, P.country, fmt.codec)
        recs = settle.factory_records(factory, fmt, tree)
    S = settle.Settler(tree, recs, municipalities.names, fold, town_first=bool(P.raw['addr'].get('town_first')))
    settle.enough_named(S)
    names = {k: {i: n for n, i in s.items()} for k, (_, s) in tree.items()}

    class Places:
        found: list[Any]
        out: list[Any]
        home: dict[Any, Any]

        def __init__(self):
            self.seen = {}      # one tuple per distinct answer: a country has millions of rows, thousands of places

        def one(self, k, s, more):
            got = self.seen.get((k, s, more))
            if got is None:
                got = self.seen[(k, s, more)] = tuple((names[k].get(t, settle.kunta_name(k)), tree[k][0] + (t,))
                                                      for t in (s,) + more)
            return got

        def __call__(self, rows, *, boundary_keys=False):
            self.out, self.home = S.assign(rows, boundary_keys=boundary_keys)
            return [self.one(k, s, tuple(more)) for (k, s, _, _), more in zip(self.out, S.extra)]
    places = Places()
    places.found = places(found, boundary_keys=osm)
    out, home = places.out, places.home
    lines = ['factory: %d kunta rows, %d name records (%d with no parcel position); %d municipality keys matched'
             % (len(tree), len(recs), sum(r[3] is None for r in recs), len(S.kunta_of)),
             'merged away since the card: %s' % (', '.join('%s (now %s)' % kv for kv in sorted(home.items(), key=str)) or 'none in these rows')]
    lines += ['  %-32s %8d addresses %7d streets' % (p, *n) for p, n in settle.counts(found, out, fold).items()]
    return places, (lambda r: names_of(r, fold)), lines


def trim(stage):
    """Hand freed memory back to the system and say how much is held: a country's rows leave
    gigabytes of freed heap behind each stage (the boundary assembly alone peaks at 4 GB)."""
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL('libc.so.6').malloc_trim(0)
        with open('/proc/self/statm') as f:
            print('memory after %s: %.1f GB' % (stage, int(f.read().split()[1]) * os.sysconf('SC_PAGE_SIZE') / 1e9), flush=True)
    except (OSError, AttributeError):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('outdir')
    ap.add_argument('--profile', required=True)
    ap.add_argument('--area', required=True)
    ap.add_argument('--card', required=True, help='the base card image; read for ICODE001.DAT and the file layout')
    ap.add_argument('--shapes', nargs='+', required=True)
    ap.add_argument('--pbf', required=True)
    ap.add_argument('--addresses', help='the register CSV; [data] addresses when left out')
    ap.add_argument('--icode', help="the icode step's folder: its area tree (ICODE001.DAT, moves.json) in place of the card's")
    a = ap.parse_args()
    P = clarion_profile.load(a.profile)
    fmt = P.fmt
    area = P.areas[a.area]
    if 'municipality' in P.raw['addr']:
        raise SystemExit('[addr] municipality has moved to the area: [areas.%s] municipality' % a.area)
    municipality = area.get('municipality')
    addresses = a.addresses or P.resolve(P.raw.get('data', {}).get('addresses'))
    with fatread.Fat32(a.card) as fs:
        ic, remap = icode_remap.area_icode(a.icode, card_file(fs, '/REFER001/ICODE001.DAT')[0])
        ordinal = icode_io.iso_ordinal(ic, P.country)
        labels = icode_io.iso_entry(ic, ordinal)[1]
        name = 'ADDRE%03d.DAT' % (ordinal + 1)
        factory, packed = card_file(fs, '/REFER001/' + name)
    old = addre_io.Addre(factory)
    if old.area != ordinal or old.ntier + 2 != len(labels):
        raise SystemExit('%s on the card is area %d with %d levels, not country %d' % (name, old.area, old.ntier + 2, P.country))
    version = bytes(ic[0xfa:0xfa + 22]).decode('utf-16-be')

    def text(s):
        s = fmt.text(s).decode(fmt.codec)
        return s if fmt.colon_names else shape_index.label_text(s)
    osm = addr_sources.source(P.raw['addr'], default='osm')[0] == 'osm'
    place_names = []
    reach, links = None, addr_links.Links([])
    if not municipality:
        # the shape indexes first: read whole they outweigh a country's addresses, kept they are small
        cells = None
        if P.raw['addr'].get('place_streets') and osm:
            # [addr] place_streets: an address with addr:place and no addr:street is on the
            # street of its place's name, which is every unlabelled road by its houses
            cells = {c: {shape_index.label_text(text(n.upper())) for n in ns}
                     for c, ns in addr_sources.osm_place_cells(a.pbf, tuple(P.raw['addr']['box'])).items()}
            place_names = sorted(set().union(*cells.values())) if cells else []
            print('place streets: %d place names in %d cells' % (len(place_names), len(cells)))
        reach, links = addr_links.NAME_REACH, addr_links.Links([], named_only=True, places=cells,
                                                             place_cell=addr_sources.PLACE_CELL)
        for p in a.shapes:
            for R in json.load(open(p))['records']:
                R['shapes'] = shape_index.own(R['shapes'], P.country)
                links.add(R, named_only=True)
                del R['shapes']      # the links kept hold their shapes; the rest of a country's is most of its size
    # [addr] admin_level: the OSM level of the boundaries the card's kunta rows stand for (Poland's gmina is 7)
    level = str(P.raw['addr'].get('admin_level', 8))
    municipalities = addr_sources.osm_municipalities(a.pbf, level) if not municipality or osm else None
    trim('boundaries')
    found, outline = rows(P, a.pbf, area, addresses, municipalities)
    if municipalities is not None:
        municipalities.at_home(outline, {r['svf'] for r in found})
    words = P.raw['addr'].get('long_words')
    if words and not municipality:
        print('register names spelled long, as the road by them is: %d addresses'
              % spell_long(found, links, text, {k.upper(): v for k, v in words.items()}, addr_links.NAME_REACH))
    trim('addresses')
    settled = None
    street_ladders = None
    if municipality:
        _, path, settlements, _ = ladder(ic, P.country, municipality, fmt.codec)
        home = municipality if municipality in settlements else None
        none = len(settlements)                # the factory's marker for no settlement
        print('%s: ordinal %d, %s is ladder %s of %d levels with %d settlements, DATA VERSION %s'
              % (name, ordinal, municipality, path, len(labels), none, version))
        ents, odd = entries(found, settlements, home, text)
        for e in ents:
            e['ladder'] = path + (settlements.get(e['town'], none),)
        reach, links = None, addr_links.Links([dict(R, shapes=shape_index.own(R['shapes'], P.country))
                                               for p in a.shapes for R in json.load(open(p))['records']])
    else:
        assert municipalities is not None
        print('%s: ordinal %d, area %s placed by the factory street file, %d levels, DATA VERSION %s'
              % (name, ordinal, a.area, len(labels), version))
        places, names, lines = by_settlement(P, ic, old, found, fmt, municipalities, osm, remap)
        trim('settled')
        if osm:
            print_municipality_counts('OSM addresses', (r['svf'] for r in found))
        print('\n'.join(lines))
        at = {id(r): pl for r, pl in zip(found, places.found)}
        settled = (at, places)
        street_ladders = ladders_by_street(found, at)
        # a street is placed whole in its kunta, then listed under its settlements
        ents, odd = group(found, lambda r: (None, at[id(r)][0][1][:-1]), text, names)
    ents, skipped = place(links, ents, reach, join_up=True, points=False)
    trim('placed')
    if not ents:
        raise SystemExit('no address matched a road of the rebuilt tile')
    skipped, other, more = other_language(skipped, ents, text, settle.folder(fmt))
    ents = sorted(ents + more, key=lambda e: (e['key'], e['ladder'] or (), e['town'] or ''))
    far = sum(len(e['unmatched']) for e in ents if 'ranges' in e)
    bare, unkeyed = [], []
    if settled is not None:
        assert municipalities is not None
        at, places = settled
        ents = under_settlements(ents, lambda r: at[id(r)])
        bare, unkeyed = bare_roads(links, ents, municipalities, places, text, outline)
        trim('bare roads')
        ents = sorted(ents + bare, key=lambda e: (e['key'], e['ladder'], e['town'] or ''))

    def _parcel_in_cells(la, lo, squares):
        c = (((la >> 15) & 1) << 8) | (lo >> 8)
        y = (((la >> 8) & 0x7f) << 1) | ((la >> 7) & 1)
        x = (c << 1) | ((lo >> 7) & 1)
        return any(cy <= y < cy + 8 and cx <= x < cx + 8 for cy, cx in squares)

    def _merge_stock_addre(old_addre, new_ents, squares):
        import struct as _struct
        groups = []
        cur_grp = None
        for oi, r in enumerate(old_addre.names):
            rec = addre_io.parse_name_record(r, fmt)
            if rec['name'] is not None or cur_grp is None:
                cur_grp = (rec['name'] or '', [], False)
                groups.append(cur_grp)
            hit = _parcel_in_cells(rec['lat'], rec['lon'], squares)
            if hit:
                groups[-1] = (groups[-1][0], groups[-1][1], True)
            groups[-1][1].append(oi)
        kept_groups = [(nm, idxs) for nm, idxs, hit in groups if not hit and nm]
        if not kept_groups:
            return None, 0, 0
        kw = old_addre.kw
        cr = old_addre.cr
        merged_names = []
        idx_of = {}
        range_idx_of = {}
        for i, e in enumerate(new_ents):
            if 'ranges' in e:
                idxs = []
                for j, r in enumerate(e['ranges']):
                    idxs.append(len(merged_names))
                    merged_names.append(addre_io.name_record(
                        e['name'] if j == 0 else '', r['la'], r['lo_word'],
                        e['ladder'] if j == 0 else (),
                        b''.join(addre_io.house_item(it['first'], it['last'], it['flag']) for it in r['items']),
                        refs=r['refs'], flags=0x18 if j == 0 else 0x19, fmt=fmt))
                range_idx_of[i] = idxs
            else:
                idx_of[i] = len(merged_names)
                merged_names.append(addre_io.name_record(
                    e['name'], e['link']['la'], e['link']['lo'], e['ladder'],
                    addr_links.house_items(e['nums']), refs=e['link']['refs'], fmt=fmt))
        bykey = collections.defaultdict(list)
        for i, e in enumerate(new_ents):
            for u, later in addr_links.word_keys(addre_io.fold_key(e['name']).upper(), kw=kw):
                if kw == 1 and not u.isascii():
                    continue
                if i in range_idx_of:
                    for j, ni in enumerate(range_idx_of[i]):
                        r = e['ranges'][j]
                        fl = (0x4000 if later else 0) | (0x8000 if j else 0)
                        bykey[u].append(addre_io.range_record(fl, r['lo'], r['hi'], ni, e['ladder']))
                else:
                    bykey[u].append(addre_io.street_record(0x4000 if later else 0, idx_of[i], e['ladder']))
        old_to_new = {}
        old_ni_to_grp = {}
        for gi, (_nm, idxs) in enumerate(kept_groups):
            for oi in idxs:
                old_to_new[oi] = len(merged_names)
                old_ni_to_grp[oi] = gi
                merged_names.append(old_addre.names[oi])
        grp_rows = collections.defaultdict(list)
        grp_seen = collections.defaultdict(set)
        for si in range(old_addre.nsrec):
            cur = old_addre.srec(si)
            rel, flags, lo, hi, old_ni = _struct.unpack_from('>HHHHI', cur)
            if old_ni not in old_to_new:
                continue
            own_lad = old_addre.srec_pre if si == 0 else old_addre.srec(si - 1)[12:22]
            new_ni = old_to_new[old_ni]
            gi = old_ni_to_grp[old_ni]
            sig = (rel, flags & ~0x4000, lo, hi, new_ni, own_lad)
            if sig not in grp_seen[gi]:
                grp_seen[gi].add(sig)
                grp_rows[gi].append(sig)
        kept_names_cnt = len(old_to_new)
        for gi, (nm, _idxs) in enumerate(kept_groups):
            rows_for = grp_rows.get(gi)
            if not rows_for:
                continue
            rows_for.sort(key=lambda x: (x[4], x[1] & 0x8000))
            folded = addre_io.fold_key(nm).upper()
            for u, later in addr_links.word_keys(folded, kw=kw):
                if kw == 1 and not u.isascii():
                    continue
                for rel, base_fl, lo, hi, new_ni, own_lad in rows_for:
                    fl = base_fl | (0x4000 if later else 0)
                    bykey[u].append(_struct.pack('>HHHHI', rel, fl, lo, hi, new_ni) + own_lad)
        merged_keys, merged_srecs = [], []
        for u in sorted(bykey):
            start = len(merged_srecs)
            merged_srecs.extend(bykey[u])
            merged_keys.append((u, start, len(merged_srecs) - start))
        if fmt.refer_v5 and kw == 1:
            merged_keys = [(u, f, n) for u, (_, f, n) in zip(addr_links.shortest_keys([k[0] for k in merged_keys]), merged_keys)]
        merged_srecs, pre = addr_links.ladder_first(merged_srecs)
        dhint, whint = frames.addre_hints(merged_names)
        merged_out, merged_blocks = addre_io.assemble(
            frames.addre_prefix(P.bounds, version, fmt), merged_keys, merged_srecs, merged_names,
            frames.addre_df(fmt), pre, cr, kw, ordinal, len(labels) - 2,
            maxkey_hint=dhint, namewidth_hint=whint, fmt=fmt)
        return (merged_out, merged_keys, merged_blocks), len(kept_groups), kept_names_cnt

    import clarion_bg as _cbg_addr
    rebuilt_squares = [_cbg_addr.tile_cell(c) for c in area['cells']]
    merged_res, kept_st, kept_nm = _merge_stock_addre(old, ents, rebuilt_squares)
    if merged_res is not None:
        out, keys, blocks = merged_res
        print('preserved outside rebuilt cells: %d stock streets (%d name records)' % (kept_st, kept_nm), flush=True)
    else:
        out, keys, blocks = addr_links.addre_mixed(
            ents, lambda e: e['ladder'], lambda n: addr_links.word_keys(addre_io.fold_key(n).upper()),
            frames.addre_prefix(P.bounds, version, fmt), frames.addre_df(fmt), ordinal, len(labels) - 2, fmt=fmt, shorten=fmt.refer_v5)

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
    # the names a road with no label may carry in this file: addr_resolve.py --place-streets
    (od / PLACE_STREETS).write_text(json.dumps(place_names, ensure_ascii=False, indent=0))
    with open(od / 'addr_records.json', 'w') as f:      # row by row: a country's rows do not fit in one string
        f.write('[')
        for n, e in enumerate(ents):
            f.write((',\n' if n else '\n') + json.dumps(
                dict(street=e['name'], town=e['town'], ladder=e['ladder'], posts=e['posts'], addresses=e['n'],
                     **(dict(ranges=[{k: r[k] for k in r if k not in ('points', 'of')} for r in e['ranges']])
                        if 'ranges' in e else dict(link=e['link']))), ensure_ascii=False))
        f.write('\n]\n')
    if street_ladders is not None:
        with open(od / STREET_LADDERS, 'w') as f:
            json.dump(street_ladders, f, ensure_ascii=False, separators=(',', ':'))
    (od / 'addr_skipped.json').write_text(json.dumps(skipped + odd + links.cut, ensure_ascii=False, indent=1))
    (od / 'addr_other_language.json').write_text(json.dumps(other, ensure_ascii=False, indent=1))
    # the label a street of the other language lies on: addr_resolve.py --other-names
    roads = collections.defaultdict(set)
    for o in other:
        roads[shape_index.label_text(o['street'])].add(shape_index.label_text(o['road']))
    (od / OTHER_NAMES).write_text(json.dumps({k: sorted(v) for k, v in sorted(roads.items())}, ensure_ascii=False, indent=0))
    ranged = [e for e in ents if 'ranges' in e]
    per = collections.Counter(e['town'] or '(none)' for e in ents)
    print('addresses in the area %d; streets %d (%d addresses), %d with house-number ranges (%d ranges), %d plain'
          % (len(found), len(ents), sum(e['n'] for e in ents), len(ranged), sum(len(e['ranges']) for e in ranged),
             len(ents) - len(ranged)))
    print('left out: %d streets with no road of their name (%d addresses), %d with no typeable key; '
          'listed on the road of their other-language name: %d names (%d addresses)'
          % (len(skipped), sum(s['addresses'] for s in skipped), len(odd), len(other), sum(s['addresses'] for s in other)))
    print('named roads with no address: %d plain rows, %d names with no typeable key' % (len(bare), len(unkeyed)))
    print('links no record can follow over a parcel line: %d (%d addresses)'
          % (len(links.cut), sum(c['addresses'] for c in links.cut)))
    if reach:
        print('addresses farther than %d m from every road of their street, on a street that has one: %d' % (reach, far))
    print('settlements: %s' % ', '.join('%s %d' % kv for kv in per.most_common(25)))
    print('%s %d B (factory %d B), %d keys, %d name rows, %d name blocks%s'
          % (name, len(out), len(factory), len(keys), sum(len(e.get('ranges', [1])) for e in ents), len(blocks),
             ', packed' if packed else ''))


if __name__ == '__main__':
    main()
