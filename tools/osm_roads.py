#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Highway ways of an OSM extract as JSON for rd_build.py, lev_roads.py and lev_build.py.

    osm_roads.py PBF OUT.json [--public] [--relations ID,ID | --box lon0,lat0,lon1,lat1]
                 [--buffer METRES] [--turns TURNS_ALL.json TURNS_OUT.json] [--ramp-names] [--country N]
                 [--cut-at-border [--ferry-water]] [--cut-off PARTS.json]

--public keeps drivable public roads, named service roads included, nothing closed to cars or
tagged as an area. A route=ferry way that takes cars (motor_vehicle, motorcar or vehicle = yes,
or ferry=<road class>, and no access tag against cars) is kept too, as the synthetic highway
class 'ferry', and with --public so is one whose tags say nothing about cars and which ends
on a kept road at both ends. Where that leaves a road with no way to the rest,
the shortest chain of unnamed service ways and tracks that joins it is kept as well, up to
5 km of them for one cut-off part, or as many km as the part has road when that is more.
Of each such way only the stretch between the part and the net is kept, so the part hangs
on the net at one point. A ferry that ends on such a left-out way is landed the same way:
the shortest of them from its end to a road is kept, up to 5 km.
--cut-off writes every part the filter found off the net, joined or not, with its ways
and the length of that chain in the extract; drive_check.py holds the card against it.
--relations/--box clip ways to a region, grown by
--buffer, adding a point at each crossing so two ways sharing a point still share it after
clipping. Only the ends of a way are cut: one that leaves the region and comes back is kept
whole in between, and so is the pier a ferry lands on. --turns keeps the restrictions of osm_turns.py's output whose ways both survive.
--ramp-names names unnamed *_link ways after the road they lead to. --country N writes the
ISO 3166 number on every way, for a cell built from the roads of several countries.
--profile P sets the speeds P assumes on the ways with no maxspeed, and marks the 4wd-only ways
it avoids (assumed_speeds.py). With
--cut-at-border every way ends at the region edge, bridges, tunnels and ferries too, and one
that leaves and comes back is cut both times: the neighbour's road set has the rest.
--ferry-water adds a ferry's stretches past the edge, marked "water" and with no country:
roads_join.py keeps those that cross waters no listed country owns between two that are."""
import collections, json, math, os, re, sys
from dataclasses import dataclass, field

KEEP = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential',
        'living_street', 'service', 'track', 'road', 'pedestrian',
        'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link'}


CAR_FERRY = ('motor_vehicle', 'motorcar', 'vehicle')


def ferry_hw(tags):
    """A route=ferry way that takes cars, as the synthetic highway class 'ferry' (not in KEEP,
    since it carries no highway tag of its own), or None.

    It takes cars when a vehicle tag says yes or `ferry` gives it a road class, and no access
    tag shuts cars out."""
    if tags.get('route') != 'ferry' or closed_to_cars(tags): return None
    if any(tags.get(k) == 'yes' for k in CAR_FERRY) or tags.get('ferry') in DRIVE: return 'ferry'
    return None


def quiet_ferry(tags):
    """A route=ferry way whose tags say nothing about cars either way."""
    return tags.get('route') == 'ferry' and not tags.get('highway') and not ferry_hw(tags) and not closed_to_cars(tags)


def road_ferries(quiet, net):
    """The indexes of the quiet ferries that end on a kept road at both ends.

    quiet is [(first node, last node)], net the kept ways as joiners() takes them. Of the
    quiet ferries of Norway, Sweden, Finland and Denmark that do, the 2014 QY7 card has 30 of
    39, and 427 of 478 of those tagged for cars; of the ones that end on no road it has 101 of
    941. Mappers draw a car ferry from road to road and a passenger boat from pier to pier."""
    ends = {r for pair in quiet for r in pair}
    hit = {r for refs, _, road in net if road for r in refs if r in ends}
    return [k for k, (a, b) in enumerate(quiet) if a != b and a in hit and b in hit]


def all_ways(pbf, country=None):
    import osmium
    out = []
    class H(osmium.SimpleHandler):
        def way(self, w):
            hw = w.tags.get('highway') or ferry_hw(w.tags)
            if hw not in KEEP and hw != 'ferry': return
            pts = [(n.lon, n.lat) for n in w.nodes if n.location.valid()]
            if len(pts) < 2: return
            out.append(dict(id=w.id, hw=hw, name=w.tags.get('name'), ref=normalize_ref(w.tags.get('ref'), country),
                            oneway=w.tags.get('oneway'), junction=w.tags.get('junction'), dir=oneway(w.tags),
                            maxspeed=w.tags.get('maxspeed'), nodes=pts))
            if w.tags.get('int_ref'): out[-1]['int_ref'] = w.tags.get('int_ref')
            d = dest_tags(w.tags, out[-1], country=country)
            if d: out[-1]['dest'] = d
            d = lane_tags(w.tags)
            if d: out[-1]['lane'] = d
    H().apply_file(pbf, locations=True)
    inherit_dest(out)
    return out


DRIVE = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential',
         'living_street', 'road',
         'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link'}
SERVICE_NOT = {'parking_aisle', 'driveway', 'drive-through', 'parking', 'emergency_access'}
NOCAR = {'no', 'private'}
OPEN = {'yes', 'designated', 'permissive'}
PEDESTRIAN_OPEN = {'yes', 'destination', 'permissive'}
_MINOR_SERVICES = {'parking_aisle', 'driveway', 'drive-through', 'parking'}
_MINOR_PRIVATE_HW = {'service', 'residential', 'unclassified', 'living_street', 'road', 'track'}
ACCESS = ('motorcar', 'motor_vehicle', 'vehicle', 'access')   # OSM's access hierarchy, most specific first


def closed_to_cars(tags):
    """Whether the access tags shut cars out: the most specific tag that says yes or no decides."""
    for k in ACCESS:
        v = tags.get(k)
        if v in NOCAR: return True
        if v in OPEN: return False
    return False


def effective_hw(tags, hw, all_drivable=False):
    """Downgrade driveways/parking aisles/private ways to low-speed service_minor."""
    if not all_drivable:
        return hw
    if hw == 'service' and tags.get('service') in _MINOR_SERVICES:
        return 'service_minor'
    if closed_to_cars(tags) and hw in _MINOR_PRIVATE_HW:
        return 'service_minor'
    return hw


def keep(tags, hw=None, all_drivable=False):
    """Why a way is left out, or None to keep it."""
    if hw is None: hw = tags.get('highway')
    if hw == 'service':
        svc = tags.get('service')
        if svc == 'emergency_access': return 'service=emergency_access'
        if not all_drivable and not tags.get('name'): return 'service, unnamed'
        if not all_drivable and svc in SERVICE_NOT: return 'service=' + svc
    elif hw == 'track':
        if not all_drivable: return 'not a road class'
    elif hw == 'pedestrian':
        if tags.get('motor_vehicle') not in PEDESTRIAN_OPEN and tags.get('motorcar') not in PEDESTRIAN_OPEN:
            return 'pedestrian, no car access'
    elif hw == 'ferry':
        pass   # ferry_hw has let it through
    elif hw not in DRIVE:
        return 'not a road class'
    if not all_drivable and closed_to_cars(tags):
        return 'closed to cars'
    if tags.get('area') == 'yes': return 'area'
    return None


JOIN_CAP_M = 5000    # left-out way a part may always take to reach the net
JOIN_OPEN = OPEN | {'destination', 'customers'}


def within_reach(road, chain, cap: float = JOIN_CAP_M):
    """Whether a cut-off part with `road` metres of road is joined over `chain` metres of left-out way.

    Up to the cap always, and past it while the chain is no longer than the road it joins, so
    a build never takes more track than the road it gains. None is no chain at all."""
    return chain is not None and chain <= max(cap, road)


def joiner(tags, hw):
    """Whether a way the filter leaves out may join a cut-off road to the net.

    A service way or a track, with no access tag that shuts out a car going there, and a
    private road of any class: of the 226 private ways that alone lead to a cut-off part of
    Finland's roads, the 2014 QY7 card has 180 as plain roads on its net and 37 not at all.
    A way tagged no stays out."""
    if tags.get('area') == 'yes': return False
    said = next((tags[k] for k in ACCESS if k in tags), None)
    if said == 'private': return hw in DRIVE or hw in ('service', 'track')
    return hw in ('service', 'track') and (said is None or said in JOIN_OPEN)


def joiners(kept, spare, cap: float = JOIN_CAP_M, every=None, landed=None, land_cap=None):
    """(stretches of spare ways, parts joined, parts still cut off) for the kept net.

    kept is a list of (node ids, metres, is a road), spare one of (node ids, metres along the
    way at each node). The kept ways that share a node form parts; the one with the most road
    is the net. Each other part with a road gets the chain of spare way that reaches the net
    over the fewest metres, when that is within_reach. A chain may run through other parts
    and over kept ferries, and its metres count from the net.

    A stretch is (index into spare, first node, last node) by place in the way: only what
    lies between the part and the first node of the net is kept, so a joined part hangs on
    the net at one node and no chain makes a way through between two places of the net.

    A part is (metres of road, metres of its chain, indices into kept); those still cut off
    come longest first. The chain is None where no spare way leads to the net at all. every,
    a list, takes each part but the net, joined or not: what the extract says, whatever was picked.

    landed, a list, turns on the ferry ends: a kept way that is no road is a ferry, and where
    one ends on no road, the shortest spare way from there to a road is kept too, up to the
    cap. Where it ends on another ferry and no spare way, the line goes on over open water. The stock card lands every ferry on a road (4 loose ends on its Nordic
    tiles, all at the edge of the tiles read). landed takes (metres, or None with no way within
    the cap) per such end. land_cap is the cap for those ways where it is not the parts' cap."""
    import heapq
    import numpy as np
    ways = kept + spare
    n, nk = len(ways), len(kept)
    if not nk: return [], 0, []
    ref = np.fromiter((r for w in ways for r in w[0]), np.int64)
    first = np.r_[0, np.cumsum([len(w[0]) for w in ways])]
    own = np.repeat(np.arange(n), np.diff(first))
    rows = np.unique(np.stack([ref, own], axis=1), axis=0)          # a way lists a node once
    met, times = np.unique(rows[:, 0], return_counts=True)
    met = met[times > 1]                                             # nodes two ways meet at
    if not len(met): met = np.array([-1], np.int64)
    at = np.minimum(np.searchsorted(met, ref), len(met) - 1)
    at[met[at] != ref] = -1                                          # every node of every way: the meeting node it is, or -1
    spare_at = at[first[nk]:] if landed is not None else None
    at = at.tolist(); first = first.tolist()

    part = list(range(nk))
    def find(a):
        while part[a] != a:
            part[a] = part[part[a]]; a = part[a]
        return a
    holder = [-1] * len(met)                                         # a kept way through each meeting node
    for w in range(nk):
        for k in at[first[w]:first[w + 1]]:
            if k < 0: continue
            if holder[k] < 0: holder[k] = w
            else: part[find(w)] = find(holder[k])
    road = collections.Counter()
    for w in range(nk):
        if kept[w][2]: road[find(w)] += kept[w][1]
    if not road: return [], 0, []
    quays = ferry_ends(kept, spare, at, first, spare_at, len(met), land_cap or cap, landed) if spare_at is not None else {}
    net = max(road, key=lambda r: road[r])

    # the search runs over meeting nodes; all those of one part are one place, since a kept way costs nothing
    def place(k): return k if holder[k] < 0 else len(met) + find(holder[k])
    links = collections.defaultdict(list)
    for v in range(nk, n):
        on = [(i, k) for i, k in enumerate(at[first[v]:first[v + 1]]) if k >= 0]
        along = spare[v - nk][1]
        for (i, a), (j, b) in zip(on, on[1:]):
            a, b = place(a), place(b)
            if a == b: continue
            links[a].append((b, along[j] - along[i], v - nk, i, j)); links[b].append((a, along[j] - along[i], v - nk, i, j))
    far = {len(met) + net: 0.0}
    before = {}
    heap = [(0.0, len(met) + net)]
    while heap:
        d, a = heapq.heappop(heap)
        if d > far[a]: continue
        for b, m, v, i, j in links.get(a, ()):
            if d + m < far.get(b, math.inf):
                far[b] = d + m; before[b] = (a, v, i, j); heapq.heappush(heap, (d + m, b))

    members = collections.defaultdict(list)
    for w in range(nk): members[find(w)].append(w)
    parts = {r: (m, far.get(len(met) + r), members[r]) for r, m in road.items() if r != net}
    if every is not None: every += parts.values()
    kept_runs, joined = collections.defaultdict(set), set()
    for v, runs in quays.items(): kept_runs[v] |= runs
    for r, (m, chain, _) in parts.items():
        if not within_reach(m, chain, cap): continue
        a = len(met) + r
        while a in before:
            if a >= len(met): joined.add(a - len(met))    # a part the chain runs through is joined with it
            a, v, i, j = before[a]
            kept_runs[v].add((i, j))
    stretches = []
    for v, runs in kept_runs.items():
        i, j = None, None
        for a, b in sorted(runs):                         # those that meet end to end are one stretch
            if a == j: j = b; continue
            if i is not None: stretches.append((v, i, j))
            i, j = a, b
        stretches.append((v, i, j))
    left = sorted((p for r, p in parts.items() if r not in joined), key=lambda p: -p[0])
    return sorted(stretches), len(parts) - len(left), left


def ferry_ends(kept, spare, at, first, spare_at, n_met, cap, landed):
    """{spare way: {(node, node) by place in the way}} on the shortest way from each loose ferry end to a road.

    at holds, for every node of every way, the meeting node it is or -1; spare_at is its part
    for the spare ways, as an array. One (metres or None) goes to landed for each loose end."""
    import heapq
    import numpy as np
    nk = len(kept)
    has_road, ferries = bytearray(n_met), collections.Counter()
    for w in range(nk):
        ks = at[first[w]:first[w + 1]]
        if kept[w][2]:
            for k in ks:
                if k >= 0: has_road[k] = 1
        else:
            ferries.update(k for k in {ks[0], ks[-1]} if k >= 0)
    # where lines meet on no road it is open water, unless a left-out way is there: then it is a quay
    quay = set(np.unique(spare_at[spare_at >= 0]).tolist())
    loose = [k for k, c in ferries.items() if not has_road[k] and (c == 1 or k in quay)]
    # an end that is no meeting node touches nothing at all
    landed += [None] * sum(1 for w in range(nk) if not kept[w][2] for i in {first[w], first[w + 1] - 1} if at[i] < 0)
    if not loose: return {}
    order = np.argsort(spare_at, kind='stable')
    by_node = spare_at[order]
    base = first[nk]
    way_of = np.searchsorted(np.asarray(first[nk:], np.int64), order + base, side='right') - 1     # index into spare
    runs = collections.defaultdict(set)
    for end in loose:
        best, before, heap, hit = {end: 0.0}, {}, [(0.0, end)], None
        while heap:
            d, k = heapq.heappop(heap)
            if d > best[k]: continue
            if has_road[k]: hit = k; break
            lo, hi = np.searchsorted(by_node, [k, k + 1])
            for pos, v in zip((order[lo:hi] + base).tolist(), way_of[lo:hi].tolist()):
                seg, along, i = at[first[nk + v]:first[nk + v + 1]], spare[v][1], pos - first[nk + v]
                for step in (-1, 1):
                    j = i + step
                    while 0 <= j < len(seg) and seg[j] < 0: j += step
                    if not 0 <= j < len(seg): continue
                    m = d + abs(along[j] - along[i])
                    if m <= cap and m < best.get(seg[j], math.inf):
                        best[seg[j]] = m; before[seg[j]] = (k, v, min(i, j), max(i, j)); heapq.heappush(heap, (m, seg[j]))
        landed.append(None if hit is None else best[hit])
        while hit in before:
            hit, v, i, j = before[hit]
            runs[v].add((i, j))
    return runs


DEST = ('destination', 'destination:ref', 'destination:int_ref', 'destination:ref:to', 'destination:street',
        'junction:ref')


_PT_REF_RE = re.compile(r'^(EN|EM|CM|ER|IC|IP|A|N|M|R|E)[\s-]*(\d.*)$')
_PT_REF_MAP = {'EN': 'N', 'EM': 'M', 'CM': 'M', 'ER': 'R'}
_DEST_REF_KEYS = ('destination:ref', 'destination:int_ref', 'destination:ref:to')


def normalize_ref(val, country=None):
    """Normalize road numbers for QY8 route-shield parsing (country 620 = Portugal)."""
    if not val or country != 620:
        return val
    out = []
    for raw in str(val).split(';'):
        tok = raw.strip()
        if not tok:
            continue
        wrap = len(tok) >= 2 and tok[0] == '(' and tok[-1] == ')'
        inner = tok[1:-1].strip() if wrap else tok
        m = _PT_REF_RE.match(inner)
        if m:
            inner = _PT_REF_MAP.get(m.group(1), m.group(1)) + m.group(2)
            tok = '(' + inner + ')' if wrap else inner
        if tok not in out:
            out.append(tok)
    return ';'.join(out) or None


def dest_tags(t, way=None, country=None):
    """The signpost tags of a way, or None; rd_build --signposts turns them into section 4.

    With `way`, a way's dict, the `:forward` and `:backward` forms are read too: on a
    one-way way they fill what the plain tags leave out, on a two-way way they go in
    dest_fwd and dest_back, for travel along the way's nodes and against them."""
    def _pick(suffix=''):
        res = {}
        for k in DEST:
            fk = k + suffix
            if fk in t:
                v = normalize_ref(t[fk], country) if k in _DEST_REF_KEYS else t[fk]
                if v: res[k] = v
        return res
    d = _pick('')
    if way is not None:
        fwd, back = _pick(':forward'), _pick(':backward')
        if way.get('dir'): d = {**(fwd if way['dir'] > 0 else back), **d}
        else:
            if fwd: way['dest_fwd'] = fwd
            if back: way['dest_back'] = back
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
    """Give an untagged link way the destination of the tagged link way it runs into, where
    the two are one ramp drawn as two ways: nothing else touches the node they meet at.

    It walks back up to four ways, so the sign stands where the ramp leaves the road. At a
    fork, a merge or a crossing road the walk stops: the way before it leads elsewhere too,
    or comes off the road the sign names. Returns how many ways gained one."""
    at_end, touching = {}, collections.Counter()
    for w in ways:
        if w['hw'].endswith('_link'): at_end.setdefault(_travel_end(w), []).append(w)
        touching.update({tuple(p) for p in w['nodes']})
    gained = 0
    for w in [w for w in ways if w['hw'].endswith('_link') and w.get('dest')]:
        cur = w
        for _ in range(4):
            start = _travel_start(cur)
            feeders = [f for f in at_end.get(start, []) if f is not cur]
            if len(feeders) != 1 or touching[start] != 2: break
            if feeders[0].get('dest') or feeders[0].get('dir', 0) < 0: break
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


def _length(pts):
    return sum(_metres(a, b) for a, b in zip(pts, pts[1:]))


def _along(pts):
    """Metres along the points at each of them."""
    from array import array
    out, m = array('d', [0.0]), 0.0
    for a, b in zip(pts, pts[1:]):
        m += _metres(a, b); out.append(m)
    return out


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


def cut_off_part(metres, chain, ways):
    """One part of the kept roads off the net, for drive_check.py: where it is and what it is made of.

    chain_km is the left-out way between it and the net, None where the extract has none."""
    longest = max(ways, key=lambda w: _length(w[3]))[3]
    lon, lat = longest[len(longest) // 2]
    return dict(km=round(metres / 1000, 3), at=[round(lat, 5), round(lon, 5)],
                chain_km=None if chain is None else round(chain / 1000, 3), ways=[w[0] for w in ways],
                names=sorted({w[1]['name'] for w in ways if w[1].get('name')}), lines=[[list(p) for p in w[3]] for w in ways])


def own_part(lines, inside):
    """Whether a part of the extract has a way that starts or ends in the country."""
    return any(inside(p) for pts in lines if pts for p in (pts[0], pts[-1]))


def select(pbf, inside, cross, public=True, g=None, at_border=False, water=False, cut_off=None, country=None, all_drivable=False):
    import collections, osmium
    from array import array
    out, why, found = [], collections.Counter(), []
    net, spare = [], []      # (node ids, metres, is a road) of each kept way; the ways a joiner may be picked from
    quiet = []               # the ferries road_ferries() decides on, once the roads are known
    class H(osmium.SimpleHandler):
        def way(self, w):
            t = w.tags
            hw = t.get('highway') or ferry_hw(t)
            if hw is None:
                if public and len(w.nodes) >= 2 and quiet_ferry(t):
                    quiet.append((w.id, dict(t), [(n.lon, n.lat) for n in w.nodes if n.location.valid()], array('q', [n.ref for n in w.nodes])))
                return
            r = keep(t, hw, all_drivable=all_drivable) if public else (None if hw in KEEP or hw == 'ferry' else 'not a road class')
            pts = [(n.lon, n.lat) for n in w.nodes if n.location.valid()]
            if r:
                why[r] += 1
                if public and len(pts) >= 2 and joiner(t, hw):
                    spare.append((w.id, dict(t), hw, array('d', [v for q in pts for v in q]), array('q', [n.ref for n in w.nodes])))
                return
            found.append((w.id, dict(t), effective_hw(t, hw, all_drivable=all_drivable), pts))
            if public: net.append((array('q', [n.ref for n in w.nodes]), _length(pts), hw != 'ferry'))
    H().apply_file(pbf, locations=True)
    for k in road_ferries([(refs[0], refs[-1]) for _, _, _, refs in quiet], net):
        wid, t, pts, refs = quiet[k]
        found.append((wid, t, 'ferry', pts)); net.append((refs, _length(pts), False))
        why['ferries with no word on cars kept, a road at both ends'] += 1
    del quiet
    if spare:
        every = []
        landed = []
        picked, joined, left = joiners(net, [(refs, _along(list(zip(xy[::2], xy[1::2])))) for _, _, _, xy, refs in spare],
                                       every=every, landed=landed)
        for k, i, j in picked:
            wid, t, hw, xy, _ = spare[k]
            found.append((wid, t, hw, list(zip(xy[2 * i:2 * j + 2:2], xy[2 * i + 1:2 * j + 2:2]))))
        why['left-out ways kept as joiners'] = len({k for k, _, _ in picked})
        why['joiners kept in two stretches'] = len(picked) - len({k for k, _, _ in picked})
        why['cut-off parts they join'] = joined
        why['parts still cut off'] = len(left)
        why['km of road still cut off'] = round(sum(p[0] for p in left) / 1000)
        why['of them with no way in at all'] = sum(p[1] is None for p in left)
        why['ferry ends joined to a road'] = sum(m is not None for m in landed)
        why['ferry ends left on no road'] = sum(m is None for m in landed)
        why['longest way kept to land a ferry, m'] = round(max((m for m in landed if m is not None), default=0))
        if cut_off is not None:
            # found[k] is net[k]; cut at the border, an extract's roads past it are the next country's to list
            cut_off += [cut_off_part(m, chain, [found[k] for k in ws]) for m, chain, ws in every
                        if not at_border or own_part([found[k][3] for k in ws], inside)]
    del net, spare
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
        ow = oneway(t); ln = lane_tags(t)
        ref = normalize_ref(t.get('ref'), country)
        for r in runs + wet:
            out.append(dict(id=wid, hw=hw, name=t.get('name'), ref=ref,
                            oneway=t.get('oneway'), junction=t.get('junction'),
                            dir=ow, maxspeed=t.get('maxspeed'), nodes=[list(p) for p in r]))
            if any(r is x for x in wet): out[-1]['water'] = True
            if t.get('int_ref'): out[-1]['int_ref'] = t['int_ref']    # Finland: ref=29, int_ref=E 4
            d = dest_tags(t, out[-1], country=country)
            if d: out[-1]['dest'] = d
            if ln: out[-1]['lane'] = ln
    why['destination inherited by a feeder link'] = inherit_dest(out)
    return out, why


def add_speeds(argv, pbf, ways):
    if '--profile' in argv:
        import assumed_speeds
        assumed_speeds.apply(argv[argv.index('--profile') + 1], pbf, ways)


def main(argv):
    pbf, dest = argv[0], argv[1]
    rel = box = None; buf = 0.0; turns = None
    if '--relations' in argv: rel = {int(v) for v in argv[argv.index('--relations') + 1].split(',')}
    if '--box' in argv: box = [float(v) for v in argv[argv.index('--box') + 1].split(',')]
    if '--buffer' in argv: buf = float(argv[argv.index('--buffer') + 1])
    country = int(argv[argv.index('--country') + 1]) if '--country' in argv else None
    ref_country = int(argv[argv.index('--ref-country') + 1]) if '--ref-country' in argv else country
    if '--turns' in argv: i = argv.index('--turns'); turns = argv[i + 1], argv[i + 2]
    if '--public' not in argv and not (rel or box):
        ways = all_ways(pbf, country=ref_country)
        if '--ramp-names' in argv: name_ramps(ways)
        add_speeds(argv, pbf, ways)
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
    left = [] if '--cut-off' in argv else None
    all_drivable = ('--all-drivable' in argv) or (os.environ.get('OSM2CLARION_ALL_DRIVABLE') == '1')
    ways, why = select(pbf, inside, cross, public='--public' in argv, g=g, at_border='--cut-at-border' in argv,
                       water='--ferry-water' in argv, cut_off=left, country=ref_country, all_drivable=all_drivable)
    if left is not None:
        json.dump(left, open(argv[argv.index('--cut-off') + 1], 'w'), ensure_ascii=False)
    if '--ramp-names' in argv: name_ramps(ways)
    if country:
        for w in ways:
            if not w.get('water'): w['country'] = country
    add_speeds(argv, pbf, ways)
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
