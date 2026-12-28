#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read a build profile.

Everything specific to a region lives in a TOML profile, so the tools stay general:
the grid cells, the database box, the west shift a region outside the shipped box
needs, the sea label and the road settings. See profiles/iceland.toml.

    import clarion_profile
    P = clarion_profile.load('iceland')      # a name, or a path to a .toml

Every tool takes --profile and falls back to its own defaults without one, so a single
step can still be run by hand.

`format = "x08-02"` at the top level builds for a QY7 unit; it defaults to "x08-03", the QY8
format. clarion_format holds what differs.
"""
import os, sys, tomllib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The box the European cards ship with: lat 21.33..80, lon -20..68, in arc-minutes.
EUROPE_BOUNDS = (4800, 1280, -1200, 4080)

L2CLASSES_NARROW = {'motorway', 'trunk', 'primary', 'motorway_link', 'trunk_link', 'primary_link'}
# Shipped level 2 also carries secondary and tertiary as class 7, and that is what fills the
# 500 m to 2 km view in a town: 7,541 of the 18,632 level-2 shapes in the 2014 card's
# south-west Norway tile are class 7.
L2CLASSES_WIDE = L2CLASSES_NARROW | {'secondary', 'secondary_link', 'tertiary', 'tertiary_link'}

COARSE_CLASSES = {'motorway', 'trunk', 'primary', 'motorway_link', 'trunk_link', 'primary_link'}

# Smallest island kept and simplify tolerance per level, in square degrees and degrees.
# The shipped map shows skerries only close in, so the coarse levels drop them.
LAND = {6: (0.001, 0.02), 5: (0.001, 0.01), 4: (0.0002, 0.003), 3: (0.00003, 0.001)}


def mesh_origin(bounds):
    """South-west mesh (y, x) of a database box. A mesh is 1 deg of longitude by 40'."""
    return round(bounds[1] / 40), 924 + round(bounds[2] / 60)


def coarse_meshes(bounds):
    """(rows, columns) of meshes a database box spans. The one directory of levels 4 and 5 covers
    them all, in parcels of 2 and 8 meshes: 44 and 11 a side in Europe, 60 and 15 in North America."""
    return round((bounds[0] - bounds[1]) / 40), round((bounds[3] - bounds[2]) / 60)


class Profile:
    """A region's settings, with the general defaults filled in."""

    def __init__(self, data, path=None):
        self.path = path
        # where relative paths are read from; build.py names it in the copy it hands the tools
        self.root = data.get('root') or (os.path.join(os.path.dirname(path), '..') if path else None)
        self.name = data.get('name') or os.path.basename(path or '').removesuffix('.toml')
        self.description = data.get('description', '')
        # ISO 3166 numeric, written into every section-2 record; None makes rd_build refuse
        self.country = data.get('country')
        # the map format the unit reads: "x08-03" (QY8, the default) or "x08-02" (QY7)
        self.format = data.get('format', clarion_format.DEFAULT.name)
        self.fmt = clarion_format.get(self.format)
        # "" for Europe, "usa" for North America; a profile without one keeps its parent build's
        self.market = data.get('market', clarion_format.ENV_MARKET)
        try:
            clarion_format.market(self.market)
        except ValueError as e:
            raise SystemExit(str(e))
        import fa_encode, shape_index
        fa_encode.use_market(self.market)
        shape_index.use_market(self.market)

        src = data.get('source', {})
        self.osm = self.resolve(src.get('osm'))
        self.roads = self.resolve(src.get('roads'))
        self.coastline = self.resolve(src.get('coastline'))

        grid = data.get('grid', {})
        self.cells = list(grid.get('cells', []))
        self.bounds = tuple(grid['bounds']) if 'bounds' in grid else EUROPE_BOUNDS
        self.bbox = grid.get('bbox')
        # boxes narrower than one bbox, for a region whose outline a rectangle over-covers
        self.boxes = list(grid.get('boxes', [])) or ([self.bbox] if self.bbox else [])

        shift = data.get('shift', {})
        self.shift = bool(shift.get('enabled', False))
        self.west_meshes = int(shift.get('west_meshes', 0)) if self.shift else 0

        rd = data.get('roads', {})
        self.simplify_metres = float(rd.get('simplify_metres', 0))
        l2s = rd.get('l2_simplify_metres')        # level-2 drawn shapes; level 1's when unset
        self.l2_simplify_metres = float(l2s) if l2s is not None else None
        self.skip = set(rd.get('skip', []))
        self.l2_graph = bool(rd.get('l2_graph', True))
        self.l2_classes = l2_classes(rd.get('l2_classes', 'wide'))
        self.coarse_classes = set(rd.get('coarse_classes', COARSE_CLASSES))
        self.coarse_simplify_metres = float(rd.get('coarse_simplify_metres', 20))
        # [build] plain_letters: letters with no factory spelling (Ħ, Ŧ, Ŋ) as H, T, N on a Latin-1 card, not ?
        clarion_format.plain_letters(data.get('build', {}).get('plain_letters', False))
        # [build] map_letters = "pl": a language's own letters on map labels, through the bytes of
        # Latin-1 symbols (clarion_format.MAP_SLOTS); the build's font step puts the glyphs there
        letters = data.get('build', {}).get('map_letters', '')
        if letters and self.fmt.codec != 'latin-1':
            raise SystemExit('[build] map_letters is for a Latin-1 card (format x08-02); %s spells names in %s' % (self.format, self.fmt.codec))
        if letters and not data.get('build', {}).get('upper_names'):
            # a slot holds the capital only and unslot gives the capital back: mixed-case labels
            # would draw ŚlĄska on the map and put SlAska into the intersection names
            raise SystemExit('[build] map_letters needs [build] upper_names = true: a font slot holds a capital letter only')
        try:
            clarion_format.map_letters(letters)
            # [build] list_letters = true: the same slots in the address, crossing and POI list
            # names (their search keys stay ASCII)
            clarion_format.list_letters(data.get('build', {}).get('list_letters', False))
        except ValueError as e:
            raise SystemExit('[build] %s' % e)
        l5 = rd.get('level5_share')               # level-5 km as a share of level-4 km; fa_encode's when unset
        self.level5_share = float(l5) if l5 is not None else None
        self.coarse_straight_lines = bool(rd.get('coarse_straight_lines', False))    # too many roads for a record: straight lines, not a stop
        self.lift_secondary = bool(rd.get('lift_secondary', False))    # numbered secondary roads on level 4
        self.lift_routes = {str(r) for r in rd.get('lift_routes', [])}  # route numbers on level 4 whatever their class
        self.level5_routes = {str(r) for r in rd.get('level5_routes', [])}  # route numbers on level 5 before any other
        # km of road a level may have outside its largest connected part, {level: km}; None holds the card to the stock share
        cut = rd.get('cut_off_km')
        self.cut_off_km = {int(k.removeprefix('level_')): float(v) for k, v in cut.items()} if cut else None
        # {way id: reason} for the parts over 5 km that OSM gives no way in to: drive_check leaves their ends to the parts rule
        self.cut_off_named = {int(k): str(v) for k, v in rd.get('cut_off_named', {}).items()}
        # hours from UTC for every road of the build; unset gives each road its country's (clarion_format.ZONES)
        self.utc_offset = rd.get('utc_offset')
        self.daylight_saving = bool(rd.get('daylight_saving', True))
        if self.utc_offset is not None and self.fmt is not clarion_format.X08_03:
            raise SystemExit('[roads] utc_offset is measured on X08-03 cards only')
        try:
            if self.utc_offset is not None:
                clarion_format.zone(self.utc_offset, self.daylight_saving)
            else:
                clarion_format.inherited_zone()
        except ValueError as e:
            raise SystemExit('[roads] %s' % e)
        if (self.fmt is clarion_format.X08_03 and self.utc_offset is None and not clarion_format.ENV_ZONE
                and self.country and self.country not in clarion_format.ZONES):
            raise SystemExit('no time zone is known for country %s: set utc_offset (hours from UTC) and '
                             'daylight_saving under [roads] in the profile' % self.country)
        self.speed_unit = rd.get('speed_unit', 'km/h')      # what the posted-limit signs read in
        if self.speed_unit not in ('km/h', 'mph'):
            raise SystemExit('speed_unit must be km/h or mph, not %r' % self.speed_unit)

        import assumed_speeds    # here: it needs fa_encode, which needs this module's imports first
        self.assumed_speeds = assumed_speeds.check(rd.get('assumed_speeds'))
        self.avoid_4wd_roads = rd.get('avoid_4wd_roads', False)     # timed slow, whatever is posted
        if type(self.avoid_4wd_roads) is not bool:
            raise SystemExit('[roads] avoid_4wd_roads must be true or false, not %r' % (self.avoid_4wd_roads,))

        land = data.get('land', {})
        self.land = {}
        for level in (6, 5, 4, 3):
            e = land.get('level_%d' % level)
            self.land[level] = (e['min_area'], e['simplify']) if e else LAND[level]

        lab = data.get('labels', {})
        self.sea = lab.get('sea', '')
        self.coarse_labels = lab.get('coarse', '')

        self.targets = data.get('targets', {})
        self.raw = data
        self.build = data.get('build', {})
        self.areas = data.get('areas', {})

    @property
    def mesh_origin(self):
        return mesh_origin(self.bounds)

    @property
    def coarse_meshes(self):
        """(rows, columns) of the database box in meshes: 88 by 88 in Europe, 120 by 120 in North America."""
        return coarse_meshes(self.bounds)

    def target(self, name):
        if name not in self.targets:
            raise SystemExit('profile %s has no target %r (it has: %s)'
                             % (self.name, name, ', '.join(self.targets) or 'none'))
        return self.targets[name]

    def resolve(self, value):
        """A path from the profile, read relative to the repository root."""
        if value is None or self.root is None or os.path.isabs(value):
            return value
        return os.path.normpath(os.path.join(self.root, value))

    def __repr__(self):
        return '<Profile %s cells=%d bounds=%s west=%s>' % (
            self.name, len(self.cells), self.bounds, self.west_meshes or 'none')


def l2_classes(spec):
    """A set of OSM highway values from "wide", "narrow", a list or a comma string. A ferry
    always reaches level 2, whatever a profile's road-width policy says; it isn't a road class."""
    if isinstance(spec, list):
        base = set(spec)
    elif spec == 'narrow':
        base = set(L2CLASSES_NARROW)
    elif spec == 'wide':
        base = set(L2CLASSES_WIDE)
    else:
        base = set(spec.split(','))
    return base | {'ferry'}


def cell_box(name):
    """(lon_min, lat_min, lon_max, lat_max) in degrees of a cell named B<hex>R<hex>R."""
    lat = int(name[1:3], 16) * 2 / 3
    lon = 100 - int(name[4:7], 16)
    return lon, lat, lon + 8, lat + 16 / 3


def cells_for(boxes, available):
    """The cells among `available` (tile names) that a box touches, one arc-minute of overlap
    allowed, since neighbouring cells overlap by that much on some cards. Each box is a table
    with lon_min, lon_max, lat_min and lat_max."""
    m = 1 / 60
    out = []
    for n in sorted(available):
        x0, y0, x1, y1 = cell_box(n)
        if any(b['lon_min'] < x1 + m and b['lon_max'] > x0 - m and b['lat_min'] < y1 + m and b['lat_max'] > y0 - m
               for b in boxes):
            out.append(n)
    return out


def default():
    """No region: the shipped European box, no cells, no shift."""
    return Profile({})


def load(name):
    """profiles/<name>.toml, or the file at the given path."""
    path = name if os.path.exists(name) else os.path.join(ROOT, 'profiles', name + '.toml')
    if not os.path.exists(path):
        raise SystemExit('no such profile: %s' % name)
    with open(path, 'rb') as f:
        return Profile(tomllib.load(f), os.path.abspath(path))


def take_arg(argv, flag='--profile'):
    """Pull --profile NAME out of argv in place; the default profile without one."""
    if flag in argv:
        i = argv.index(flag)
        name = argv[i + 1]
        del argv[i:i + 2]
        return load(name)
    return default()


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    P = load(sys.argv[1] if len(sys.argv) > 1 else 'iceland')
    print(P)
    for k in ('description', 'country', 'format', 'coastline', 'roads', 'cells', 'bounds', 'mesh_origin',
              'west_meshes', 'sea', 'simplify_metres', 'l2_simplify_metres', 'skip', 'l2_classes', 'l2_graph',
              'coarse_classes', 'lift_secondary', 'lift_routes', 'level5_routes', 'speed_unit', 'land', 'targets', 'build', 'areas'):
        print('%-22s %s' % (k, getattr(P, k)))
