#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The speed a road with no posted limit is counted at, by country, zone and surface.

A profile's [roads.assumed_speeds] table, in km/h:

    [roads.assumed_speeds]
    town = 50
    paved = 90                                  # outside town
    unpaved = 80                                # outside town
    untagged_unpaved = ["tertiary"]             # classes where no surface tag means unpaved
    class = { motorway = 100, track = 30 }      # a number, or a table of town, paved, unpaved

It covers trunk to unclassified, and any class `class` names; the rest keep rd_encode's
class speeds. The assumed speed times the road and never reaches a speed-limit sign.

[roads] avoid_4wd_roads = true marks the ways tagged 4wd_only, which rd_build then times slowly
(rd_encode.AVOID_KMH) even where a limit is posted.

Town is OSM's own zone tag where there is one, else TOWN_STREETS residential streets within
TOWN_METRES of the way's middle, or the middle inside a built-up landuse area."""
import math, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rd_encode

GOVERNED = ('trunk', 'primary', 'secondary', 'tertiary', 'unclassified')
CLASSES = frozenset(rd_encode.SPEED_KMH) - {'secondary_unnumbered', 'secondary_unnumbered_link'}
ZONES = ('town', 'paved', 'unpaved')
STREETS = ('residential', 'living_street')
BUILT_UP = ('residential', 'commercial', 'industrial', 'retail')
TOWN_STREETS, TOWN_METRES = 4, 250
METRES_PER_DEGREE = 111195
FOUR_WHEEL = ('yes', 'recommended')      # values of 4wd_only
PAVED = {'paved', 'asphalt', 'concrete', 'concrete:plates', 'concrete:lanes', 'paving_stones', 'chipseal',
         'sett', 'cobblestone', 'unhewn_cobblestone', 'metal', 'metal_grid', 'wood'}
UNPAVED = {'unpaved', 'gravel', 'fine_gravel', 'compacted', 'dirt', 'ground', 'earth', 'sand', 'rock', 'rocks',
           'pebblestone', 'grass', 'grass_paver', 'mud', 'woodchips', 'stones', 'snow', 'ice'}
ZONE_KEYS = ('maxspeed:type', 'source:maxspeed', 'zone:maxspeed', 'maxspeed')


def check(table):
    """The [roads.assumed_speeds] table, or None without one; SystemExit says what is wrong."""
    def bad(why):
        raise SystemExit('[roads.assumed_speeds] %s' % why)

    def speed(v, key):
        if type(v) is not int or not 1 <= v <= 200:
            bad('%s must be a whole number of km/h from 1 to 200, not %r' % (key, v))

    if table is None: return None
    if not isinstance(table, dict): bad('must be a table')
    extra = set(table) - {*ZONES, 'untagged_unpaved', 'class'}
    if extra: bad('has no key %s' % ', '.join(sorted(extra)))
    for key in ZONES:
        if key not in table: bad('needs %s' % key)
        speed(table[key], key)
    untagged = table.get('untagged_unpaved', [])
    if not isinstance(untagged, list) or any(c not in CLASSES for c in untagged):
        bad('untagged_unpaved must be a list of road classes, not %r' % (untagged,))
    classes = table.get('class', {})
    if not isinstance(classes, dict): bad('class must be a table')
    for hw, v in classes.items():
        if hw not in CLASSES: bad('class names no road class %r' % hw)
        if not isinstance(v, dict):
            speed(v, 'class.%s' % hw)
            continue
        if set(v) - set(ZONES): bad('class.%s takes town, paved and unpaved only' % hw)
        for key, x in v.items(): speed(x, 'class.%s.%s' % (hw, key))
    return table


def covers(table, hw):
    return hw in GOVERNED or hw in table.get('class', {})


def zone_of(tags):
    """What OSM's zone tags say: 'town', 'rural', a zone's own km/h, or None."""
    for key in ZONE_KEYS:
        m = re.fullmatch(r'[A-Z]{2}(?:-[A-Z]+)?:(urban|rural|(?:zone:?)?(\d+))', tags.get(key) or '')
        if not m: continue
        if m[2] is None: return 'town' if m[1] == 'urban' else 'rural'
        if 1 <= int(m[2]) <= 200: return int(m[2])
    return None


def assumed(table, hw, town, surface=None, zone=None):
    """km/h for a covered class. `town` is what the map around the road says."""
    if isinstance(zone, int): return zone
    if zone: town = zone == 'town'
    paved = surface in PAVED or surface not in UNPAVED and hw not in table.get('untagged_unpaved', ())
    key = 'town' if town else 'paved' if paved else 'unpaved'
    own = table.get('class', {}).get(hw, {})
    if not isinstance(own, dict): return own
    return own.get(key, table[key])


def middle(pts):
    """The point half way along a line of (lon, lat)."""
    k = math.cos(math.radians(pts[0][1]))
    steps = [math.hypot((b[0] - a[0]) * k, b[1] - a[1]) for a, b in zip(pts, pts[1:])]
    left = sum(steps) / 2
    for (a, b), d in zip(zip(pts, pts[1:]), steps):
        if d and left <= d:
            return a[0] + (b[0] - a[0]) * left / d, a[1] + (b[1] - a[1]) * left / d
        left -= d
    return pts[0]


def in_town(points, streets, areas):
    """A bool per point (lon, lat). streets: lines of (lon, lat); areas: shapely polygons."""
    import numpy as np, shapely
    pts = np.array(points, dtype=float).reshape(-1, 2)
    near = np.zeros(len(pts), dtype=int)
    inside = np.zeros(len(pts), dtype=bool)
    if areas and len(pts):
        inside[shapely.STRtree(areas).query(shapely.points(pts), predicate='within')[0]] = True
    if streets and len(pts):
        lines = np.array([shapely.LineString(s) for s in streets])
        box = shapely.bounds(lines)
        reach = TOWN_METRES / METRES_PER_DEGREE
        band = np.floor(pts[:, 1])
        for south in np.unique(band):
            # one longitude squeeze per degree of latitude: within 5 m of true at 65 N
            k = math.cos(math.radians(south + 0.5))
            squeeze = lambda c: c * (k, 1)
            here = lines[(box[:, 3] >= south - reach) & (box[:, 1] <= south + 1 + reach)]
            if not len(here): continue
            at = np.flatnonzero(band == south)
            tree = shapely.STRtree(shapely.transform(here, squeeze))
            hit = tree.query(shapely.points(pts[at] * (k, 1)), predicate='dwithin', distance=reach)[0]
            near[at] = np.bincount(hit, minlength=len(at))
    return (near >= TOWN_STREETS) | inside


def read(pbf, wanted):
    """(roads, streets, areas) of the extract: roads are (id, middle, tags) of each highway way
    whose id is in `wanted`."""
    import shapely, osmium, osmium.filter, osmium.geom
    from osmium.osm import Area, Way
    roads, streets, areas = [], [], []
    wkb = osmium.geom.WKBFactory()
    fp = (osmium.FileProcessor(pbf)
          .with_areas(osmium.filter.TagFilter(*[('landuse', v) for v in BUILT_UP]))
          .with_filter(osmium.filter.KeyFilter('highway', 'landuse')))
    for o in fp:
        if isinstance(o, Area):
            if o.tags.get('landuse') in BUILT_UP:
                try: areas.append(shapely.from_wkb(wkb.create_multipolygon(o)))
                except RuntimeError: pass      # a ring the extract cuts off
            continue
        if not isinstance(o, Way): continue
        street = o.tags.get('highway') in STREETS
        take = o.id in wanted and o.tags.get('highway') is not None
        if not (street or take): continue
        pts = [(n.lon, n.lat) for n in o.nodes if n.location.valid()]
        if len(pts) < 2: continue
        if street: streets.append(pts)
        if take: roads.append((o.id, middle(pts), {t.k: t.v for t in o.tags}))
    return roads, streets, areas


def speeds(pbf, table, classes):
    """{way id: km/h} for the ways of `classes`, {way id: class}, that the table covers."""
    classes = {i: hw for i, hw in classes.items() if covers(table, hw)}
    roads, streets, areas = read(pbf, classes)
    town = in_town([r[1] for r in roads], streets, areas)
    return {wid: assumed(table, classes[wid], bool(t), tags.get('surface'), zone_of(tags))
            for (wid, _, tags), t in zip(roads, town)}


def assign(pbf, ways, table, unit='km/h'):
    """Sets 'assumed' on every covered way of a road set that has no posted speed."""
    got = speeds(pbf, table, {w['id']: w['hw'] for w in ways
                              if rd_encode.posted_kmh(w.get('maxspeed'), unit) is None})
    n = 0
    for w in ways:
        if w['id'] in got and rd_encode.posted_kmh(w.get('maxspeed'), unit) is None:
            w['assumed'] = got[w['id']]
            n += 1
    return n


def mark_4wd(pbf, ways):
    """Sets 'avoid' on every road of a road set whose way is tagged 4wd_only."""
    import osmium, osmium.filter
    from osmium.osm import WAY
    ids = {o.id for o in osmium.FileProcessor(pbf, WAY).with_filter(osmium.filter.KeyFilter('4wd_only'))
           if o.tags.get('4wd_only') in FOUR_WHEEL}
    n = 0
    for w in ways:
        if w['id'] in ids and w['hw'] != 'ferry':
            w['avoid'] = True
            n += 1
    return n


def apply(profile, pbf, ways):
    """The road steps' --profile: what the profile says about speeds, nothing where it is silent."""
    import clarion_profile
    P = clarion_profile.load(profile)
    if P.assumed_speeds:
        print('assumed speeds set on %d ways' % assign(pbf, ways, P.assumed_speeds, P.speed_unit))
    if P.avoid_4wd_roads:
        print('4wd-only roads marked to avoid: %d' % mark_4wd(pbf, ways))
