#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A country's area tree from OSM: its administrative units by their official codes, and the
places in each lowest unit (icode_rebuild.py writes it into ICODE001.DAT and ICADMnnn.DAT).

Each tier under the country is the boundary relations of one admin_level that carry the
code tag ([addr.tree] code, Poland: teryt:terc); a unit sits under the one whose code starts
with the first `prefix` characters of its own. The places (place=city/town/village nodes)
go to the lowest unit whose boundary holds them; the places of one name in a unit are one
row (as on the 2011 card; with [addr.tree] merge_km, only those within that distance) that
keeps every namesake's position after its own ([name, lat, lon, lat2, lon2, ...]), and a unit with none gets one row of its own name at the
middle of its places of any kind. Names are written as the 2011 card spells them: capitals,
no diacritics (L for Ł), with each tier's patterns ([addr.tree] tiers: strip, a regular
expression removed, format), and a twin suffix for a unit whose name another unit under the
same parent shares (Poland: the rural gmina STARGARD (GMINA) beside the town STARGARD).

    tree_osm.py PBF OUT.json --profile profiles/poland.toml
"""
import argparse
import collections
import json
import math
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def fold(s):
    """The card's spelling: capitals without diacritics."""
    s = (s or '').replace('ł', 'l').replace('Ł', 'L')
    return unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().upper().strip()


def own_spelling(name):
    """Another language's name as the card writes it: capitals, Latin-1 letters kept
    (CRACÓVIA, BELGIË), any other letter without its accent (L for Ł)."""
    out = []
    for ch in (name or '').replace('ł', 'l').replace('Ł', 'L').upper():
        try:
            ch.encode('latin-1')
            out.append(ch)
        except UnicodeEncodeError:
            out.append(unicodedata.normalize('NFKD', ch).encode('ascii', 'ignore').decode())
    return ''.join(out).strip()


def spelled(name):
    """The name in capitals with its own letters (ŁÓDŹ): what a card with list_letters shows."""
    return unicodedata.normalize('NFC', name or '').upper().strip()


def spelled_like(name, folded, tier=None):
    """spelled(name) cut and formatted as unit_name/fold cut `folded`, or None where it does
    not fold to `folded` letter for letter (nothing to show then but the folded name)."""
    d = spelled(name)
    f = ''.join(c if c.isascii() else fold(c) for c in d)
    if len(f) != len(d):
        return None
    for pat in (tier or {}).get('strip', []):
        m = re.search(pat, f)
        if m:
            f, d = f[:m.start()] + f[m.end():], d[:m.start()] + d[m.end():]
    f, d = f.strip(), d.strip()
    if tier:
        f, d = tier.get('format', '{name}').format(name=f), tier.get('format', '{name}').format(name=d)
    return d if f == folded and d != folded else None


def unit_name(name, tier):
    n = fold(name)
    for pat in tier.get('strip', []):
        n = re.sub(pat, '', n).strip()
    return tier.get('format', '{name}').format(name=n)


def build_spec(units, places, cfg):
    """units [(level, code, name)], places [(kind, name, lat, lon, lowest unit code)] → the
    nested spec icode_rebuild.py reads."""
    tiers, prefix = cfg['tiers'], cfg['prefix']
    kinds = cfg.get('places', ['city', 'town', 'village'])
    # The EU 2011 card never has two settlements of one name under one gmina (0 of its 25,980
    # Polish settlement rows), while OSM has 2,441 such groups (5,504 places; nearest namesake
    # median 3.5 km, a quarter over 6 km). So by default places of one name in a unit are one
    # row, at the highest-ranked of them; merge_km keeps those farther apart as rows of their own.
    merge = cfg.get('merge_km', math.inf)
    twin = cfg.get('twin', {})
    names = [{} for _ in tiers]
    shown = [{} for _ in tiers]               # code: the name with its own letters, where it differs
    for level, code, name in units:
        for t, tier in enumerate(tiers):
            if str(level) == str(tier['level']) and len(code) >= prefix[t]:
                names[t][code[:prefix[t]]] = n = unit_name(name, tier)
                d = spelled_like(name, n, tier)
                if d:
                    shown[t][code[:prefix[t]]] = d
    # a twin suffix where a parent holds two units of one name
    for t in range(1, len(tiers)):
        byp = collections.defaultdict(list)
        for code in names[t]:
            byp[code[:prefix[t - 1]]].append(code)
        for codes in byp.values():
            count = collections.Counter(names[t][c] for c in codes)
            for c in codes:
                if count[names[t][c]] > 1 and twin and t == len(tiers) - 1 and c.endswith(tuple(twin.get('code_end', ''))):
                    names[t][c] += twin['suffix']
                    if c in shown[t]:
                        shown[t][c] += twin['suffix']
    rank = {k: i for i, k in enumerate(kinds)}
    rows = collections.defaultdict(list)
    middle = collections.defaultdict(list)
    langs = cfg.get('languages', {})          # frame language code: OSM name:xx suffix
    translate = set(cfg.get('translate', []))
    own = {}                                  # (unit code, folded name): {frame language: name}
    place_shown = {}                          # (unit code, folded name): the name with its own letters
    for kind, name, lat, lon, code, *more in sorted(places, key=lambda p: rank.get(p[0], len(kinds))):
        if not code or not name:
            continue
        if kind in translate and more and more[0]:
            got = {int(k): own_spelling(more[0][v]) for k, v in langs.items() if more[0].get(v)}
            got = {k: v for k, v in got.items() if v and fold(v) != fold(name)}     # not Łódź as LÓDZ
            if got:
                own.setdefault((code, fold(name)), got)
        middle[code].append((lat, lon))
        if kind not in rank:
            continue
        n = fold(name)
        same = next((r for r in rows[code] if r[0] == n and math.hypot((r[1] - lat) * 111.2, (r[2] - lon) * 111.2
                                                                        * math.cos(math.radians(lat))) < merge), None)
        if same is not None:
            same += [round(lat, 6), round(lon, 6)]      # one row, every namesake's position kept on it
            continue
        rows[code].append([n, round(lat, 6), round(lon, 6)])
        d = spelled_like(name, n)
        if d:
            place_shown.setdefault((code, n), d)
    spec, own_rows, spell = {}, [], []
    low = len(tiers) - 1
    for code, n in sorted(names[low].items()):
        parents = [names[t].get(code[:prefix[t]]) for t in range(low)]
        if None in parents:
            continue
        here = rows.get(code)
        if not here:
            m = middle.get(code) or [(None, None)]
            lat = None if m[0][0] is None else round(sum(a for a, _ in m) / len(m), 6)
            lon = None if m[0][0] is None else round(sum(b for _, b in m) / len(m), 6)
            here = [[n[:-len(twin['suffix'])] if twin and n.endswith(twin['suffix']) else n, lat, lon]]
        node = spec
        for p in parents:
            node = node.setdefault(p, {})
        node[n] = sorted(here)
        # the names with their own letters (ŁÓDŹ for LODZ), by names path
        codes = [code[:prefix[t]] for t in range(low)] + [code]
        for t, c in enumerate(codes):
            if c in shown[t]:
                spell.append([parents[:t] + ([n] if t == low else [parents[t]]), shown[t][c]])
        for row in here:
            d = place_shown.get((code, row[0]))
            if d:
                spell.append([parents + [n, row[0]], d])
        # a place known by its own name in other languages (BRESLAU, CRACOVIE): the place,
        # and the gmina and county named like it
        for row in here:
            got = own.get((code, row[0]))
            if not got:
                continue
            own_rows.append([parents + [n, row[0]], got])
            if n == row[0]:
                own_rows.append([parents + [n], got])
            if parents[-1] == row[0]:
                own_rows.append([parents, got])
    if spell:
        seen = {}
        for path, d in spell:
            seen.setdefault(tuple(path), d)
        spec['_spell'] = [[list(p), d] for p, d in sorted(seen.items())]
    if langs:
        spec['_names'] = own_rows        # other languages come from OSM, even where none is named
    return spec


def read_osm(pbf, cfg):
    """(units, places) from a .osm.pbf: the coded boundary relations and the place nodes,
    each place with the code of the lowest unit holding it."""
    import osmium
    import osmium.filter
    import osmium.geom
    import osmium.osm
    import shapely
    from addr_sources import MunicipalityLookup
    from shapely.geometry import MultiPolygon, Polygon
    tag, lowest = cfg['code'], str(cfg['tiers'][-1]['level'])
    levels = {str(t['level']) for t in cfg['tiers']}
    units, polys, places = [], [], []
    fac = osmium.geom.WKBFactory()
    kf = osmium.filter.KeyFilter('admin_level')
    for o in osmium.FileProcessor(pbf).with_areas(kf).with_filter(kf):
        if not isinstance(o, osmium.osm.Area) or o.from_way():
            continue
        t = o.tags
        lv = t.get('admin_level')
        if t.get('boundary') != 'administrative' or lv not in levels or not t.get(tag):
            continue
        units.append((lv, t[tag], t.get('name')))
        if lv == lowest:
            g = shapely.from_wkb(fac.create_multipolygon(o))
            if not g.is_valid:
                g = shapely.make_valid(g)
            parts = (g,) if isinstance(g, (Polygon, MultiPolygon)) else shapely.get_parts(g)
            polys.extend((t[tag], p) for p in parts if isinstance(p, (Polygon, MultiPolygon)) and not p.is_empty)
    pf = osmium.filter.KeyFilter('place')
    for n in osmium.FileProcessor(pbf, osmium.osm.NODE).with_filter(pf):
        if not isinstance(n, osmium.osm.Node):
            continue
        t = n.tags
        other = {v: t.get('name:' + v) for v in cfg.get('languages', {}).values()} \
            if t.get('place') in cfg.get('translate', []) else None
        places.append((t.get('place'), t.get('name'), n.location.lat, n.location.lon, other))
    keys = MunicipalityLookup(polys).lookup([p[2] for p in places], [p[3] for p in places])
    return units, [p[:4] + (k, p[4]) for p, k in zip(places, keys)]


def main(argv):
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('pbf')
    ap.add_argument('out')
    ap.add_argument('--profile', required=True, help='a profile with [addr.tree]')
    a = ap.parse_args(argv)
    import clarion_profile
    cfg = clarion_profile.load(a.profile).raw['addr']['tree']
    units, places = read_osm(a.pbf, cfg)
    spec = build_spec(units, places, cfg)
    with open(a.out, 'w') as f:
        json.dump(spec, f, ensure_ascii=False)
    level, counts = [{k: v for k, v in spec.items() if not k.startswith('_')}], []
    for _ in cfg['tiers']:
        level = [v for d in level for v in d.values()]
        counts.append(len(level))
    print('%s: units per tier %s; %d places' % (a.out, ' / '.join(map(str, counts)), sum(len(x) for x in level)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
