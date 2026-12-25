# SPDX-License-Identifier: GPL-3.0-or-later
"""Kunta and settlement of each address, from the card's own area tree and ADDRE file.

A card that keeps its factory area tree has one row per municipality and settlement as they
stood when the card was made. The factory street file says where that tree puts each street,
so it decides here. For each address:

  a. the kunta is the one its municipality key names: the OSM boundary (admin_level 8, or
     the profile's [addr] admin_level) with that ref or name, matched on its name, Finnish name or Swedish name (the tree spells some in
     Swedish, TAMMERFORS). A kunta merged away since the card was made keeps its own row,
     so where one lies inside the municipality the nearest factory record of the address's
     street picks between them, and the nearest of any street where the street is new;
  b. a street the factory has in one settlement of that kunta goes there;
  c. a street it has in several goes to the settlement of its nearest record of that name;
  d. any other street goes to the settlement of the nearest factory record in the kunta.
     Scored leave-one-street-out on the 2014 QY7 card's Finnish file, d gives the factory's
     settlement for 92.7% of addresses, against 77% for the best rule on OSM places.

The factory's no-settlement marker counts as a settlement in b and c, since the factory
writes it there; d picks a real settlement. Factory positions are level-1 parcel centres, the
precision a record's lat/lon words carry; a record whose words name no whole parcel has no
position and only counts in b and c.

The tree's settlements overlap: a village's links are listed under the larger place around
it as well, with the same numbers (ILMOPOHJA's 8 links under ORAVASAARI too). In the QY7
file 59,950 links are under two or more settlements, and where two settlements share a
street one's links lie wholly inside the other's in 13,994 of 14,065 cases. So an address
also goes to every settlement that lists at least half of the links its own settlement
holds at the factory position that placed it (Settler.extra).
"""
import collections
import os
import sys
from typing import Any

import numpy as np
import shapely

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import addr_links  # noqa: E402
import addre_io  # noqa: E402
import clarion_bg  # noqa: E402
import icode_io  # noqa: E402

MERGED_REACH = 0.1     # degrees of latitude, about 11 km, from a merged kunta's record to an address
STREET_REACH = 0.03    # degrees, about 3 km: a level-1 parcel is 2.3 km high, and a record sits at its centre
KUNTA_TOWN = 'a: kunta by town name'
PATH_TOWN = 't: settlement named like the town'
KUNTA_PATHS = ('a: municipality number', 'a: merged kunta by position', 'a: kunta by position only', KUNTA_TOWN)
PATHS = ('b: one factory settlement', 'c: nearest same-name record', 'd: nearest factory record',
         'd: no factory record, marker', PATH_TOWN)


KUNTA_SEP = '\x1f'      # between a repeated kunta name and its ladder in an area_tree key


def kunta_name(key):
    """The row's own name of an area_tree key."""
    return key.split(KUNTA_SEP)[0]


def spellings(name):
    """The ways the card may spell an OSM municipality name. Poland's rural gmina is `gmina X`
    in OSM; the card has it as X (GMINA) where a town X has a row of its own, else as X.
    A Danish kommune is `X Kommune` in OSM and X on the card. A Swedish one is `X kommun` or
    the genitive `Xs kommun` (Tierps kommun, but Vännäs kommun), and X on the card."""
    if name.lower().startswith('gmina '):
        return [name[6:] + ' (GMINA)', name[6:]]
    if name.lower().endswith(' kommune'):
        return [name[:-8], name]
    if name.lower().endswith(' kommun'):
        bare = name[:-7]
        return [bare, bare[:-1]] if bare.endswith('s') else [bare]
    return [name]


def area_tree(ic, iso, codec, lang=None):
    """({kunta: (ladder, {settlement: index})}, tier labels) of every row one level above the
    deepest. The settlement count is the factory's no-settlement marker. lang: the frame of that language
    rather than the file's first (the first is German on the EU 2011 card)."""
    ordinal = icode_io.iso_ordinal(ic, iso)
    labels = icode_io.iso_entry(ic, ordinal)[1]
    frames = icode_io.area_frames(ic)
    _lang, base = next((f for f in frames if f[0] == lang), frames[0])
    out = {}

    def walk(row, path):
        for r in icode_io.children(ic, base, row):
            if len(path) + 2 < len(labels):
                walk(r, path + [r.idx])
                continue
            name = r.name.decode(codec)
            if name in out:
                # Poland has 94 gmina names twice or more (OSIEK four times): the later rows
                # carry their ladder in the key; kunta_name() gives the row's own name back
                name = '%s%s%s' % (name, KUNTA_SEP, '.'.join(map(str, path + [r.idx])))
            out[name] = (tuple(path + [r.idx]), {c.name.decode(codec): c.idx for c in icode_io.children(ic, base, r)})
    walk(icode_io.read_list(ic, base)[ordinal], [ordinal])
    return out, labels


def folder(fmt):
    """The comparison form of a name: the card's spelling folded as a search key."""
    seen = {}       # a country's addresses repeat a few hundred thousand names millions of times
    def fold(s):
        got = seen.get(s)
        if got is None:
            got = seen[s] = addre_io.fold_key(fmt.text((s or '').strip().upper()).decode(fmt.codec)).upper()
        return got
    return fold



def factory_records(addre, fmt, tree):
    """[(kunta, street name, settlement index, lat or None, lon or None, link)] of a factory
    ADDRE file; the link is the record's parcel code and references."""
    kunta_of = {path: k for k, (path, _) in tree.items()}
    out, cur = [], None
    for r in addre.names:
        p = addre_io.parse_name_record(r, fmt)
        if p['name'] is not None:
            lv = tuple(p['levels'])
            cur = (kunta_of.get(lv[:-1]), p['name'], lv[-1])
        if cur is None or cur[0] is None:
            continue
        try:
            row, col = clarion_bg.parcel_rowcol(1, p['lat'], p['lon'])
            lat, lon = (row + .5) / 48, (col + .5) / 32 - 924
        except AssertionError:
            lat = lon = None
        out.append(cur + (lat, lon, (p['lat'], p['lon'], tuple(p['refs']))))
    return out


def tree_records(remap, tree):
    """factory_records' shape for a tree written anew (icode_rebuild.py): one record per position
    of a place (a row of several namesakes has one for each), named by no street, so rule d
    sends an address to the nearest place of its gmina and rules b and c, which follow the 2011
    card's streets, do not apply."""
    kunta_of = {path: k for k, (path, _) in tree.items()}
    deepest = max(len(lad) for lad, _n, _ll in remap.tree)
    places = getattr(remap, 'places', {})
    return [(kunta_of[lad[:-1]], '', lad[-1], p[0], p[1]) for lad, _n, ll in remap.tree
            if len(lad) == deepest and ll and lad[:-1] in kunta_of for p in places.get(lad) or [ll]]


class Centres:
    """Unique positions with a Counter of labels each, for nearest-label queries."""

    def __init__(self, items):
        by = collections.defaultdict(collections.Counter)
        for lat, lon, label in items:
            by[(lat, lon)][label] += 1
        self.keys = sorted(by)
        self.counts = [by[k] for k in self.keys]
        if self.keys:
            lats, lons = [k[0] for k in self.keys], [k[1] for k in self.keys]
            self.plane = addr_links.Plane(lons, lats)
            self.tree = shapely.STRtree(self.plane.points(lons, lats))

    def __bool__(self):
        return bool(self.keys)

    def nearest(self, lat, lon, spots=False):
        """The most common label at each point's nearest position; equal distances pool their
        counts. With `spots`, (label, the positions pooled) instead."""
        x = np.atleast_1d(np.asarray(lat, float))
        pairs = self.tree.query_nearest(self.plane.points(lon, lat), all_matches=True)
        pooled = collections.defaultdict(collections.Counter)
        where = collections.defaultdict(list)
        for i, j in zip(*pairs):
            pooled[int(i)].update(self.counts[int(j)])
            where[int(i)].append(self.keys[int(j)])
        if spots:
            return [(best(pooled[i]), where[i]) for i in range(len(x))]
        return [best(pooled[i]) for i in range(len(x))]


def best(counter):
    """The label with the most records; the lowest wins a tie, so a run gives the same answer twice."""
    return min(counter.items(), key=lambda kv: (-kv[1], kv[0]))[0]


class Settler:
    @staticmethod
    def municipality_key(svf):
        key = str(svf or '').strip()
        return int(key) if key.isdecimal() else key.casefold()

    def __init__(self, tree, records, municipalities, fold, town_first=False):
        """tree from area_tree, records from factory_records, municipalities {key: [names]}.

        town_first is for rows whose municipality key names no kunta, or that have none, but
        have a town (OSM addr:city): the kunta is the nearest of those named like the town or
        holding a settlement of that name, and the settlement the one of that name, before
        the street rules b to d."""
        self.tree, self.fold = tree, fold
        self.town_first = town_first
        self.by_town = collections.defaultdict(set)     # folded town: kunta keys
        self.town_idx = {}                              # (kunta, folded town): settlement index
        for k, (_, sett) in tree.items():
            self.by_town[fold(kunta_name(k))].add(k)
            for name, idx in sett.items():
                self.by_town[fold(name)].add(k)
                self.town_idx.setdefault((k, fold(name)), idx)
        self.none = {k: len(s) for k, (_, s) in tree.items()}
        # a name several rows carry (Poland has 94 such) says nothing about which of them a key
        # means: its rows are all candidates and the nearest factory record picks (self.among)
        named = collections.defaultdict(set)
        for k in tree:
            named[fold(kunta_name(k))].add(k)
        self.bykey = {name: min(rows) for name, rows in named.items() if len(rows) == 1}
        self.among = {}
        self.sibling = {}     # key: {parent ladder: the row of the key's first spelling under it}
        self.kunta_of = {}
        for key, names in municipalities.items():
            hit, first = set(), set()
            for n in names:
                rows = [named[f] for f in map(fold, spellings(n)) if f in named]
                hit.update(*rows)
                first |= rows[0] if rows else set()
            if len(hit) == 1:
                self.kunta_of[self.municipality_key(key)] = hit.pop()
            elif hit:
                # every row of any spelling: the name alone does not say which part of the country
                # it is (gmina Boleslawiec is BOLESLAWIEC (GMINA) in one voivodeship and a second
                # BOLESLAWIEC in another). The first spelling's row wins inside one parent.
                self.among[self.municipality_key(key)] = sorted(hit)
                for k in first:
                    self.sibling.setdefault(self.municipality_key(key), {})[tree[k][0][:-1]] = k
        shared = {k for rows in self.among.values() for k in rows}
        self.merged = sorted(set(tree) - set(self.kunta_of.values()) - shared)
        self.shared = sorted(shared)
        self.streets = collections.defaultdict(lambda: collections.defaultdict(list))
        self.listed = collections.defaultdict(set)      # (kunta, name, link): its settlements
        self.spot = collections.defaultdict(list)       # (kunta, lat, lon): (settlement, name, link)
        self.extra = []
        located = collections.defaultdict(list)
        for k, name, s, lat, lon, *link in records:
            self.streets[k][fold(name)].append((s, lat, lon))
            if link:
                self.listed[(k, fold(name), link[0])].add(s)
                self.spot[(k, lat, lon)].append((s, fold(name), link[0]))
            if lat is not None:
                located[k].append((lat, lon, s))
        self.located = located
        self.real = {k: Centres([(la, lo, s) for la, lo, s in v if s != self.none[k]]) for k, v in located.items()}

    def merged_home(self, lat, lon, keys):
        """{merged kunta: the municipality key most of its record positions fall nearest to}.
        A row that shares its name with another counts as merged when no address of a key
        with that name is near its records: Norway's 2020 mergers took SANDE in Vestfold, OS
        in Hordaland, BØ in Telemark and LARDAL, and each name lives on in another county."""
        known = keys != ''
        if not known.any():
            return {}
        lat, lon, keys = lat[known], lon[known], keys[known]
        plane = addr_links.Plane(lon, lat)
        tree = shapely.STRtree(plane.points(lon, lat))
        out = {}
        named = collections.defaultdict(list)     # shared row: the addresses of the keys with its name
        shared = set(self.shared)
        if shared:
            at = collections.defaultdict(list)
            for j, key in enumerate(keys):
                if key in self.among:
                    at[key].append(j)
            for key, js in at.items():
                for k in self.among[key]:
                    named[k] += js
        for k in self.merged + self.shared:
            pts = sorted({(la, lo) for la, lo, _ in self.located.get(k, ())})
            if not pts:
                continue
            here = plane.points([p[1] for p in pts], [p[0] for p in pts])
            if k in named:
                own = shapely.STRtree(plane.points(lon[named[k]], lat[named[k]]))
                if len(own.query_nearest(here, max_distance=MERGED_REACH)[1]):
                    continue
            elif k in shared:
                continue
            # no address that near: the rows cover an area the kunta is not in
            got = tree.query_nearest(here, max_distance=MERGED_REACH)[1]
            if len(got):
                counts = collections.Counter(keys[j] for j in got)
                out[k] = min(counts, key=lambda key: (-counts[key], isinstance(key, str), key))
        return out

    def assign(self, rows, *, boundary_keys=False):
        """(kunta, settlement index, kunta path, settlement path) per row, rows being dicts with
        lat, lon, svf (municipality key), street and street_swe; and {merged kunta: key}."""
        n = len(rows)
        lat = np.array([r['lat'] for r in rows], float)
        lon = np.array([r['lon'] for r in rows], float)
        keys = np.array([self.municipality_key(r['svf']) for r in rows], dtype=object)
        home = self.merged_home(lat, lon, keys)
        kunta: list[Any] = [None] * n
        khow: list[Any] = [KUNTA_PATHS[0]] * n
        how: list[Any] = [None] * n
        everyone = None
        by_municipality = collections.defaultdict(list)
        for i, key in enumerate(keys):
            by_municipality[key].append(i)
        for c, group in by_municipality.items():
            idx = np.array(group)
            known = self.kunta_of.get(c)
            if known is None and isinstance(c, str) and c:
                known = self.bykey.get(self.fold(c))
            cand = sorted({k for k, h in home.items() if h == c} | ({known} if known else set()) | set(self.among.get(c, ())))
            if len(cand) == 1:
                for i in idx:
                    kunta[i] = cand[0]
                continue
            if cand:
                cen, tag = Centres([(la, lo, k) for k in cand for la, lo, _ in self.located.get(k, ())]), KUNTA_PATHS[1]
            else:
                if c and boundary_keys and not self.town_first:
                    raise SystemExit('OSM municipality %r has no kunta in the factory area tree' % c)
                everyone = everyone or Centres([(la, lo, k) for k, v in self.located.items() for la, lo, _ in v])
                cen, tag = everyone, KUNTA_PATHS[2]
                if self.town_first:
                    idx = self._by_town(rows, idx, lat, lon, kunta, khow, c if isinstance(c, str) else '')
                    if not len(idx):
                        continue
            prefer = self.sibling.get(c, {}) if cand else {}
            for i, k in zip(idx, cen.nearest(lat[idx], lon[idx])):
                k = prefer.get(self.tree[k][0][:-1], k)
                kunta[i] = k
                if k != known:
                    khow[i] = tag
            if len(cand) > 1:
                for i, k in self._by_street(rows, idx, lat, lon, cand).items():
                    kunta[i] = k = prefer.get(self.tree[k][0][:-1], k)
                    khow[i] = KUNTA_PATHS[0] if k == known else KUNTA_PATHS[1]
        settle: list[Any] = [None] * n
        self.extra = [()] * n       # per row, the other settlements that list its links
        groups = collections.defaultdict(list)
        towned = {}
        for i, r in enumerate(rows):
            t = self.town_idx.get((kunta[i], self.fold(r.get('town')))) if self.town_first and r.get('town') else None
            if t is not None:
                towned[i] = t
        for i, r in enumerate(rows):
            st = self.streets[kunta[i]]
            name = next((f for f in (self.fold(r['street']), self.fold(r.get('street_swe'))) if f and f in st), None)
            groups[(kunta[i], name)].append(i)
        for (k, name), idx in sorted(groups.items(), key=lambda g: (g[0][0], g[0][1] or '')):
            idx = np.array(idx)
            spots = [()] * len(idx)
            if name is None:
                if self.real.get(k):
                    got, tag = self.real[k].nearest(lat[idx], lon[idx], spots=True), PATHS[2]
                    got, spots = zip(*got)
                else:
                    got, tag = [self.none[k]] * len(idx), PATHS[3]
            else:
                recs = self.streets[k][name]
                kinds = {s for s, _, _ in recs}
                if len(kinds) == 1:
                    got, tag = [kinds.pop()] * len(idx), PATHS[0]
                else:
                    (got, spots), tag = self._same_name(recs, lat[idx], lon[idx]), PATHS[1]
            for i, s, at in zip(idx, got, spots):
                if i in towned and towned[i] != s:
                    settle[i], how[i] = towned[i], PATH_TOWN       # extra stays (): no factory position chose it
                    continue
                settle[i] = s
                how[i] = tag
                self.extra[i] = self._others(k, s, name, at)
        return list(zip(kunta, settle, khow, how)), home

    def _by_street(self, rows, idx, lat, lon, cand):
        """{row: the candidate kunta with the nearest factory record of the row's street name},
        for the rows with one within STREET_REACH. The nearest record of any street is a parcel
        centre and picks the neighbouring old row along the old boundary; the factory's own
        entry for the street says which row it is in."""
        groups = collections.defaultdict(list)
        for i in idx:
            names = [f for f in (self.fold(rows[i]['street']), self.fold(rows[i].get('street_swe'))) if f]
            name = next((f for f in names if any(f in self.streets[k] for k in cand)), None)
            if name:
                groups[name].append(i)
        out = {}
        for name, ii in groups.items():
            pos = sorted({(la, lo, k) for k in cand for _s, la, lo in self.streets[k].get(name, ()) if la is not None})
            if not pos:
                continue
            plane = addr_links.Plane([p[1] for p in pos], [p[0] for p in pos])
            tree = shapely.STRtree(plane.points([p[1] for p in pos], [p[0] for p in pos]))
            ii = np.array(ii)
            a, b = tree.query_nearest(plane.points(lon[ii], lat[ii]), max_distance=STREET_REACH, all_matches=True)
            near = collections.defaultdict(set)
            for x, y in zip(a, b):
                near[int(ii[x])].add(pos[int(y)][2])
            # equally near records of two rows (one parcel on the old boundary) leave it to position
            out.update((i, ks.pop()) for i, ks in near.items() if len(ks) == 1)
        return out

    def _by_town(self, rows, idx, lat, lon, kunta, khow, key=''):
        """Give the rows whose town names a kunta or a settlement their kunta: the only one of
        that name, or the nearest of them by factory record. A row with no town goes by its
        municipality key (the boundary's name) the same way. Returns the rows left over."""
        groups, rest = collections.defaultdict(list), []
        for i in idx:
            town = rows[i].get('town') or key
            cand = self.by_town.get(self.fold(town)) if town else None
            if cand:
                groups[tuple(sorted(cand))].append(i)
            else:
                rest.append(i)
        for cand, ii in groups.items():
            ii = np.array(ii)
            located = [(la, lo, k) for k in cand for la, lo, _ in self.located.get(k, ())]
            if len(cand) == 1 or not located:
                got = [cand[0]] * len(ii) if len(cand) == 1 else None
            else:
                got = Centres(located).nearest(lat[ii], lon[ii])
            if got is None:
                rest.extend(ii.tolist())
                continue
            for i, k in zip(ii, got):
                kunta[i], khow[i] = k, KUNTA_TOWN
        return np.array(sorted(rest), dtype=int)

    def _others(self, k, s, name, spots):
        """The settlements besides s that list at least half of the links s holds at these
        positions, of one street or of any when name is None."""
        links = {(nm, link) for la, lo in spots for t, nm, link in self.spot.get((k, la, lo), ())
                 if t == s and name in (None, nm)}
        n = collections.Counter(t for nm, link in links for t in self.listed[(k, nm, link)] if t != s)
        return tuple(sorted(t for t, c in n.items() if 2 * c >= len(links)))

    @staticmethod
    def _same_name(recs, lat, lon):
        """(settlement per point, the factory positions that gave it). A street with no
        located record gives the place its unlocated ones are filed under, so _others still
        finds a settlement that lists the same links (Aarhus: CITY's 348 records, none with a
        position, 347 of them under AARHUS C too)."""
        pos = [(la, lo, s) for s, la, lo in recs if la is not None]
        if not pos:
            return [best(collections.Counter(s for s, _, _ in recs))] * len(lat), [((None, None),)] * len(lat)
        return zip(*Centres(pos).nearest(lat, lon, spots=True))


NAMED_ROWS = 0.5    # the lowest share before the fix was Norway's 329 of 428, merged rows and all


def enough_named(S):
    """Stop when OSM's municipality names find under half of the card's kunta rows.

    Unnamed rows are placed by the vote meant for a few merged ones, and that vote files
    whole towns under a neighbour when every row goes through it."""
    named = set(S.kunta_of.values()) | set(S.shared)
    if len(named) >= NAMED_ROWS * len(S.tree):
        return
    raise SystemExit('OSM municipality names match %d of the card\'s %d kunta rows; settle.spellings() or '
                     '[addr] admin_level does not fit this country' % (len(named), len(S.tree)))


def counts(rows, out, fold):
    """{path: (addresses, streets)} for the kunta paths and the settlement paths. A street is a
    kunta and folded name, counted on the path its first address took."""
    res = {}
    for col, paths in ((2, KUNTA_PATHS), (3, PATHS)):
        adr = collections.Counter(o[col] for o in out)
        seen = {}
        for r, o in zip(rows, out):
            seen.setdefault((o[0], fold(r['street'])), o[col])
        st = collections.Counter(seen.values())
        res.update({p: (adr[p], st[p]) for p in paths if adr[p]})
    return res
