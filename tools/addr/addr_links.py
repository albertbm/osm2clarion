# SPDX-License-Identifier: GPL-3.0-or-later
"""Match addresses to the drawn road links of a shape index (rd_build.py --shape-index).

An entry is one street of one town: dict(street, name, town, addresses, anchor, low, lat, lon).
`pick` finds the link its record points at, `address_ranges` splits its house numbers into
one range per link, holding both sides of the road as the factory does, and `link_refs`
writes the reference words. `join` gives the links between two houses the numbers between
them, so a street's ranges run on as the factory's do.

A tile cuts a link at every parcel line it crosses, and the index lists each piece as a link
of its own. A record runs from node to node as the factory's do, over every piece, with a
hop group at each line (`Links.whole`, `chain_refs`).
"""
import bisect
import collections
import heapq
import math
import os
import sys
from typing import Any

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import addre_io  # noqa: E402
import frames  # noqa: E402
import shape_index  # noqa: E402

NAME_REACH = 1500.0       # metres from the address centroid to a road of the street's name
STREET_GAP = 250.0        # metres: links of one name this close are one street, whatever their numbers
ACCESS_REACH = 500.0      # metres to any road, for a street with no road of its own name
VOTERS = 8                # houses asked which way a street's numbers rise
CELL = (0.1, 0.05)        # lon, lat degrees of a cell of the by-name grid, about 5 km


def metres(a, b):
    m = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((b[0] - a[0]) * 111320 * m, (b[1] - a[1]) * 111320)


def seg_dist(p, a, b):
    kx = 111320 * math.cos(math.radians(p[1])); ky = 111320
    ax, ay = (a[0] - p[0]) * kx, (a[1] - p[1]) * ky
    bx, by = (b[0] - a[0]) * kx, (b[1] - a[1]) * ky
    L = bx * bx + by * by
    t = 0 if L == 0 else max(0, min(1, -(ax * bx + ay * by) / L))
    return math.hypot(ax + bx * t, ay + by * t)


HOP = {(1, 0): 0x40, (0, 1): 0x50, (-1, 0): 0x60, (0, -1): 0x70}    # (rows north, columns east): tag


def parcel_of(R):
    """(row, column) of a record's parcel on the level-1 grid."""
    lon, lat, dlon, dlat = R['box']
    return round(lat / dlat), round(lon / dlon)


def line_point(R, P):
    """Where a point sits on the parcel lines, as grid units shared by the parcels either
    side, or None for a point inside its parcel. A record with no box has no lines."""
    if not R.get('box'):
        return None
    lon, lat, dlon, dlat = R['box']
    x, y = round((P['lon'] - lon) / dlon * 2048), round((P['lat'] - lat) / dlat * 2048)
    if x not in (0, 2047) and y not in (0, 2047):
        return None
    row, col = parcel_of(R)
    return col * 2048 + (2048 if x == 2047 else x), row * 2048 + (2048 if y == 2047 else y)


def run_metres(run):
    return sum(metres((a['lon'], a['lat']), (b['lon'], b['lat'])) for a, b in zip(run, run[1:]))


class Point:
    """One point of a shape as the shape index gives it, read like its dict and a third the size:
    a country keeps millions."""
    __slots__ = ('word', 'link', 'role', 'lon', 'lat')

    def __init__(self, p):
        self.word, self.link, self.role, self.lon, self.lat = p['word'], p['link'], sys.intern(p['role']), p['lon'], p['lat']

    def __getitem__(self, k):
        return getattr(self, k)


class Links:
    """Every link of every level-1 drawn shape, by street name and by 0.01-degree cell.
    named_only keeps only labelled shapes and no cell grid, for a whole country, where only
    a road of the street's own name is ever used."""

    def __init__(self, records, named_only=False, places=None, place_cell=None):
        # places {(lon cell, lat cell): {name}}: an unlabelled road is listed under the name of
        # every place with a house in a cell it touches or the next one: the street of a village
        # whose addresses have a place and no street
        self.places, self.place_cell = places, place_cell
        self.byname = collections.defaultdict(list)
        self.grid = collections.defaultdict(list)
        self.named = collections.defaultdict(list)
        self.items = []
        self.cut = []         # links left out: no record can follow them over a parcel line
        self.used = {}        # id of each whole link a record was written for: its range, if it has numbers
        self._whole = None
        for R in records:
            self.add(R, named_only)

    def whole(self, item):
        """The link a piece is part of, node to node: dict(parts, start, ok, why). parts are
        (piece, drawn the way the link runs) in order, most of the link's length drawn
        forwards; start maps a piece to the metres before it. ok is False when no factory
        record could follow the link: a piece that stops on a parcel line, or a step to a
        diagonal parcel."""
        if self._whole is None:
            self._whole, self._twins = {}, collections.defaultdict(list)
            for it in self.items:
                for end in (0, -1):
                    at = line_point(it[0], it[3][end])
                    if at:
                        self._twins[(it[2]['way'],) + at].append((it, end))
        if id(item) in self._whole:
            return self._whole[id(item)]
        parts, seen, why = [(item, True)], {id(item)}, None
        for back in (False, True):
            while True:
                it, fwd = parts[0] if back else parts[-1]
                at = line_point(it[0], it[3][0 if fwd == back else -1])
                if at is None:      # a node
                    break
                over = [t for t in self._twins[(it[2]['way'],) + at] if t[0] is not it]
                if len(over) != 1 or id(over[0][0]) in seen:
                    why = 'stops on a parcel line'
                    break
                seen.add(id(over[0][0]))
                nxt = (over[0][0], (over[0][1] == 0) != back)
                parts.insert(0, nxt) if back else parts.append(nxt)
        size = {id(it): run_metres(it[3]) for it, _ in parts}
        if 2 * sum(size[id(it)] for it, fwd in parts if fwd) < sum(size.values()):
            parts = [(it, not fwd) for it, fwd in reversed(parts)]
        for (a, _), (b, _) in zip(parts, parts[1:]):
            (r0, c0), (r1, c1) = parcel_of(a[0]), parcel_of(b[0])
            if (r1 - r0, c1 - c0) not in HOP:
                why = why or 'crosses a parcel corner'
        start, before = {}, 0.0
        for it, _ in parts:
            start[id(it)] = before
            before += size[id(it)]
        chain = dict(parts=parts, start=start, size=size, ok=why is None, why=why)
        for it, _ in parts:
            self._whole[id(it)] = chain
        return chain

    def add(self, R, named_only=False):
        for S in R['shapes']:
            pts = S['points']
            nm = shape_index.label_name(S['label']).upper().strip() if S['label'] else ''
            if named_only and not nm and not self.places:
                continue
            if named_only and pts and not isinstance(pts[0], Point):
                pts = S['points'] = [Point(P) for P in pts]
            for L in S['links']:
                js = [j for j, P in enumerate(pts) if P['link'] == L['id']]
                j0 = js[0] if pts[js[0]]['role'] == 'start' else js[0] - 1
                item = (R, S, L, pts[j0:js[-1] + 1])
                names = [nm] if nm else self._place_names(item[3])
                if named_only and not names:
                    continue
                self.items.append(item)
                self._whole = None
                for name in names:
                    self.byname[name].append(item)
                    cells = set()
                    for a, b in zip(item[3], item[3][1:]):    # every cell a segment's box touches
                        for cx in range(int(min(a['lon'], b['lon']) / CELL[0]), int(max(a['lon'], b['lon']) / CELL[0]) + 1):
                            for cy in range(int(min(a['lat'], b['lat']) / CELL[1]), int(max(a['lat'], b['lat']) / CELL[1]) + 1):
                                cells.add((cx, cy))
                    for c in sorted(cells):
                        self.named[(name, c)].append(item)
                if not named_only:
                    for P in item[3]:
                        self.grid[(int(P['lon'] * 100), int(P['lat'] * 100))].append(item)

    def _place_names(self, run):
        if not self.places:
            return ()
        k, out = self.place_cell, set()
        for a, b in zip(run, run[1:]):
            for cx in range(int(min(a['lon'], b['lon']) / k) - 1, int(max(a['lon'], b['lon']) / k) + 2):
                for cy in range(int(min(a['lat'], b['lat']) / k) - 1, int(max(a['lat'], b['lat']) / k) + 2):
                    out.update(self.places.get((cx, cy), ()))
        return sorted(out)

    def named_near(self, name, lons, lats, reach):
        """The links of a name with a segment in a cell within `reach` metres of the points' box,
        in the order byname holds them."""
        m = reach / 111320
        k = m / math.cos(math.radians(min(max(abs(min(lats)), abs(max(lats))), 89)))
        seen = set()
        for cx in range(int((min(lons) - k) / CELL[0]), int((max(lons) + k) / CELL[0]) + 1):
            for cy in range(int((min(lats) - m) / CELL[1]), int((max(lats) + m) / CELL[1]) + 1):
                seen.update(id(it) for it in self.named.get((name, (cx, cy)), ()))
        return [it for it in self.byname.get(name, ()) if id(it) in seen]

    def near(self, p, reach):
        r = int(math.ceil(reach / 400)) + 1
        cx, cy = int(p[0] * 100), int(p[1] * 100)
        seen = {}
        for dx in range(-2 * r, 2 * r + 1):
            for dy in range(-r, r + 1):
                for it in self.grid.get((cx + dx, cy + dy), ()):
                    seen[id(it)] = it
        return list(seen.values())


def run_dist(p, run):
    return min(seg_dist(p, (a['lon'], a['lat']), (b['lon'], b['lat'])) for a, b in zip(run, run[1:]))


def project(p, run):
    best = None
    before = 0.0
    for a, b in zip(run, run[1:]):
        kx = 111320 * math.cos(math.radians(p[1])); ky = 111320
        ax, ay = (a['lon'] - p[0]) * kx, (a['lat'] - p[1]) * ky
        dx, dy = (b['lon'] - a['lon']) * kx, (b['lat'] - a['lat']) * ky
        size = dx * dx + dy * dy
        t = 0 if size == 0 else max(0, min(1, -(ax * dx + ay * dy) / size))
        dist = math.hypot(ax + t * dx, ay + t * dy)
        cross = dx * -ay - dy * -ax
        along = before + t * math.sqrt(size)
        candidate = (dist, along, 1 if cross >= 0 else -1)
        if best is None or candidate[0] < best[0]:
            best = candidate
        before += math.sqrt(size)
    return best


def project_run(p, run):
    got = project(p, run)
    assert got is not None, 'a link run of one point'
    return got


def match_near(cands, addresses, reach):
    """What project() picks over every candidate for each address, as numpy does it, keeping
    only addresses within `reach` metres. ([(c, side, along, dist, a)], [unmatched address])."""
    ax, ay, bx, by, owner = [], [], [], [], []
    for ci, c in enumerate(cands):
        for a, b in zip(c[3], c[3][1:]):
            ax.append(a['lon']); ay.append(a['lat']); bx.append(b['lon']); by.append(b['lat'])
            owner.append(ci)
    if not ax:
        return [], list(addresses)
    ax, ay, bx, by, owner = map(np.array, (ax, ay, bx, by, owner))
    out, missed = [], []
    step = max(1, 2_000_000 // len(ax))
    for s0 in range(0, len(addresses), step):
        part = addresses[s0:s0 + step]
        px = np.array([a['lon'] for a in part])[:, None]
        py = np.array([a['lat'] for a in part])[:, None]
        kx = 111320 * np.cos(np.radians(py)); ky = np.full_like(kx, 111320)
        vx, vy = (ax - px) * kx, (ay - py) * ky
        dx, dy = (bx - ax) * kx, (by - ay) * ky
        size = dx * dx + dy * dy
        with np.errstate(invalid='ignore', divide='ignore'):
            t = np.where(size == 0, 0, np.clip(-(vx * dx + vy * dy) / size, 0, 1))
        dist = np.hypot(vx + t * dx, vy + t * dy)
        j = np.argmin(dist, axis=1)
        for i, a in enumerate(part):
            jj = j[i]
            if dist[i, jj] > reach:
                missed.append(a)
                continue
            ci = owner[jj]
            first = np.searchsorted(owner, ci)
            seglen = np.sqrt(size[i, first:jj])           # the earlier segments of the same run
            along = float(seglen.sum() + t[i, jj] * math.sqrt(size[i, jj]))
            cross = dx[i, jj] * -vy[i, jj] - dy[i, jj] * -vx[i, jj]
            out.append((cands[ci], 1 if cross >= 0 else -1, along, float(dist[i, jj]), a))
    return out, missed


class Others:
    """`link in Others(owners, mine)`: a link with a house on it, none of them this entry's."""

    def __init__(self, owners, mine):
        self.owners, self.mine = owners, mine

    def __contains__(self, link):
        return link in self.owners and link not in self.mine


class Street:
    """The whole links of one street as a graph of their end nodes. `others` holds the id
    of each link with a house of another street of the name, the same road in the next
    municipality: this street's numbers stay off those. `apart` maps each link to its
    piece: links that meet or come within STREET_GAP of each other."""

    def __init__(self, links, cands, others=()):
        self.chains, self.at, self.beyond = {}, collections.defaultdict(list), set()
        for c in cands:
            ch = links.whole(c)
            if not ch['ok'] or id(ch) in self.chains:
                continue
            if 'ends' not in ch:
                (a, fa), (b, fb) = ch['parts'][0], ch['parts'][-1]
                p, q = a[3][0 if fa else -1], b[3][-1 if fb else 0]
                ch['ends'] = ((p['lon'], p['lat']), (q['lon'], q['lat']))
                ch['length'] = sum(ch['size'].values())
            if id(ch) in others:
                self.beyond.update(ch['ends'])
                continue
            self.chains[id(ch)] = ch
            for end, node in enumerate(ch['ends']):
                self.at[node].append((ch, end))
        self.apart = self._apart()

    def _apart(self):
        """{id(link): piece}: the connected pieces, those within STREET_GAP joined."""
        piece = self.pieces()
        self._geom = {}
        if len(set(piece.values())) < 2:
            return piece
        runs = collections.defaultdict(list)
        for ch in self.chains.values():
            runs[piece[id(ch)]] += [[(P['lon'], P['lat']) for P in it[3]] for it, _ in ch['parts']]
        lat0 = math.radians(next(iter(self.chains.values()))['ends'][0][1])
        k = np.array([111320 * math.cos(lat0), 111320])
        for n, rs in runs.items():
            vert = np.concatenate([np.array(r) for r in rs]) * k
            segs = np.concatenate([np.hstack([np.array(r[:-1]), np.array(r[1:])]) for r in rs if len(r) > 1]
                                  or [np.zeros((0, 4))]) * np.tile(k, 2)
            self._geom[n] = (vert, segs, vert.min(0), vert.max(0))
        keys = sorted(runs)
        root = {n: n for n in keys}

        def find(n):
            while root[n] != n:
                n = root[n]
            return n
        for i, m in enumerate(keys):
            for n in keys[i + 1:]:
                if find(m) != find(n) and self.gap(m, n, STREET_GAP) <= STREET_GAP:
                    root[find(n)] = find(m)
        for n in keys:
            r = find(n)
            if r != n:
                (v0, s0, lo0, hi0), (v1, s1, lo1, hi1) = self._geom[r], self._geom.pop(n)
                self._geom[r] = (np.concatenate([v0, v1]), np.concatenate([s0, s1]), np.minimum(lo0, lo1), np.maximum(hi0, hi1))
        return {c: find(n) for c, n in piece.items()}

    def gap(self, m, n, limit=None):
        """Metres between two pieces of apart; past `limit`, the gap between their boxes."""
        (vm, sm, lom, him), (vn, sn, lon_, hin) = self._geom[m], self._geom[n]
        box = float(np.hypot(*np.maximum(0, np.maximum(lom - hin, lon_ - him))))
        if limit is not None and box > limit:
            return box

        def near(p, s):
            if not len(s):
                return math.inf
            a, b = s[:, :2], s[:, 2:]
            d = b - a
            size = (d * d).sum(1)
            best = math.inf
            for c in range(0, len(p), 256):
                q = p[c:c + 256, None, :]
                with np.errstate(invalid='ignore', divide='ignore'):
                    t = np.where(size == 0, 0, np.clip(((q - a) * d).sum(2) / size, 0, 1))
                best = min(best, float(np.hypot(*np.moveaxis(a + t[..., None] * d - q, 2, 0)).min()))
            return best
        return min(near(vm, sn), near(vn, sm))

    def streets(self, nums):
        """{piece: street} for the pieces of apart in nums ({piece: its house numbers}). The
        nearest pieces join first, but never two with a number in common: that is a second
        street of the name, numbered on its own."""
        keys = sorted(nums)
        if len(keys) < 2:
            return {n: n for n in keys}
        root, have = {n: n for n in keys}, {n: set(nums[n]) for n in keys}

        def find(n):
            while root[n] != n:
                n = root[n]
            return n
        for _, m, n in sorted((self.gap(m, n), m, n) for i, m in enumerate(keys) for n in keys[i + 1:]):
            a, b = find(m), find(n)
            if a != b and not have[a] & have[b]:
                root[b] = a
                have[a] |= have[b]
        return {n: find(n) for n in keys}

    def way(self, ca, sa, cb, sb):
        """[(link, forwards, from, to)] from sa metres along ca to sb along cb, the shortest
        way over the street's links. Where they do not meet, a straight hop between the
        nearest ends, with None for its link."""
        first = lambda end: (ca, bool(end), sa, ca['length'] if end else 0.0)
        last = lambda end: (cb, not end, cb['length'] if end else 0.0, sb)
        heap: list[tuple[float, int, Any, tuple[Any, Any, bool] | None]] = [
            (ca['length'] - sa if end else sa, end, node, None) for end, node in enumerate(ca['ends'])]
        heapq.heapify(heap)
        done, n = {}, 2
        while heap and not all(node in done for node in cb['ends']):
            d, _, node, came = heapq.heappop(heap)
            if node in done:
                continue
            done[node] = (d, came)
            for ch, end in self.at[node]:
                if ch is not ca and ch is not cb and ch['ends'][1 - end] not in done:
                    n += 1
                    heapq.heappush(heap, (d + ch['length'], n, ch['ends'][1 - end], (node, ch, end == 0)))
        reached = [(done[node][0] + (cb['length'] - sb if end else sb), end) for end, node in enumerate(cb['ends']) if node in done]
        if not reached:
            _, ea, eb = min((metres(a, b), i, j) for i, a in enumerate(ca['ends']) for j, b in enumerate(cb['ends']))
            return [first(ea), (None, True, 0.0, metres(ca['ends'][ea], cb['ends'][eb])), last(eb)]
        _, eb = min(reached)
        mid, node = [], cb['ends'][eb]
        while done[node][1] is not None:
            node, ch, fwd = done[node][1]
            mid.append((ch, fwd, 0.0 if fwd else ch['length'], ch['length'] if fwd else 0.0))
        ea = ca['ends'].index(node) if ca['ends'][0] != ca['ends'][1] else int(ca['length'] - sa < sa)
        return [first(ea)] + mid[::-1] + [last(eb)]

    def pieces(self):
        """{id(link): which connected piece of the street it is in}."""
        out = {}
        for n, ch in enumerate(self.chains.values()):
            todo = [ch] if id(ch) not in out else []
            while todo:
                c = todo.pop()
                out[id(c)] = n
                todo += [o for node in c['ends'] for o, _ in self.at[node] if id(o) not in out]
        return out

    def back(self, c, s, forwards):
        """way() from the street's end to s metres along c, coming the way `forwards` says:
        the links before c while the street does not fork. None where it comes from
        another street's links, which hold the numbers below."""
        out, seen = [(c, forwards, 0.0 if forwards else c['length'], s)], {id(c)}
        node = c['ends'][0 if forwards else 1]
        while True:
            nxt = [(ch, end) for ch, end in self.at[node] if id(ch) not in seen]
            if node in self.beyond:
                return None
            if len(nxt) != 1:
                return out
            ch, end = nxt[0]
            seen.add(id(ch))
            out.insert(0, (ch, bool(end), 0.0 if end else ch['length'], ch['length'] if end else 0.0))
            node = ch['ends'][1 - end]


def spread(way, low, high, sides, srcs):
    """Rows for the numbers of one parity between two houses, low and high, laid along the
    way between them by distance: the first and the last that land on each link. sides and
    srcs are the two houses' side of the way and address. A number on a straight hop goes
    to the nearer of the links it joins."""
    steps = (high - low) // 2
    total = max(sum(abs(t - f) for _, _, f, t in way), 1e-9)
    at = lambda k: total * k / steps

    def rows(piece, before, k0, k1):
        ch, fwd, f, t = piece
        out = []
        for k in sorted({k0, k1}):
            d = min(max(at(k) - before, 0.0), abs(t - f))
            half = 2 * k >= steps
            out.append((f + d if fwd else f - d, 0.0, low + 2 * k, None, sides[half] if fwd else -sides[half], ch, srcs[half]))
        return out
    out, before = [], 0.0
    for n, piece in enumerate(way):
        size = abs(piece[3] - piece[2])
        k0 = max(1, math.ceil(before * steps / total - 1e-9))
        k1 = steps - 1 if n == len(way) - 1 else min(steps - 1, math.ceil((before + size) * steps / total - 1e-9) - 1)
        if k0 <= k1 and piece[0] is not None:
            out += rows(piece, before, k0, k1)
        elif k0 <= k1:
            km = min(k1, math.ceil((before + size / 2) * steps / total - 1e-9) - 1)
            if k0 <= km:
                out += rows(way[n - 1], before - abs(way[n - 1][3] - way[n - 1][2]), k0, km)
            if km < k1:
                out += rows(way[n + 1], before + size, max(k0, km + 1), k1)
        before += size
    return out


def keep_off(houses, fills, parity):
    """The filled rows of one parity that stay clear of the numbers other links hold.

    A link's range runs from its lowest number to its highest, so a fill laid past another
    link's houses claims them all. Where the houses do not rise along the road, fills from
    two pairs of houses cross. A link's fills are kept from its own houses outwards as far
    as no other link's numbers lie between; a link with no house keeps one clear run."""
    hull = {}
    for r in houses:
        if r[2] % 2 == parity:
            lo, hi = hull.get(id(r[5]), (r[2], r[2]))
            hull[id(r[5])] = (min(lo, r[2]), max(hi, r[2]))
    by = collections.defaultdict(list)
    for r in fills:
        by[id(r[5])].append(r)
    taken = dict(hull)
    out = []
    # links with houses first: their fills run on from their own numbers
    for link in sorted(by, key=lambda k: (k not in hull, min(r[2] for r in by[k]))):
        others = [v for k, v in taken.items() if k != link]
        clear = lambda a, b: not any(lo <= max(a, b) and hi >= min(a, b) for lo, hi in others)
        rows = sorted(by[link], key=lambda r: r[2])
        if link in hull:
            a, b = hull[link]
            keep = [r for r in rows if clear(r[2], a - 1) if r[2] < a] + [r for r in rows if a <= r[2] <= b and clear(r[2], r[2])] \
                + [r for r in rows if r[2] > b and clear(b + 1, r[2])]
        else:
            first = next((r[2] for r in rows if clear(r[2], r[2])), None)
            keep = [r for r in rows if first is not None and r[2] >= first and clear(first, r[2])]
        nums = [r[2] for r in keep] + list(hull.get(link, ()))
        if nums:
            taken[link] = (min(nums), max(nums))
        out += keep
    return out


def join(street, grouped):
    """Add to grouped ({id(link): rows}) the numbers no house has, so a street's ranges run
    on from link to link as the factory's do: 98.1% of its same-parity neighbours start two
    above the range before, and four in five runs start at 1 or 2 where the lowest house is
    higher. Between two houses the numbers go by distance along the street; below the
    lowest, from the street's end."""
    def rises(a, b):
        """Whether b lies forwards along a's link; None for the same place."""
        if a[5] is b[5]:
            return None if a[0] == b[0] else b[0] > a[0]
        return street.way(a[5], a[0], b[5], b[0])[0][1]
    def upwards(a, above):
        """Which way the numbers rise from house a, by a vote of some of the houses above it:
        the next house up alone may stand 40 m off on the wrong side of a."""
        votes = [x for b in above[::max(1, len(above) // VOTERS)] + above[-1:] for x in [rises(a, b)] if x is not None]
        return None if not votes else 2 * sum(votes) > len(votes) if 2 * sum(votes) != len(votes) else votes[-1]

    def clear(way, taken):
        """The way with each link between its ends that holds a house made a straight hop.
        Such a house is numbered outside the two ends, so filled numbers there would put the
        link's range across its neighbours'."""
        out = []
        for n, piece in enumerate(way):
            if 0 < n < len(way) - 1 and (piece[0] is None or id(piece[0]) in taken):
                size = abs(piece[3] - piece[2])
                if out[-1][0] is None and len(out) > 1:
                    out[-1] = (None, True, 0.0, out[-1][3] + size)
                else:
                    out.append((None, True, 0.0, size))
            else:
                out.append(piece)
        return out
    every = sorted((r for rows in grouped.values() for r in rows if id(r[5]) in street.chains), key=lambda r: r[2])
    nums = collections.defaultdict(set)
    for r in every:
        nums[street.apart[id(r[5])]].add(r[2])
    of = street.streets(nums)
    new = []
    # two streets of one name number on their own
    for s in sorted({of[street.apart[id(r[5])]] for r in every}):
        houses = [r for r in every if of[street.apart[id(r[5])]] == s]
        taken = {id(r[5]) for r in houses}
        for parity in (0, 1):
            fresh = []
            # a house of the other parity places the numbers either side of it, across the road
            across = lambda r: 1 if r[2] % 2 == parity else -1
            # below the lowest house of this parity the other parity's houses say where a
            # number lies, and all along a road with houses of one parity only
            run = [r for r in houses if r[2] % 2 == parity]
            run = [r for r in houses if not run or r[2] < run[0][2]] + run
            for a, b in zip(run, run[1:]):
                low, high = a[2] - (a[2] - parity) % 2, b[2] + (b[2] - parity) % 2
                if high - low <= 2 or (a[5] is b[5] and a[0] == b[0]):
                    continue
                if a[5] is not b[5]:
                    way = clear(street.way(a[5], a[0], b[5], b[0]), taken)
                elif across(a) + across(b) < 2:
                    way = [(a[5], b[0] > a[0], a[0], b[0])]
                else:
                    continue    # two houses of the parity on one link
                sides = ((a[4] if way[0][1] else -a[4]) * across(a), (b[4] if way[-1][1] else -b[4]) * across(b))
                fresh += spread(way, low, high, sides, (a[6], b[6]))
            a = run[0]
            high = a[2] + (a[2] - parity) % 2
            if high + parity > 2:
                # the houses above say which way the numbers rise
                up = upwards(a, houses[houses.index(a) + 1:])
                way = street.back(a[5], a[0], up) if up is not None else [(a[5], True, a[0], a[0])]
                if way:
                    # a link behind that holds a house is not below the lowest
                    cut = max((n + 1 for n, piece in enumerate(way[:-1]) if id(piece[0]) in taken), default=0)
                    way = way[cut:]
                    side = (a[4] if way[-1][1] else -a[4]) * across(a)
                    fresh += spread(way, -parity, high, (side, side), (a[6], a[6]))
            new += keep_off(houses, fresh, parity)
    for r in new:
        grouped[id(r[5])].append(r)


def house_rows(links, e, reach=None):
    """({id(link): rows}, the links of the street's name, unmatched addresses): each house
    number of an entry on the whole link nearest it. A row is (metres along the link,
    metres off it, number, address, side, link, address)."""
    unmatched = []
    if reach is None:
        cands = links.byname.get(shape_index.label_text(e['name']), ())
        if not cands:
            return {}, (), list(e['addresses'])
        matched = []
        for a in e['addresses']:
            p = (a['lon'], a['lat'])
            choices = [(project_run(p, c[3]), c) for c in cands]
            (dist, along, side), c = min(choices, key=lambda x: x[0][0])
            matched.append((c, side, along, dist, a))
    else:
        adr = list(e['addresses'])
        cands = links.named_near(shape_index.label_text(e['name']), [a['lon'] for a in adr], [a['lat'] for a in adr], reach)
        matched, unmatched = match_near(cands, adr, reach)
        if not matched:
            return {}, cands, unmatched
    # a number is one place on its street: of several buildings, the one nearest the road;
    # a second street of the name keeps its own
    street = Street(links, cands)
    piece = lambda m: street.apart.get(id(links.whole(m[0])), id(links.whole(m[0])))
    nearest = {}
    of: dict[Any, Any] = {}
    for step in (0, 1):
        if step:
            nums = collections.defaultdict(set)
            for p, n in nearest:
                nums[p].add(n)
            of = street.streets({p: ns for p, ns in nums.items() if p in street._geom})
            matched, nearest = list(nearest.values()), {}
        for m in matched:
            num = m[4]['num']
            if num.isdigit() and int(num):
                key = (of.get(piece(m), piece(m)) if step else piece(m), int(num))
                if key not in nearest or m[3] < nearest[key][3]:
                    nearest[key] = m
    grouped = collections.defaultdict(list)
    for (_, num), (c, side, along, dist, a) in nearest.items():
        chain = links.whole(c)
        fwd = dict((id(it), f) for it, f in chain['parts'])[id(c)]
        along = chain['start'][id(c)] + (along if fwd else chain['size'][id(c)] - along)
        grouped[id(chain)].append((along, dist, num, a, side if fwd else -side, chain, a))
    return grouped, cands, unmatched


SIDED = 0.75      # the share of a link's houses that must stand odd on one side, even on the other


def by_side(rows):
    """A link's rows with each parity on one side, where its houses say the street numbers
    that way. One address point across the road, or a fill between two houses on different
    sides, would make a side read 1, 2, 3; the factory has 0.2% such sides in Finland."""
    if len({(r[4] > 0, r[2] % 2) for r in rows}) < 3:
        return fills_aside(rows)
    votes = [r for r in rows if r[3] is not None] or rows
    odd_left = sum((r[4] > 0) == (r[2] % 2 == 1) for r in votes)
    if max(odd_left, len(votes) - odd_left) < SIDED * len(votes):
        return fills_aside(rows)
    odd = 1 if 2 * odd_left > len(votes) else -1
    want = lambda r: odd if r[2] % 2 else -odd
    return fills_aside([r if r[4] * want(r) > 0 else r[:4] + (want(r) * (abs(r[4]) or 1),) + r[5:] for r in rows])


def fills_aside(rows):
    """The rows with no filled number on a side that holds the other parity. A side of two
    parities reads 1, 2, 3 and takes every number between its ends: a loop's odd 15 to 29
    with a filled 2 beside them claimed the even houses of the next link. Such a fill
    crosses the road where that side is free of the other parity, else it goes; a link with
    no house keeps its even fills on one side and its odd ones on the other."""
    def parities(side, only=None):
        return {r[2] % 2 for r in rows if (r[4] > 0) == side and (only is None or (r[3] is not None) == only)}
    if not any(len(parities(side)) == 2 for side in (True, False)):
        return rows
    out = []
    for r in rows:
        side, p = r[4] > 0, r[2] % 2
        if r[3] is not None or len(parities(side)) < 2:
            out.append(r)
        elif p in parities(side, True):
            out.append(r)       # beside a house of its own parity
        elif parities(side, True) or p:
            # the other parity's houses hold this side; on a link with no house the odd fills cross
            if 1 - p not in parities(not side):
                out.append(r[:4] + (-r[4] or (-1 if side else 1),) + r[5:])
        else:
            out.append(r)
    return out


def clear_sides(rows, others):
    """A link's rows on the sides that claim the fewest numbers of the street's other links.

    A side's range runs from its lowest number to its highest, and a side with both parities
    takes every number between. others(parity, low, high) counts the numbers of that parity
    other links hold in a range. Where the sides as the houses stand claim some, two other
    layouts are tried: the even numbers on one side and the odd on the other; and, on a link
    of one parity, the numbers below its widest claimed gap on one side and those above on
    the other. The factory writes one parity on both sides of a record often (Denmark: 85,488
    records). Nothing moves where no other link is claimed."""
    def claimed(rows):
        n = 0
        for side in (True, False):
            nums = [r[2] for r in rows if (r[4] > 0) == side]
            n += sum(others(p, min(nums), max(nums)) for p in {x % 2 for x in nums})
        return n
    to = lambda r, side: r if (r[4] > 0) == side else r[:4] + ((abs(r[4]) or 1) * (1 if side else -1),) + r[5:]
    was = claimed(rows)
    if not was:
        return rows
    layouts = []
    parities = {r[2] % 2 for r in rows}
    if len(parities) == 2:
        even_side = 2 * sum(r[4] > 0 for r in rows if r[2] % 2 == 0) >= sum(r[2] % 2 == 0 for r in rows)
        layouts.append([to(r, even_side == (r[2] % 2 == 0)) for r in rows])
    else:
        p = parities.pop()
        nums = sorted({r[2] for r in rows})
        gaps = [(others(p, a + 1, b - 1), a) for a, b in zip(nums, nums[1:])]
        if gaps and max(gaps)[0]:
            cut = max(gaps)[1]
            low_side = 2 * sum(r[4] > 0 for r in rows if r[2] <= cut) >= sum(r[2] <= cut for r in rows)
            layouts.append([to(r, low_side == (r[2] <= cut)) for r in rows])
    best = min(layouts, key=claimed, default=rows)
    return best if claimed(best) < was else rows


def records(links, e, grouped, points=True, fixed=()):
    """One range per link from the rows of house_rows: its items the right and left side
    seen along its references. points=False leaves out each range's houses (num, lat, lon,
    along, side), which only build_addr_area0.py reads: a whole country's are gigabytes.
    fixed: the links another entry holds too, whose sides stay as the houses stand so both
    entries read the same."""
    out = []
    held = [sorted(r[2] for rows in grouped.values() for r in rows if r[2] % 2 == p) for p in (0, 1)]
    count = lambda nums, lo, hi: bisect.bisect_right(nums, hi) - bisect.bisect_left(nums, lo)
    for key, rows in grouped.items():
        chain = rows[0][5]
        if not chain['ok']:
            R, S, L, _ = chain['parts'][0][0]
            links.cut.append(dict(street=e['name'], town=e.get('town'), la=R['code'][0], lo=R['code'][1],
                                  link=L['id'], way=L['way'], addresses=len(rows), why=chain['why']))
            continue
        rows = by_side(rows)
        if key not in fixed:
            own = [sorted(r[2] for r in rows if r[2] % 2 == p) for p in (0, 1)]
            rows = clear_sides(rows, lambda p, lo, hi: count(held[p], lo, hi) - count(own[p], lo, hi))
        # the record runs the way the link's numbers rise; a side may still fall
        turn = -1 if falls([(r[0], r[2]) for r in rows]) else 1
        (R, S, L, _), refs = chain_refs(chain, turn)
        items = []
        for left in (False, True):       # the factory holds the right side first
            part = [r for r in rows if (r[4] * turn > 0) == left]
            if not part:
                continue
            nums = [r[2] for r in part]
            ends = (min(nums), max(nums))[::-1 if falls([(r[0] * turn, r[2]) for r in part]) else 1]
            items.append(dict(side='left' if left else 'right', flag=addre_io.side_byte(left, nums),
                              first=ends[0], last=ends[1], addresses=sum(r[3] is not None for r in part)))
        nums = [r[2] for r in rows]
        real = [r for r in rows if r[3] is not None]
        links.used[id(chain)] = dict(lo=min(nums), hi=max(nums), items=items,
                        la=R['code'][0], lo_word=R['code'][1], refs=refs, shape_at=S['at'], link=L['id'],
                        way=L['way'], label=S['label'], addresses=len(real), max_metres=round(max(r[1] for r in rows), 1),
                        of=[r[6] for r in real or rows],
                        **({'points': [dict(num=r[2], lat=r[3]['lat'], lon=r[3]['lon'], along=r[0],
                                            side='left' if r[4] * turn > 0 else 'right') for r in real]}
                           if points else {}))
        out.append(links.used[id(chain)])
    return sorted(out, key=lambda r: (r['la'], r['lo_word'], r['shape_at'], r['link']))


def address_ranges(links, e, reach=None, join_up=False):
    """(ranges, unmatched addresses): one range per link with a house on it. With `reach`,
    only roads of the name within that many metres of an address count, and an address
    farther from all of them is unmatched. `join_up` fills in the numbers between the
    houses (join)."""
    grouped, cands, unmatched = house_rows(links, e, reach)
    if grouped and join_up:
        join(Street(links, cands), grouped)
    return records(links, e, grouped), unmatched


def chain_refs(chain, turn=1):
    """(the piece a record starts on, its reference groups) for a whole link run forwards
    (turn 1) or backwards (-1). Each piece gives two groups. The second is tagged 2 where
    the references rise inside the piece and 4 where they fall, 3 and 5 on the last piece;
    the first has the same tag on the first piece and the hop tag on a later one. Every one
    of the factory's 1.5 million pieces reads that way. Flag 0x40 marks a node or a point
    on the line, 0x00 an interior vertex."""
    parts = [(it, fwd == (turn > 0)) for it, fwd in chain['parts'][::turn]]
    refs = []
    r0 = c0 = r1 = c1 = 0
    for n, ((R, S, L, run), rises) in enumerate(parts):
        first, last = (run[0], run[-1])[::1 if rises else -1]
        tag = 2 if rises else 4
        if n:
            (r0, c0), (r1, c1) = parcel_of(parts[n - 1][0][0]), parcel_of(R)
        refs.append((HOP[(r1 - r0, c1 - c0)] if n else tag, 0x40 if first['role'] != 'vertex' else 0, first['word'] - R['unit']))
        refs.append((tag + (n == len(parts) - 1), 0x40 if last['role'] != 'vertex' else 0, last['word'] - R['unit']))
    return parts[0][0], tuple(refs)


def falls(rows):
    """True when the numbers of [(metres along, number)] get smaller along the way."""
    mean_a = sum(a for a, _ in rows) / len(rows)
    mean_n = sum(n for _, n in rows) / len(rows)
    return sum((n - mean_n) * (a - mean_a) for a, n in rows) < 0


def pick(links, e, local=False):
    """(how, distance, (R, S, L, run)) for one entry, or None. `local` looks the name up in
    the by-name grid, which gives the same answer without walking every road of the name."""
    name = shape_index.label_text(e['name'])
    named = (links.named_near(name, [e['anchor'][0]], [e['anchor'][1]], NAME_REACH) if local
             else links.byname.get(name, ()))
    cands = [(run_dist(e['anchor'], c[3]), c) for c in named]
    cands = [c for c in cands if c[0] <= NAME_REACH]
    if cands:
        d, c = min(cands, key=lambda c: c[0])
        return 'name', d, c
    cands = [(run_dist(e['anchor'], c[3]), c) for c in links.near(e['anchor'], ACCESS_REACH)]
    cands = [c for c in cands if c[0] <= ACCESS_REACH]
    if cands:
        d, c = min(cands, key=lambda c: c[0])
        return 'access', d, c
    return None


def range_on(links, c):
    """The range already written for the whole link of a piece, or None."""
    return links.used.get(id(links.whole(c)))


def link_refs(links, e, how, d, c):
    """The row of a street with no number on any link: the whole link, from the end nearer
    the street's lowest number. None when no record can follow the link."""
    chain = links.whole(c)
    if not chain['ok']:
        return None
    links.used.setdefault(id(chain))
    (a, fa), (b, fb) = chain['parts'][0], chain['parts'][-1]
    first, last = a[3][0 if fa else -1], b[3][-1 if fb else 0]
    turn = -1 if metres(e['low'], (last['lon'], last['lat'])) < metres(e['low'], (first['lon'], first['lat'])) else 1
    (R, S, L, run), refs = chain_refs(chain, turn)
    mid = ((run[0]['lat'] + run[1]['lat']) / 2, (run[0]['lon'] + run[1]['lon']) / 2)
    assert addre_io.parcel_words(*mid) == tuple(R['code']), (e['street'], R['code'])
    home = addre_io.parcel_words(e['lat'], e['lon'])
    return dict(street=e['name'], town=e['town'], la=R['code'][0], lo=R['code'][1], refs=refs, shape_at=S['at'],
                link=L['id'], way=L['way'], label=S['label'], how=how, metres=round(d, 1),
                other_parcel=tuple(home) != tuple(R['code']))


def link_midpoint(chain):
    """Halfway along the whole link in metres, including every parcel piece."""
    remaining = sum(chain['size'].values()) / 2
    for it, forwards in chain['parts']:
        if remaining > chain['size'][id(it)]:
            remaining -= chain['size'][id(it)]
            continue
        run = it[3] if forwards else it[3][::-1]
        points = [(p['lon'], p['lat']) for p in run]
        for a, b in zip(points, points[1:]):
            length = metres(a, b)
            if length and remaining <= length:
                t = remaining / length
                return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
            remaining -= length
        return points[-1]
    raise ValueError('link has no pieces')


def named_roads(links, text, midpoint=False):
    """[(name, lon, lat, link)] for every whole link of a road labelled with a name that no
    record was written for: the name as `text` spells it, and a point in the middle."""
    out, seen = [], set()
    for it in links.items:
        S = it[1]
        if not (S['label'] or '').startswith('1='):
            continue        # a road number alone
        ch = links.whole(it)
        if id(ch) in seen or id(ch) in links.used or not ch['ok']:
            continue
        seen.add(id(ch))
        run = ch['parts'][0][0][3]
        mid = run[len(run) // 2]
        lon, lat = link_midpoint(ch) if midpoint else (mid['lon'], mid['lat'])
        name, raw = shape_index.label_name(S['label']).strip(), (S.get('name') or '').strip()
        if ':' in raw and shape_index.label_text(raw).upper() == name.upper():
            name = raw      # the label has an apostrophe for the colon
        out.append((text(name), lon, lat, it))
    return out


class Plane:
    """Lon and lat as x and y in degrees of arc about the middle of some points, so that the
    nearest on the plane is the nearest on the ground. Stereographic: angles hold, and a
    distance is under 1% long within 1,000 km of the middle."""

    def __init__(self, lons, lats):
        lons, lats = np.asarray(lons, float), np.asarray(lats, float)
        self.lon0 = float(lons.mean()) if lons.size else 0.0
        self.lat0 = math.radians(float(lats.mean())) if lats.size else 0.0

    def xy(self, lons, lats):
        lam = np.radians(np.atleast_1d(np.asarray(lons, float)) - self.lon0)
        phi = np.radians(np.atleast_1d(np.asarray(lats, float)))
        k = 2 / (1 + math.sin(self.lat0) * np.sin(phi) + math.cos(self.lat0) * np.cos(phi) * np.cos(lam))
        return (np.degrees(k * np.cos(phi) * np.sin(lam)),
                np.degrees(k * (math.cos(self.lat0) * np.sin(phi) - math.sin(self.lat0) * np.cos(phi) * np.cos(lam))))

    def points(self, lons, lats):
        import shapely
        return np.asarray(shapely.points(*self.xy(lons, lats)))


def nearest(lons, lats, to_lons, to_lats):
    """For each point, the index of the nearest of the `to` points."""
    import shapely
    plane = Plane(to_lons, to_lats)
    return np.asarray(shapely.STRtree(plane.points(to_lons, to_lats)).nearest(plane.points(lons, lats)))


MAX_PIECES = 63       # a record's byte of reference words holds 126 groups, the factory's longest


def bare_entry(links, name, town, roads):
    """The entry of a street with no numbers, on one of its `roads` [(lon, lat, link)]: the
    one nearest their middle. None when every link crosses too many parcel lines for one
    record, as a long ferry route does."""
    roads = [r for r in roads if len(links.whole(r[2])['parts']) <= MAX_PIECES]
    if not roads:
        return None
    mid = (sum(r[0] for r in roads) / len(roads), sum(r[1] for r in roads) / len(roads))
    lon, lat, it = min(roads, key=lambda r: (metres(mid, r[:2]), r[:2]))
    e: dict[str, Any] = dict(street=name, name=name, town=town, posts=[], n=0, nums=[], addresses=[], lat=lat, lon=lon,
             low=(it[3][0]['lon'], it[3][0]['lat']))
    e['link'] = link_refs(links, e, 'name', 0.0, it)
    return e


def word_keys(folded, kw=1):
    """[(key, is a later word)] for a folded name: one key per word start, running to the end.
    A colon is a space in the key and starts no word, as the factory keys KAARLE IX:N KATU
    (IX N KATU, no N KATU)."""
    def units(t):
        return b''.join(ch.encode('utf-8').ljust(kw, b'\0') for ch in t.replace(':', ' '))
    starts = [0] + [j + 1 for j, c in enumerate(folded) if c == ' ' and j + 1 < len(folded)]
    return [(units(folded[p:]), p > 0) for p in starts if p < len(folded) and folded[p].isalnum()]


def shortest_keys(keys):
    """Sorted keys cut to the first letter that tells each from its neighbours, as a factory trie cuts them.

    1,100 of the 1,133 keys of the QY7 card's ADDRE014 hold one name; the rest are later
    words that several names share."""
    def common(a, b):
        n = 0
        while n < min(len(a), len(b)) and a[n] == b[n]:
            n += 1
        return n
    out = []
    for i, k in enumerate(keys):
        near = [common(k, keys[j]) for j in (i - 1, i + 1) if 0 <= j < len(keys)]
        out.append(k[:max(near, default=0) + 1])
    return out


def ladder_first(srecs):
    """(rows, pre): each row carries the next row's ladder, and pre the first.

    The unit reads a record's ladder from the 10 bytes before its row."""
    pre = srecs[0][12:22]
    rows = [r[:12] + n[12:22] for r, n in zip(srecs, srecs[1:])] + [srecs[-1][:12] + b'\0' * 10]
    return rows, pre


def house_items(nums):
    """A street's odd and even numbers as two whole-street ranges, for a row that names no
    link per number; which side each lies on is not known."""
    odd = sorted(n for n in nums if n % 2)
    even = sorted(n for n in nums if not n % 2)
    out = b''
    if odd:
        out += addre_io.house_item(odd[0], odd[-1], addre_io.SIDE_RIGHT)
    if even:
        out += addre_io.house_item(even[0], even[-1], addre_io.SIDE_LEFT)
    return out


def addre_mixed(ents, ladder_of, word_keys, prefix, df, area, ntier, kw=1, fmt=None, shorten=False):
    """(file, keys, name blocks) of an ADDRE file of entries sorted by key.

    An entry with e['ranges'] gets one row and one name record per range (continuation flag
    0x8000 past the first), any other a generic row to e['link']. word_keys(name) gives
    [(key, is a later word)]. `shorten` cuts the keys as shortest_keys does."""
    cr = 8 + kw + (4 if kw == 2 else 3)
    names, idx_of, range_idx_of = [], {}, {}
    for i, e in enumerate(ents):
        if 'ranges' in e:
            idxs = []
            for j, r in enumerate(e['ranges']):
                idxs.append(len(names))
                names.append(addre_io.name_record(e['name'] if j == 0 else '', r['la'], r['lo_word'],
                                                  ladder_of(e) if j == 0 else (),
                                                  b''.join(addre_io.house_item(it['first'], it['last'], it['flag'])
                                                           for it in r['items']),
                                                  refs=r['refs'], flags=0x18 if j == 0 else 0x19, fmt=fmt))
            range_idx_of[i] = idxs
        else:
            idx_of[i] = len(names)
            names.append(addre_io.name_record(e['name'], e['link']['la'], e['link']['lo'], ladder_of(e),
                                              house_items(e['nums']), refs=e['link']['refs'], fmt=fmt))
    bykey = collections.defaultdict(list)
    for i, e in enumerate(ents):
        for u, later in word_keys(e['name']):
            bykey[u].append((i, later))
    keys, srecs = [], []
    for u in sorted(bykey):
        start = len(srecs)
        for i, later in sorted(bykey[u], key=lambda h: h[0]):
            e = ents[i]
            if i in range_idx_of:
                for j, name_idx in enumerate(range_idx_of[i]):
                    r = e['ranges'][j]
                    flags = (0x4000 if later else 0) | (0x8000 if j else 0)
                    srecs.append(addre_io.range_record(flags, r['lo'], r['hi'], name_idx, ladder_of(e)))
            else:
                srecs.append(addre_io.street_record(0x4000 if later else 0, idx_of[i], ladder_of(e)))
        keys.append((u, start, len(srecs) - start))
    if shorten:
        assert kw == 1, kw
        keys = [(u, f, n) for u, (_, f, n) in zip(shortest_keys([k[0] for k in keys]), keys)]
    srecs, pre = ladder_first(srecs)
    d, w = frames.addre_hints(names)
    out, blocks = addre_io.assemble(prefix, keys, srecs, names, df, pre, cr, kw, area, ntier,
                                    maxkey_hint=d, namewidth_hint=w, fmt=fmt)
    return out, keys, blocks
