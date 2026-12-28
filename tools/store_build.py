# SPDX-License-Identifier: GPL-3.0-or-later
"""The country and cell layers of a card built from a recipe (build.py --recipe).

Layer 1, store/countries/<iso>/: what one country's extract gives, independent of every other
country. roads.json and turns.json cut at the country's own relation, each way naming its
country; level5.json, the coarse-level pick over that country's roads alone; bg.pickle, the
background shapes cut at the relation, with inside.wkb, its outline; and the facility lists
the profile turns on (cameras, icons, pois, stations, ramps).

Layer 2, store/cells/<cell>/: the finished tile of one cell, made from the stock tile and the
products of the countries in it: roads (joined road sets, the joined level-5 picks), section
4, background (the joined extracts), cameras and icons. Its key holds the keys of those
countries' products and nothing of the others, so a country added elsewhere leaves it as it
is. The coarse graph's words and flags are not in it: the card layer writes them into its
own copy, since they come from every cell at once.

Each step has its own stamp (store.py), so a run that stops part way picks up at the step that
did not finish, and a country or cell that failed leaves the finished ones alone.
"""
import json
import os
import re
import shutil

import clarion_profile
import store

TOOLS = os.path.dirname(os.path.abspath(__file__))


def tool(name):
    return os.path.join(TOOLS, name)


def imports_of(paths):
    """The tool files paths import, theirs too, found by name in tools/."""
    seen, todo = set(), [os.path.abspath(p) for p in paths]
    while todo:
        p = todo.pop()
        if p in seen or not os.path.exists(p):
            continue
        seen.add(p)
        with open(p, encoding='utf-8') as f:
            text = f.read()
        for m in re.finditer(r'^\s*(?:from\s+(\w+)\s+import|import\s+([\w, ]+))', text, re.M):
            for name in (m.group(1) or m.group(2)).split(','):
                q = os.path.join(TOOLS, name.strip() + '.py')
                if os.path.exists(q):
                    todo.append(q)
    return sorted(seen)


def code_files(*names):
    """The files a step's key hashes: the tools named, everything they import, and this file
    and store.py, which hold the tools' command lines and how a step is kept."""
    return imports_of([tool(n) for n in names]) + [os.path.abspath(__file__), os.path.abspath(store.__file__)]


def code(*names):
    """The key of the tools named: the hash of code_files."""
    return store.code_key(*code_files(*names))


def pbf_key(path):
    """An extract as an input, by name, size and time, so a store read from two machines agrees."""
    st = os.stat(path)
    return [os.path.basename(path), st.st_size, st.st_mtime_ns]


class Country:
    """One country of the recipe: its profile, extract and the keys of its product's steps.
    The keys come from the inputs alone, so a cell can name them without building them."""

    def __init__(self, Q, prof, pbf, addresses, local, area, root):
        self.Q, self.prof, self.pbf, self.addresses, self.local = Q, prof, pbf, addresses, local or {}
        self.name, self.iso = Q.name, Q.country
        if area is None and len(Q.areas) == 1:
            area = next(iter(Q.areas))
        if area not in Q.areas:
            raise SystemExit('recipe: %s needs area = one of %s' % (Q.name, ', '.join(Q.areas) or 'none'))
        self.area = area
        self.A = Q.areas[area]
        self.cells = list(self.A.get('cells') or Q.cells)
        self.relations = list(self.A['relations'])
        self.dir = os.path.join(root, 'countries', str(Q.country))
        self.raw = merge(Q.raw, self.local)
        self.B = self.raw.get('build', {})
        self.keys = self._keys()

    def path(self, name):
        return os.path.join(self.dir, name)

    def _keys(self):
        if not self.pbf or not os.path.exists(self.pbf):
            raise SystemExit('recipe: no extract for %s (%s)' % (self.name, self.pbf))
        pbf, rel, B = pbf_key(self.pbf), self.relations, self.B
        box = self.A.get('bbox')
        roads = ['roads', pbf, rel, self.iso, code('osm_roads.py', 'osm_turns.py')]
        if self.Q.assumed_speeds:
            roads += [self.Q.assumed_speeds, self.Q.speed_unit, code('assumed_speeds.py', 'rd_encode.py')]
        if self.Q.avoid_4wd_roads:
            roads += ['avoid 4wd', code('assumed_speeds.py', 'rd_encode.py')]
        k = {'roads': store.key(roads)}
        k['level5'] = store.key(['level5', k['roads'], self.raw.get('roads'), self.Q.level5_share,
                                 self.Q.fmt.name, code('rd_build.py')])
        k['bg'] = store.key(['bg', pbf, rel, B.get('background_admin'), bool(B.get('background_border')),
                             B.get('background_seats'), code('bg_osm.py')])
        if B.get('cameras'):
            k['cameras'] = store.key(['cameras', pbf, rel, box, code('extract_cameras.py')])
        if B.get('map_icons'):
            icons = self.raw.get('icons', {})
            k['icons'] = store.key(['icons', pbf, rel, box, icons.get('chains', []), icons.get('plain'),
                                    code('map_icons.py')])
        if B.get('point') and self.Q.fmt.refer_v5:
            k['pois'] = store.key(['pois', pbf, rel, B.get('poi_genres'), code('extract_pois.py')])
        if B.get('ev'):
            k['ev'] = store.key(['ev', pbf, rel, B.get('ev_plugs'), code('extract_ev.py')])
        if B.get('frway'):
            k['frway'] = store.key(['frway', pbf, B.get('frway_refs'), B.get('frway_names'), code('extract_frway.py')])
        return k

    def key(self):
        """The product's key: every step's, and the address source the search steps read."""
        return store.key([self.keys, self.addresses and pbf_key(self.addresses)])

    def need(self, *steps):
        """Stop unless these steps of the product are finished with today's keys."""
        off = [s for s in steps if s in self.keys and not store.done(self.dir, s, self.keys[s])]
        if off:
            raise SystemExit('the product of %s lacks %s; run step country.%s' % (self.name, ', '.join(off), self.name))

    def steps(self, run):
        """[(step name, fn)] of the product; each is skipped when its stamp holds."""
        rel = ','.join(map(str, self.relations))
        box = ['--bbox', ','.join(map(str, self.A['bbox']))] if self.A.get('bbox') else []
        B, k, pbf = self.B, self.keys, self.pbf

        def roads(part):
            ta = os.path.join(part, 'turns_all.json')
            run(tool('osm_turns.py'), pbf, ta)
            run(tool('osm_roads.py'), pbf, os.path.join(part, 'roads.json'), '--public', '--relations', rel,
                '--turns', ta, os.path.join(part, 'turns.json'), '--ramp-names', '--country', str(self.iso),
                '--cut-at-border', '--ferry-water', '--cut-off', os.path.join(part, 'cut_off.json'),
                '--profile', self.prof)

        def level5(part):
            run(tool('rd_build.py'), '--profile', self.prof, '--level5-out', os.path.join(part, 'level5.json'),
                self.path('roads.json'))

        def bg(part):
            out = os.path.join(part, 'bg.pickle')
            run(tool('bg_osm.py'), 'extract', pbf, out, '--relation', rel, '--clip',
                *(['--admin', B['background_admin']] if B.get('background_admin') else []),
                *(['--border'] if B.get('background_border') else []),
                *(['--seats', ','.join(B['background_seats'])] if B.get('background_seats') else []))
            import pickle
            with open(out, 'rb') as f:
                inside = pickle.load(f)['inside']
            with open(os.path.join(part, 'inside.wkb'), 'wb') as f:
                f.write(inside)

        def cameras(part):
            run(tool('extract_cameras.py'), pbf, os.path.join(part, 'cameras.json'), *box, '--relations', rel)

        def icons(part):
            chains = os.path.join(part, 'chains.json')
            with open(chains, 'w') as f:
                json.dump(self.raw.get('icons', {}).get('chains', []), f)
            plain = self.raw.get('icons', {}).get('plain')
            run(tool('map_icons.py'), 'extract', pbf, os.path.join(part, 'icons.json'), '--chains', chains, *box,
                '--relations', rel, '--boundary-out', os.path.join(part, 'boundary.wkb'),
                *(['--plain', ','.join(plain)] if plain else []))

        def pois(part):
            run(tool('extract_pois.py'), pbf, os.path.join(part, 'pois.json'), '--relations', rel,
                *(['--genres', B['poi_genres']] if B.get('poi_genres') else []))

        def ev(part):
            run(tool('extract_ev.py'), pbf, os.path.join(part, 'stations.json'), '--relations', rel,
                *(['--plugs', B['ev_plugs']] if B.get('ev_plugs') else []))

        def frway(part):
            run(tool('extract_frway.py'), pbf, os.path.join(part, 'ramps.json'),
                *(['--refs', B['frway_refs']] if B.get('frway_refs') else []),
                *(['--names', B['frway_names']] if B.get('frway_names') else []))

        made = {'roads': (roads, ['roads.json', 'turns_all.json', 'turns.json', 'cut_off.json']), 'level5': (level5, ['level5.json']),
                'bg': (bg, ['bg.pickle', 'inside.wkb']), 'cameras': (cameras, ['cameras.json']),
                'icons': (icons, ['icons.json', 'chains.json', 'boundary.wkb']), 'pois': (pois, ['pois.json']),
                'ev': (ev, ['stations.json']), 'frway': (frway, ['ramps.json'])}

        def all_steps():
            for name in k:
                fn, files = made[name]
                store.step(self.dir, name, k[name], files, fn)
            store.write(self.path('product.json'), json.dumps(dict(
                profile=self.name, iso=self.iso, area=self.area, cells=self.cells, key=self.key(), steps=k),
                indent=1).encode())
        return all_steps


def merge(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def countries_in(cell, countries):
    return [c for c in countries if cell in c.cells]


FERRY_MARGIN = 1.0     # degrees round a cell: past rd_build's CELL_MARGIN, so no ferry it reads is missed


class Cell:
    """One cell's finished tile from the stock tile and the products of the countries in it,
    under the lead profile's settings (the first country of the recipe)."""

    def __init__(self, name, countries, lead, root, scratch, base_key, plan):
        self.name, self.lead = name, lead
        self.countries = countries_in(name, countries)
        if not self.countries:
            raise SystemExit('cell %s: no country of the recipe lists it' % name)
        self.dir = os.path.join(root, 'cells', name)
        self.scratch = os.path.join(scratch, name)
        self.plan, self.base_key, self._k, self._ferries = plan, base_key, None, None

    @property
    def keys(self):
        # read once the card's join has run: the ferries near the cell are an input
        if self._k is None:
            self._k = self._keys(self.base_key)
        return self._k

    def ferries(self):
        """What the card's whole join decided about the ferries near the cell."""
        if self._ferries is None:
            import roads_join
            if not os.path.exists(self.plan):
                raise SystemExit('cell %s needs the ferry plan of step join first' % self.name)
            with open(self.plan) as f:
                self._ferries = roads_join.near(json.load(f), clarion_profile.cell_box(self.name), FERRY_MARGIN)
        return self._ferries

    def path(self, name):
        return os.path.join(self.dir, name)

    def tile(self):
        """The finished tile, before the card layer's coarse words and flags."""
        return self.path(self.name + '.DAT')

    def _keys(self, base_key):
        lead, B = self.lead, self.lead['B']
        by = [(q.iso, q.keys['roads'], q.keys['level5'], q.keys['bg']) for q in self.countries]
        k = {'roads': store.key(['cell-roads', self.name, base_key, lead['cfg'], by, self.ferries(),
                                 code('rd_build.py', 'road_strip.py', 'roads_join.py', 'lev_add_roads.py')])}
        k['sec4'] = store.key(['sec4', k['roads'], bool(B.get('sec4')), bool(B.get('signposts')), lead['iso'],
                               code('sec4_write.py', 'sec4_check.py')])
        k['bg'] = store.key(['bg', k['sec4'], B.get('background'), bool(B.get('background_border')), B.get('background_bays'),
                             [q.keys['bg'] for q in self.countries], code('bg_osm.py')])
        k['tile'] = store.key(['tile', k['bg'], [(q.iso, q.keys.get('cameras'), q.keys.get('icons'), q.keys['roads'])
                                                 for q in self.countries],
                               B.get('cameras'), B.get('map_icons'), lead['cfg'].get('icons'),
                               code('camera_write.py', 'map_icons.py')])
        return k

    def key(self):
        return self.keys['tile']

    def steps(self, run, factory_tile, background_apply):
        """fn() that makes the cell, step by step."""
        lead, B, c = self.lead, self.lead['B'], self.name
        prof = lead['prof']
        work = self.scratch

        def osm_names():
            return 'names' in (B.get('background') or '').split(',')

        def roads(part):
            for q in self.countries:
                q.need('roads', 'level5', *(['bg'] if osm_names() else []))
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work)
            stripped = os.path.join(work, c + '.stripped.DAT')
            run(tool('road_strip.py'), '--profile', prof, '--cells', c, factory_tile, stripped)
            joined, turns = os.path.join(work, 'roads.json'), os.path.join(work, 'turns.json')
            plan = os.path.join(work, 'ferries.json')
            with open(plan, 'w') as f:
                json.dump(self.ferries(), f)
            run(tool('roads_join.py'), '--plan', plan, joined, *[q.path('roads.json') for q in self.countries])
            run(tool('roads_join.py'), '--turns', turns, *[q.path('turns.json') for q in self.countries])
            args = ['--keep-names'] * bool(B.get('keep_names')) + ['--upper-names'] * bool(B.get('upper_names'))
            if B.get('turn_restrictions'):
                args += ['--turn-restrictions', turns]
            if B.get('coarse_graph'):
                args += ['--coarse-words']
            drop = []
            if osm_names():
                # the card's own labels inside the countries of the cell give way to OSM's
                inside = os.path.join(work, 'inside.wkb')
                union_wkb([q.path('inside.wkb') for q in self.countries], inside)
                drop = ['--drop-names', inside]
            picks = ','.join(q.path('level5.json') for q in self.countries)
            run(tool('rd_build.py'), '--profile', prof, *args, '--level5', picks, '--split', work, c, joined)
            run(tool('rd_build.py'), '--profile', prof, *args, *drop,
                '--shape-index', os.path.join(part, c + '.shapes.json'),
                *(['--signposts', os.path.join(part, c + '.signs.json')] if B.get('signposts') else []),
                stripped, os.path.join(part, c + '.roads.DAT'), c, os.path.join(work, c + '.ways.json'))
            if not B.get('signposts'):
                with open(os.path.join(part, c + '.signs.json'), 'w') as f:
                    f.write('{}')

        def sec4(part):
            dest = os.path.join(part, c + '.sec4.DAT')
            if B.get('sec4'):
                signs = ['--signposts', self.path(c + '.signs.json')] if B.get('signposts') else []
                run(tool('sec4_write.py'), self.path(c + '.roads.DAT'), dest, '--country', lead['iso'],
                    '--parcel-countries', *signs)
                if signs:
                    run(tool('sec4_check.py'), dest, '--sidecar', self.path(c + '.signs.json'))
            else:
                shutil.copyfile(self.path(c + '.roads.DAT'), dest)

        def bg(part):
            dest = os.path.join(part, c + '.bg.DAT')
            if not B.get('background'):
                shutil.copyfile(self.path(c + '.sec4.DAT'), dest)
                return
            for q in self.countries:
                q.need('bg')
            os.makedirs(work, exist_ok=True)
            areas = os.path.join(work, 'bg.pickle')
            lon0, lat0, lon1, lat1 = clarion_profile.cell_box(c)
            run(tool('bg_osm.py'), 'merge', areas, *[q.path('bg.pickle') for q in self.countries],
                '--box', '%g,%g,%g,%g' % (lon0 - 0.25, lat0 - 0.25, lon1 + 0.25, lat1 + 0.25))
            background_apply(prof, areas, B, [(self.path(c + '.sec4.DAT'), dest)])
            os.remove(areas)

        def finished(part):
            dest = os.path.join(part, c + '.DAT')
            src = self.path(c + '.bg.DAT')
            have_cams = [q for q in self.countries if 'cameras' in q.keys]
            have_icons = [q for q in self.countries if 'icons' in q.keys]
            if not have_cams and not have_icons:
                shutil.copyfile(src, dest)
                return
            tiles = os.path.join(work, 'tiles')
            shutil.rmtree(tiles, ignore_errors=True)
            os.makedirs(tiles)
            shutil.copyfile(src, os.path.join(tiles, c + '.DAT'))
            fmt = lead['fmt']
            if have_cams:
                import camera_write
                cams = []
                for q in have_cams:
                    q.need('cameras', 'roads')
                    with open(q.path('roads.json')) as f:
                        got, _filled = camera_write.load_cameras(q.path('cameras.json'), json.load(f),
                                                                 q.raw.get('roads', {}).get('speed_unit', 'km/h'))
                    cams += got
                made = os.path.join(work, 'cam')
                shutil.rmtree(made, ignore_errors=True)
                _report, missing = camera_write.write_cameras_area(cams, tiles, made, fmt)
                print('cameras placed in %s: %d of %d' % (c, len(cams) - len(missing), len(cams)))
                if os.path.exists(os.path.join(made, c + '.DAT')):
                    shutil.copyfile(os.path.join(made, c + '.DAT'), os.path.join(tiles, c + '.DAT'))
            if have_icons:
                import map_icons
                from shapely.ops import unary_union
                listed, shapes = [], []
                for q in have_icons:
                    q.need('icons')
                    with open(q.path('icons.json')) as f:
                        listed += json.load(f)
                    shapes.append(map_icons.load_boundary(q.path('boundary.wkb')))
                plain = lead['cfg'].get('icons', {}).get('plain')
                kinds = map_icons.replaced_kinds(tuple(plain)) if plain else None
                made = os.path.join(work, 'icons')
                shutil.rmtree(made, ignore_errors=True)
                report = map_icons.write_icons_area(listed, tiles, made, fmt, boundary=unary_union(shapes), kinds=kinds)
                print('icons placed in %s: %s' % (c, ', '.join('%s %d' % kv for kv in sorted(report.items()))))
                if os.path.exists(os.path.join(made, c + '.DAT')):
                    shutil.copyfile(os.path.join(made, c + '.DAT'), os.path.join(tiles, c + '.DAT'))
            shutil.copyfile(os.path.join(tiles, c + '.DAT'), dest)

        k = self.keys

        def all_steps():
            store.step(self.dir, 'roads', k['roads'], [c + '.roads.DAT', c + '.shapes.json', c + '.signs.json'], roads)
            store.step(self.dir, 'sec4', k['sec4'], [c + '.sec4.DAT'], sec4)
            store.step(self.dir, 'bg', k['bg'], [c + '.bg.DAT'], bg)
            store.step(self.dir, 'tile', k['tile'], [c + '.DAT'], finished)
            store.write(self.path('cell.json'), json.dumps(dict(
                cell=c, key=self.key(), countries={q.name: q.key() for q in self.countries}, steps=k),
                indent=1).encode())
            shutil.rmtree(work, ignore_errors=True)
        return all_steps


def union_wkb(paths, dest):
    """The union of WKB outlines, written to dest."""
    from shapely import wkb
    from shapely.ops import unary_union
    shapes = []
    for p in paths:
        with open(p, 'rb') as f:
            shapes.append(wkb.loads(f.read()))
    store.write(dest, unary_union(shapes).wkb)


def load_recipe(path, load_profile, with_cells, load_local, only=None):
    """The recipe TOML: [[country]] tables, each with profile, osm and optionally addresses, local and
    area; base and store at the top. Returns (top table, [(profile, its path, osm, addresses, local, area)]),
    of the country named `only` alone when given."""
    import tomllib
    with open(path, 'rb') as f:
        R = tomllib.load(f)
    here = os.path.dirname(os.path.abspath(path))
    def at(p):
        return p and os.path.join(here, os.path.expanduser(p))
    out = []
    for c in R.get('country', []):
        Q = load_profile(c['profile'])
        if only and Q.name != only:
            continue
        Q, qprof = with_cells(Q, Q.path)
        local = load_local(Q, at(c['local']) if c.get('local') else None)
        out.append((Q, qprof, at(c.get('osm')) or Q.osm, at(c.get('addresses')), local, c.get('area')))
    if not out:
        raise SystemExit('recipe %s lists no [[country]]%s' % (path, ' named ' + only if only else ''))
    names = [o[0].country for o in out]
    if len(set(names)) != len(names):
        raise SystemExit('recipe %s lists a country twice' % path)
    return R, out
