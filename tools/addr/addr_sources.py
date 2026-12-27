# SPDX-License-Identifier: GPL-3.0-or-later
"""Address readers for the formats other than Staðfangaskrá, as the dicts addr_csv yields,
and the profile setting that picks one.

osm: addr:street and addr:housenumber (addr:postcode, addr:city where present) on nodes,
closed building ways and multipolygon relations of a pbf. A building's point is the mean of
its first outer ring. The containing administrative boundary supplies svf.

ryhti: a CSV pulled from the Ryhti open_address service (columns in docs/ADDRESS-IMPORT.md).
Address data: Syke, Ryhti, CC BY 4.0, https://www.syke.fi/fi/ymparistotieto/kayttolupa-ja-vastuut
kartverket, dar: Norway's and Denmark's registers in the same CSV, made by register_csv.py.
"""
import csv
import re
import sys
from collections.abc import Iterable, Iterator
from itertools import islice
from pathlib import Path
from typing import NotRequired, TypedDict, cast

import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

_NUM = re.compile(r'^\s*(\d+)\s*([^\W\d_])?\s*(?:[-–/].*)?$')

REGISTERS = ('stadfangaskra', 'ryhti', 'kartverket', 'dar')     # the CSV layouts a register file can have
COMMON = ('ryhti', 'kartverket', 'dar')     # the ones in pull_ryhti's columns, read by ryhti_addresses


def source(cfg, default=None):
    """('osm', None) or ('register', layout) from an [addr] table.

    `source = "register"` takes `register = LAYOUT`, the file being [data] addresses;
    `source = "osm"` reads the pbf. The older `format = "osm" | LAYOUT` still reads.
    `default` is the old-style format to assume when the table sets neither."""
    if 'source' in cfg and 'format' in cfg:
        raise SystemExit('[addr] sets both source and format; keep source (and register), drop format')
    if 'source' not in cfg:
        fmt = cfg.get('format', default)
        if fmt is None:
            raise SystemExit('[addr] sets no source ("register" or "osm")')
        cfg = dict(source='osm') if fmt == 'osm' else dict(source='register', register=fmt)
    if cfg['source'] == 'osm':
        return 'osm', None
    if cfg['source'] != 'register':
        raise SystemExit('[addr] source %r: use "register" or "osm"' % cfg['source'])
    if cfg.get('register') not in REGISTERS:
        raise SystemExit('[addr] register %r: one of %s' % (cfg.get('register'), ', '.join(REGISTERS)))
    return 'register', cfg['register']


def layout(cfg, default=None):
    """'osm' or the register's CSV layout: the one name a reader switches on."""
    kind, reg = source(cfg, default)
    return reg or kind


def split_housenumber(text):
    """'12a', '12 A' -> ('12', 'A'); '12-14' -> ('12', ''); None for a value with no leading number."""
    m = _NUM.match(text or '')
    if not m:
        return None
    return m.group(1), (m.group(2) or '').upper()


class AddrRow(TypedDict):
    street: str
    dative: str
    svf: str
    num: str
    letter: str
    post: int
    lat: float
    lon: float
    town: NotRequired[str]
    street_swe: NotRequired[str]


def _row(street, num, letter, post, lat, lon, svf='', town='', street_swe=None) -> AddrRow:
    row = AddrRow(street=street, dative='', svf=svf, num=num, letter=letter,
                  post=int(post) if str(post or '').strip().isdigit() else 0,
                  lat=lat, lon=lon, town=town)
    if street_swe is not None:
        row['street_swe'] = street_swe
    return row


def _inside(lat, lon, box):
    lo_lat, hi_lat, lo_lon, hi_lon = box
    return lo_lat <= lat <= hi_lat and lo_lon <= lon <= hi_lon


def ryhti_addresses(path, box=None, municipalities=None) -> Iterator[AddrRow]:
    with open(path, encoding='utf-8', newline='') as f:
        for r in csv.DictReader(f):
            street = (r['street'] or '').strip()
            num = (r['number'] or '').strip()
            if not street or not num.isdigit():
                continue
            if municipalities is not None:
                if r['municipality'] not in municipalities:
                    continue
            elif box is not None and not _inside(float(r['lat']), float(r['lon']), box):
                continue
            # interned: the whole country is 3.9 million rows sharing a few hundred thousand names
            yield _row(sys.intern(street), num, (r['letter'] or '').strip().upper(), r['postcode'],
                       float(r['lat']), float(r['lon']), sys.intern(r['municipality']),
                       sys.intern((r['town'] or '').strip()), street_swe=sys.intern((r['street_swe'] or '').strip()))


class Row:
    """An address row that reads like the dict _row makes, in a quarter of the memory:
    a country's OSM addresses run to ten million rows."""
    __slots__ = ('street', 'dative', 'svf', 'num', 'letter', 'post', 'lat', 'lon', 'town')

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)

    def __getitem__(self, k):
        try:
            return getattr(self, k)
        except AttributeError:
            raise KeyError(k) from None

    def __setitem__(self, k, v):
        setattr(self, k, v)

    def get(self, k, default=None):
        return getattr(self, k, default)

    def __contains__(self, k):
        return k in self.__slots__

    def asdict(self):
        return {k: getattr(self, k) for k in self.__slots__}

    def __eq__(self, other):
        return self is other or (isinstance(other, dict) and self.asdict() == other)

    __hash__ = object.__hash__


def _osm_row(tags, lat, lon, box, places=False) -> AddrRow | None:
    """`places` takes addr:place for the street of an address that has none: a village with no
    street names, where the house numbers run through the whole place."""
    street = (tags.get('addr:street') or '').strip()
    city = (tags.get('addr:city') or '').strip()
    if not street and places:
        street = (tags.get('addr:place') or '').strip()
        city = city or street
    hn = split_housenumber(tags.get('addr:housenumber'))
    if not street or hn is None or not _inside(lat, lon, box):
        return None
    # a Row reads and writes like the AddrRow it is made of
    return cast(AddrRow, Row(**_row(sys.intern(street), sys.intern(hn[0]), sys.intern(hn[1]),
                                    (tags.get('addr:postcode') or '').strip(), lat, lon, '', sys.intern(city))))


PLACE_CELL = 0.005      # degrees: the grid osm_place_cells answers in, about 350 by 550 m


def osm_place_cells(pbf, box):
    """{(lon cell, lat cell): {addr:place}} of the numbered addresses with no addr:street: which
    place names have a house in each PLACE_CELL cell. Nodes and ways only, a way at its first
    node: near enough to say which roads run through the place."""
    import osmium
    import osmium.filter
    import osmium.osm
    from typing import Any
    out = {}
    fp = (osmium.FileProcessor(pbf, osmium.osm.NODE | osmium.osm.WAY).with_locations()
          .with_filter(osmium.filter.KeyFilter('addr:place')))
    o: Any          # a node or a way, as the entity mask above asks for
    for o in fp:
        t = o.tags
        name = (t.get('addr:place') or '').strip()
        if not name or t.get('addr:street') or not t.get('addr:housenumber'):
            continue
        if o.is_node():
            loc = o.location
        else:
            loc = next((n.location for n in o.nodes if n.location.valid()), None)
        if loc is None or not loc.valid() or not _inside(loc.lat, loc.lon, box):
            continue
        out.setdefault((int(loc.lon / PLACE_CELL), int(loc.lat / PLACE_CELL)), set()).add(sys.intern(name))
    return out


class MunicipalityLookup:
    def __init__(self, boundaries: Iterable[tuple[str, BaseGeometry]], names: dict[str, list[str]] | None = None):
        self.names = names if names is not None else {}
        # Prefer the smaller boundary where two relations cover the same point.
        ordered = sorted(boundaries, key=lambda b: (b[1].area, b[0]))
        self.keys = [key for key, _ in ordered]
        self.tree = shapely.STRtree([geom for _, geom in ordered])
        shapely.prepare(self.tree.geometries)

    def at_home(self, outline: BaseGeometry, used: Iterable[str]) -> None:
        """Forget the names of the neighbours' municipalities.

        A country's extract holds the relations along its border too, and one named like a row
        of the card would take that row. A boundary belongs here when a point of it lies in the
        outline; a relation with no boundary when an address names its key."""
        used = set(used)
        inside: dict[str, bool] = {}
        for key, geom in zip(self.keys, self.tree.geometries):
            inside[key] = inside.get(key, False) or bool(outline.covers(geom.representative_point()))
        self.names = {k: v for k, v in self.names.items() if inside.get(k, k in used)}

    def lookup(self, lats: Iterable[float], lons: Iterable[float]) -> list[str]:
        points = shapely.points(list(lons), list(lats))
        point_ids, area_ids = self.tree.query(points)
        inside = shapely.covers(self.tree.geometries[area_ids], points[point_ids])
        chosen = np.full(len(points), len(self.keys), dtype=int)
        np.minimum.at(chosen, point_ids[inside], area_ids[inside])
        keys = self.keys + ['']
        return [keys[i] for i in chosen]


def osm_addresses(pbf, box, municipalities: MunicipalityLookup | None = None, places=False) -> Iterator[AddrRow]:
    if municipalities is None:
        municipalities = osm_municipalities(pbf)
    rows = _osm_points(pbf, box, places)
    while batch := list(islice(rows, 4096)):
        keys = municipalities.lookup((r['lat'] for r in batch), (r['lon'] for r in batch))
        for row, key in zip(batch, keys):
            row['svf'] = key
            yield row


def _osm_points(pbf, box, places=False) -> Iterator[AddrRow]:
    import osmium
    import osmium.filter
    import osmium.osm

    key = osmium.filter.KeyFilter('addr:housenumber')
    fp = osmium.FileProcessor(pbf).with_areas(key).with_filter(key)
    for o in fp:
        if isinstance(o, osmium.osm.Node):
            if not o.location.valid():
                continue
            lat, lon = o.location.lat, o.location.lon
        elif isinstance(o, osmium.osm.Area):
            ring = next(iter(o.outer_rings()), None)
            pts = [(n.lat, n.lon) for n in ring] if ring is not None else []
            if not pts:
                continue
            lat = sum(p[0] for p in pts) / len(pts)
            lon = sum(p[1] for p in pts) / len(pts)
        else:
            if isinstance(o, osmium.osm.Changeset):
                # Keep the original AttributeError for changeset input.
                getattr(o, 'is_node')()
            continue
        row = _osm_row(o.tags, lat, lon, box, places)
        if row:
            yield row


# short_name is Falun for Falu kommun; the 2014 card has Gothenburg in English
MUNICIPALITY_NAMES = ('name', 'name:fi', 'name:sv', 'short_name', 'name:en')


def osm_municipalities(pbf: str | Path, admin_level='8') -> MunicipalityLookup:
    """Index relation geometry and retain all names used to match the card's area tree."""
    import osmium
    import osmium.filter
    import osmium.geom
    import osmium.osm

    key_filter = osmium.filter.KeyFilter('admin_level')
    fp = osmium.FileProcessor(pbf).with_areas(key_filter).with_filter(key_filter)
    names: dict[str, list[str]] = {}
    boundaries: list[tuple[str, BaseGeometry]] = []
    factory = osmium.geom.WKBFactory()
    for o in fp:
        if not isinstance(o, (osmium.osm.Relation, osmium.osm.Area)):
            continue
        if o.tags.get('boundary') != 'administrative' or o.tags.get('admin_level') != admin_level:
            continue
        aliases = [v for k in MUNICIPALITY_NAMES if (v := (o.tags.get(k) or '').strip())]
        key = (o.tags.get('ref') or '').strip() or next(iter(aliases), '')
        if not key:
            continue
        if isinstance(o, osmium.osm.Relation):
            names.setdefault(key, []).extend(aliases)
        elif not o.from_way():
            geom = shapely.from_wkb(factory.create_multipolygon(o))
            if not geom.is_valid:
                geom = shapely.make_valid(geom)
            polygons = (geom,) if isinstance(geom, (Polygon, MultiPolygon)) else shapely.get_parts(geom)
            boundaries.extend((key, g) for g in polygons if isinstance(g, (Polygon, MultiPolygon)) and not g.is_empty)
    return MunicipalityLookup(boundaries, names)
