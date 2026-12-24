#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Highway ways of an OSM extract as JSON for rd_build.py, lev_roads.py and lev_build.py.

    osm_roads.py PBF OUT.json [--public] [--relations ID,ID | --box lon0,lat0,lon1,lat1]
                 [--buffer METRES] [--turns TURNS_ALL.json TURNS_OUT.json] [--ramp-names] [--country N]
                 [--cut-at-border [--ferry-water]]

--public keeps drivable public roads, named service roads included, nothing closed to cars or
tagged as an area. A route=ferry way that takes cars (motor_vehicle, motorcar or vehicle = yes,
or ferry=<road class>, and no access tag against cars) is kept too, as the synthetic highway
class 'ferry'. --relations/--box clip ways to a region, grown by
--buffer, adding a point at each crossing so two ways sharing a point still share it after
clipping. Only the ends of a way are cut: one that leaves the region and comes back is kept
whole in between, and so is the pier a ferry lands on. --turns keeps the restrictions of osm_turns.py's output whose ways both survive.
--ramp-names names unnamed *_link ways after the road they lead to. --country N writes the
ISO 3166 number on every way, for a cell built from the roads of several countries. With
--cut-at-border every way ends at the region edge, bridges, tunnels and ferries too, and one
that leaves and comes back is cut both times: the neighbour's road set has the rest.
--ferry-water adds a ferry's stretches past the edge, marked "water" and with no country:
roads_join.py keeps those that cross waters no listed country owns between two that are."""
import collections, json, math, sys
from dataclasses import dataclass, field

KEEP = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential',
        'living_street', 'service', 'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link'}


CAR_FERRY = ('motor_vehicle', 'motorcar', 'vehicle')


def ferry_hw(tags):
    """A route=ferry way that takes cars, as the synthetic highway class 'ferry' (not in KEEP,
    since it carries no highway tag of its own), or None.

    It takes cars when a vehicle tag says yes or `ferry` gives it a road class, and no access
    tag shuts cars out."""
    if tags.get('route') != 'ferry' or closed_to_cars(tags): return None
    if any(tags.get(k) == 'yes' for k in CAR_FERRY) or tags.get('ferry') in DRIVE: return 'ferry'
    return None


def all_ways(pbf):
    import osmium
    out = []
    class H(osmium.SimpleHandler):
        def way(self, w):
            hw = w.tags.get('highway') or ferry_hw(w.tags)
            if hw not in KEEP and hw != 'ferry': return
            pts = [(n.lon, n.lat) for n in w.nodes if n.location.valid()]
            if len(pts) < 2: return
            out.append(dict(id=w.id, hw=hw, name=w.tags.get('name'), ref=w.tags.get('ref'),
                            oneway=w.tags.get('oneway'), junction=w.tags.get('junction'), dir=oneway(w.tags),
                            maxspeed=w.tags.get('maxspeed'), nodes=pts))
            if w.tags.get('int_ref'): out[-1]['int_ref'] = w.tags.get('int_ref')
            d = dest_tags(w.tags)
            if d: out[-1]['dest'] = d
            d = lane_tags(w.tags)
            if d: out[-1]['lane'] = d
    H().apply_file(pbf, locations=True)
    inherit_dest(out)
    return out


DRIVE = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential',
         'living_street', 'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link'}
SERVICE_NOT = {'parking_aisle', 'driveway', 'drive-through', 'parking'}
NOCAR = {'no', 'private'}
OPEN = {'yes', 'designated', 'permissive'}
ACCESS = ('motorcar', 'motor_vehicle', 'vehicle', 'access')   # OSM's access hierarchy, most specific first


def closed_to_cars(tags):
    """Whether the access tags shut cars out: the most specific tag that says yes or no decides."""
    for k in ACCESS:
        v = tags.get(k)
        if v in NOCAR: return True
        if v in OPEN: return False
    return False


def keep(tags, hw=None):
    """Why a way is left out, or None to keep it."""
    if hw is None: hw = tags.get('highway')
    if hw == 'service':
        if not tags.get('name'): return 'service, unnamed'
        if tags.get('service') in SERVICE_NOT: return 'service=' + tags['service']
    elif hw == 'ferry':
        pass   # ferry_hw has let it through
    elif hw not in DRIVE:
        return 'not a road class'
    if closed_to_cars(tags):
        return 'closed to cars'
    if tags.get('area') == 'yes': return 'area'
    return None


DEST = ('destination', 'destination:ref', 'destination:int_ref', 'destination:ref:to', 'destination:street',
        'junction:ref')


def dest_tags(t):
    """The signpost tags of a way, or None; rd_build --signposts turns them into section 4."""
    d = {k: t[k] for k in DEST if k in t}
    return d or None


LANE = ('lanes', 'turn:lanes', 'turn:lanes:forward', 'turn:lanes:backward')


def lane_tags(t):
    """The lane tags of a way, or None; rd_build --signposts turns them into lane guidance."""
    d = {k: t[k] for k in LANE if k in t}
    return d if any(k.startswith('turn') for k in d) else None


def _travel_start(w):
    """The node a way departs from in its travel direction (reversed for oneway=-1)."""
    return tuple(w['nodes'][-1] if w.get('dir', 0) == -1 else w['nodes'][0])


def _travel_end(w):
    """The node a way arrives at in its travel direction (reversed for oneway=-1)."""
    return tuple(w['nodes'][0] if w.get('dir', 0) == -1 else w['nodes'][-1])


def inherit_dest(ways):
    """Give an untagged link way the destination of the one tagged link way it feeds into,
    walking back along link-only chains up to four hops, so the sign stands where the ramp
    leaves the road rather than at a split further down. Returns how many ways gained one."""
    at_end = {}
    for w in ways:
        if w['hw'].endswith('_link'): at_end.setdefault(_travel_end(w), []).append(w)
    gained = 0
    for w in [w for w in ways if w['hw'].endswith('_link') and w.get('dest')]:
        cur = w
        for _ in range(4):
            feeders = [f for f in at_end.get(_travel_start(cur), []) if f is not cur]
            if len(feeders) != 1 or feeders[0].get('dest') or feeders[0].get('dir', 0) < 0: break
            feeders[0]['dest'] = w['dest']; gained += 1; cur = feeders[0]
    return gained


def oneway_dir(ow, junction, hw):
    """1 one-way along the way, -1 against it, 0 both ways, from the raw tag values. The
    legacy bool form of `ow` (no junction/-1 info left) is read as oneway=yes/absent."""
    if isinstance(ow, bool): return 1 if ow else 0
    if ow in ('yes', '1', 'true'): return 1
    if ow == '-1': return -1
    if ow is not None: return 0
    if junction in ('roundabout', 'circular'): return 1
    if hw in ('motorway', 'motorway_link'): return 1
    return 0


def oneway(tags):
    """1 one-way along the way, -1 against it, 0 both ways."""
    return oneway_dir(tags.get('oneway'), tags.get('junction'), tags.get('highway'))


LINK = {'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link'}
CLASS_RANK = ['motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified',
              'residential', 'living_street', 'service']


def _class_rank(hw):
    base = hw[:-5] if hw in LINK else hw
    return CLASS_RANK.index(base) if base in CLASS_RANK else len(CLASS_RANK)


def _reachable(way, point, away):
    """True if `point` is an end of `way` and it can be driven past that end: away from it
    (`away=True`, for leads-to) or into it from the other end (`away=False`, for trails-from).
    A two-way way always qualifies."""
    d = way.get('dir', 0)
    if tuple(way['nodes'][0]) == point: return d != (-1 if away else 1)
    if tuple(way['nodes'][-1]) == point: return d != (1 if away else -1)
    # OSM often leaves a road unsplit where a ramp joins; it runs both into and out of an interior node
    return point in map(tuple, way['nodes'])


def _chain(way, end, idx, visited, away):
    """Named roads reached by walking the chain of links from one end of `way`, either
    onward in its travel direction (`away=True`) or backward against it (`away=False`)."""
    point = tuple(way['nodes'][end])
    visited = visited | {way['id']}
    found = []
    for other in idx.get(point, ()):
        if other['id'] in visited or not _reachable(other, point, away): continue
        if other['hw'] in LINK:
            if tuple(other['nodes'][0]) == point: nxt = (-1,)
            elif tuple(other['nodes'][-1]) == point: nxt = (0,)
            else:
                d = other.get('dir', 0)
                nxt = (0, -1) if d == 0 else (-1,) if (d == 1) == away else (0,)
            for e in nxt: found.extend(_chain(other, e, idx, visited, away))
        elif other.get('name'):
            found.append((other['name'], other['hw']))
    return found


def _leads_to(way, end, idx, visited):
    """Named roads reached by walking the chain of links onward from one end of `way`."""
    return _chain(way, end, idx, visited, away=True)


def _trails_from(way, end, idx, visited):
    """Named roads that could have driven into one end of `way`, walking the link chain back."""
    return _chain(way, end, idx, visited, away=False)


def _pick(candidates):
    """Best of several leads-to candidates: higher road class first, then the most common name, then alphabetical."""
    if not candidates: return None
    best = min(_class_rank(hw) for _, hw in candidates)
    names = [n for n, hw in candidates if _class_rank(hw) == best]
    counts = collections.Counter(names)
    top = max(counts.values())
    return sorted(n for n, c in counts.items() if c == top)[0]


def ramp_name(way, idx):
    """A link way's name: its own, else the road it leads to (the oneway direction, both
    ends tried on a two-way link), else the road it trails from."""
    if way.get('name') or way['hw'] not in LINK: return way.get('name')
    d = way.get('dir', 0)
    ends = (-1,) if d == 1 else (0,) if d == -1 else (0, -1)
    name = _pick([c for e in ends for c in _leads_to(way, e, idx, set())])
    if name or d == 0: return name
    return _pick(_trails_from(way, 0 if ends[0] == -1 else -1, idx, set()))


def name_ramps(ways):
    """Set a name on every unnamed link way in `ways` that the rule above can name."""
    idx = collections.defaultdict(list)
    for w in ways:
        for p in w['nodes']: idx[tuple(p)].append(w)
    for w in ways:
        if w['hw'] in LINK and not w.get('name'):
            name = ramp_name(w, idx)
            if name: w['name'] = name


def cut(pts, inside, cross):
    """Every stretch of a polyline inside the region, each ending on the edge where it leaves.
    For a region whose neighbour is built too: what lies beyond is the neighbour's."""
    runs, run = [], None
    for i, p in enumerate(pts):
        if inside(p):
            if run is None:
                run = [cross(pts[i - 1], p)] if i else []
                if run and run[0] == p: run = []      # the point is on the edge itself
            run.append(p)
        elif run is not None:
            q = cross(pts[i - 1], p)
            if q != run[-1]: run.append(q)
            runs.append(run); run = None
    if run: runs.append(run)
    return [r for r in runs if len(r) >= 2]


def clip(pts, inside, cross, landing=()):
    """A polyline from its first inside point to its last, as a list of at most one run;
    cross(a, b) gives the crossing point of segment a-b. A stretch outside between two inside
    points stays: the way comes back, so it is a causeway over water the region leaves out.
    A point in `landing` counts as inside, and a way that ends its run there is cut at it."""
    ins = [i for i, p in enumerate(pts) if p in landing or inside(p)]
    if not ins: return []
    a, b = ins[0], ins[-1]
    run = ([cross(pts[a - 1], pts[a])] if a and pts[a] not in landing else []) + list(pts[a:b + 1])
    if b + 1 < len(pts) and pts[b] not in landing: run.append(cross(pts[b], pts[b + 1]))
    return [run] if len(run) >= 2 else []


@dataclass
class RegionNames:
    names: dict[int, str | None] = field(default_factory=dict)

REGION = RegionNames()   # relation id to name, filled by region() for --relations

def region(pbf, relations=None, box=None, buffer_m=0.0):
    import shapely
    from shapely.ops import unary_union
    if not box and not relations:
        raise ValueError('region needs a box or relation ids')
    if box:
        g = shapely.box(*box)
    else:
        import osmium, shapely.wkb
        import osmium.geom
        fab = osmium.geom.WKBFactory(); found = {}
        class H(osmium.SimpleHandler):
            def area(self, a):
                if not a.from_way() and a.orig_id() in relations:
                    found[a.orig_id()] = (a.tags.get('name'), shapely.wkb.loads(fab.create_multipolygon(a), hex=True))
        H().apply_file(pbf, locations=True)
        missing = set(relations or ()) - set(found)
        if missing: raise SystemExit('relations not found as areas: %s' % sorted(missing))
        g = unary_union([v[1] for v in found.values()])
        REGION.names = {k: v[0] for k, v in found.items()}
    if buffer_m:
        k = math.cos(math.radians((g.bounds[1] + g.bounds[3]) / 2))
        g = _squeeze(_squeeze(g, k).buffer(buffer_m / 111320, 4), 1 / k)
    return g


def _squeeze(g, k):
    """g with every longitude times k, so a degree east is as long as a degree north."""
    from shapely.affinity import scale
    return scale(g, xfact=k, yfact=1, origin=(0, 0))


def predicates(g):
    import shapely
    from shapely.geometry import LineString, Point
    shapely.prepare(g); edge = g.boundary
    # a point on the edge counts as inside: a bridge can start and end on coastline nodes
    def inside(p): return bool(shapely.intersects_xy(g, p[0], p[1]))
    def cross(a, b):
        x = LineString([a, b]).intersection(edge)
        pts = [x] if x.geom_type == 'Point' else list(getattr(x, 'geoms', []))
        pts = [q for q in pts if q.geom_type == 'Point'] or [Point((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)]
        q = min(pts, key=lambda q: (q.x - a[0]) ** 2 + (q.y - a[1]) ** 2)
        return (q.x, q.y)
    return inside, cross


FERRY_SNAP_M = 50   # a ferry's harbour node sits right at the coastline the admin polygon
                    # draws (measured within 1 m on Herjolfur's three endpoints); point-in-
                    # polygon alone calls that outside, so snap it in by a short, fixed distance


def _near(g, p, buffer_m):
    """True if point p is within buffer_m (metres) of region g."""
    import shapely
    k = math.cos(math.radians(p[1]))
    d = g.distance(shapely.geometry.Point(p)) * 111320    # true metres lie between d * k and d
    if d <= buffer_m or d * k > buffer_m:
        return d <= buffer_m
    return _squeeze(g, k).distance(shapely.geometry.Point(p[0] * k, p[1])) * 111320 <= buffer_m


LANDING_M = 500   # a pier is shorter; a ferry over a border river must not pull in the far bank's roads


def _metres(a, b):
    k = math.cos(math.radians(a[1]))
    return math.hypot((a[0] - b[0]) * k, a[1] - b[1]) * 111320


def landings(ways, inside):
    """The points outside the region on the shortest road from a ferry's end to the region,
    for every ferry end within LANDING_M of it by road. `ways` are (points, highway class)."""
    import heapq
    ends = {p for pts, hw in ways if hw == 'ferry' for p in (pts[0], pts[-1]) if not inside(p)}
    if not ends: return set()
    adj, out = collections.defaultdict(list), {}
    for pts, hw in ways:
        if hw == 'ferry': continue
        o = [not inside(p) for p in pts]
        for i in range(len(pts) - 1):
            if o[i] or o[i + 1]:
                d = _metres(pts[i], pts[i + 1])
                adj[pts[i]].append((pts[i + 1], d)); adj[pts[i + 1]].append((pts[i], d))
                out[pts[i]], out[pts[i + 1]] = o[i], o[i + 1]
    found = set()
    for end in ends & set(adj):
        best, before, heap = {end: 0.0}, {}, [(0.0, end)]
        while heap:
            d, p = heapq.heappop(heap)
            if d > best[p]: continue
            if not out[p]:
                while p in before: p = before[p]; found.add(p)
                break
            for q, m in adj[p]:
                if d + m <= LANDING_M and d + m < best.get(q, 1e18):
                    best[q] = d + m; before[q] = p; heapq.heappush(heap, (d + m, q))
    return found


def way_runs(pts, tags, hw, inside, cross, g=None, landing=(), at_border=False):
    """The pieces of one way that go into the output, and a word for the tally (or None).
    at_border: nothing is kept whole past the edge, as the factory cuts a bridge and a ferry
    where two countries meet (Øresund, 2014 QY7 card: 2 of 2 carriageways, 2 of 2 ferries)."""
    if at_border:
        runs = cut(pts, inside, cross)
        return runs, None if runs == [pts] else 'cut at the border' if runs else 'outside'
    # a ferry crosses open water no admin polygon covers; keep it whole once either harbour
    # end is close enough to the region or lands on a pier that reaches it
    if hw == 'ferry' and g is not None and (pts[0] in landing or pts[-1] in landing or
                                            _near(g, pts[0], FERRY_SNAP_M) or _near(g, pts[-1], FERRY_SNAP_M)):
        return [pts], 'ferry kept whole'
    runs = clip(pts, inside, cross, landing)
    if not runs: return [], 'outside'
    if runs == [pts]: return runs, None
    # a tunnel or bridge can leave every municipality (a fjord floor), so keep it whole
    if tags.get('tunnel') not in (None, 'no') or tags.get('bridge') not in (None, 'no'):
        return [pts], 'tunnel or bridge kept whole'
    return runs, 'clipped at the boundary'


def water_runs(pts, inside, cross):
    """The stretches of a polyline outside the region, each ending on the edge: what cut leaves."""
    return cut(pts, lambda p: not inside(p), cross)


def select(pbf, inside, cross, public=True, g=None, at_border=False, water=False):
    import collections, osmium
    out, why, found = [], collections.Counter(), []
    class H(osmium.SimpleHandler):
        def way(self, w):
            t = w.tags
            hw = t.get('highway') or ferry_hw(t)
            if hw is None: return
            r = keep(t, hw) if public else (None if hw in KEEP or hw == 'ferry' else 'not a road class')
            if r: why[r] += 1; return
            found.append((w.id, dict(t), hw, [(n.lon, n.lat) for n in w.nodes if n.location.valid()]))
    H().apply_file(pbf, locations=True)
    # the piers need every way at once, so the cut waits until the file is read
    landing = landings([(pts, hw) for _, _, hw, pts in found if pts], inside) if g is not None and not at_border else set()
    if landing: why['pier points kept'] = len(landing)
    for wid, t, hw, pts in found:
        runs, note = way_runs(pts, t, hw, inside, cross, g, landing, at_border)
        if note: why[note] += 1
        # a ferry's stretches past the edge go along marked, for roads_join.py to keep or drop
        wet = water_runs(pts, inside, cross) if water and at_border and hw == 'ferry' and len(pts) >= 2 else []
        if wet: why['ferry stretches past the border'] += len(wet)
        if not runs and not wet: continue
        ow = oneway(t); d = dest_tags(t); ln = lane_tags(t)
        for r in runs + wet:
            out.append(dict(id=wid, hw=hw, name=t.get('name'), ref=t.get('ref'),
                            oneway=t.get('oneway'), junction=t.get('junction'),
                            dir=ow, maxspeed=t.get('maxspeed'), nodes=[list(p) for p in r]))
            if any(r is x for x in wet): out[-1]['water'] = True
            if t.get('int_ref'): out[-1]['int_ref'] = t['int_ref']    # Finland: ref=29, int_ref=E 4
            if d: out[-1]['dest'] = d
            if ln: out[-1]['lane'] = ln
    why['destination inherited by a feeder link'] = inherit_dest(out)
    return out, why


def main(argv):
    pbf, dest = argv[0], argv[1]
    rel = box = None; buf = 0.0; turns = None
    if '--relations' in argv: rel = {int(v) for v in argv[argv.index('--relations') + 1].split(',')}
    if '--box' in argv: box = [float(v) for v in argv[argv.index('--box') + 1].split(',')]
    if '--buffer' in argv: buf = float(argv[argv.index('--buffer') + 1])
    country = int(argv[argv.index('--country') + 1]) if '--country' in argv else None
    if '--turns' in argv: i = argv.index('--turns'); turns = argv[i + 1], argv[i + 2]
    if '--public' not in argv and not (rel or box):
        ways = all_ways(pbf)
        if '--ramp-names' in argv: name_ramps(ways)
        json.dump(ways, open(dest, 'w')); print('ways', len(ways))
        return
    g = None
    if rel or box:
        g = region(pbf, rel, box, buf)
        inside, cross = predicates(g)
        print('region bounds %.4f %.4f %.4f %.4f' % g.bounds)
        for k, v in sorted(REGION.names.items()): print('  relation %d %s' % (k, v))
    else:
        inside, cross = (lambda p: True), None
    ways, why = select(pbf, inside, cross, public='--public' in argv, g=g, at_border='--cut-at-border' in argv,
                       water='--ferry-water' in argv)
    if '--ramp-names' in argv: name_ramps(ways)
    if country:
        for w in ways:
            if not w.get('water'): w['country'] = country
    json.dump(ways, open(dest, 'w'), ensure_ascii=False)
    print('ways %d (%d pieces)' % (len({w['id'] for w in ways}), len(ways)))
    for k, v in why.most_common(): print('  %-26s %d' % (k, v))
    if turns:
        ids = {w['id'] for w in ways}
        t = [r for r in json.load(open(turns[0])) if r['from'] in ids and r['to'] in ids]
        json.dump(t, open(turns[1], 'w'))
        print('turn restrictions %d' % len(t))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
