#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Land-use and water polygons of an OSM extract as GeoJSON, for bg_tiles.py --landuse.

Tag rules follow Geofabrik's Shortbread schema (land and water_polygons layers), cut down to
the kinds clarion_bg.AREA_CLASSES can draw. Holes are kept in the GeoJSON, though the
encoder draws outer rings only. Needs osmium and shapely.

    extract_landuse.py PBF OUT.geojson [--bbox lon0,lat0,lon1,lat1] [--kinds KIND,KIND]
                       [--buildings] [--populated]

--buildings adds building footprints; --populated adds residential, commercial, industrial
and retail landuse and place nodes, for the populated-area test of the building-scale map.
"""
import json
import sys

# (key, values, kind), first match wins, as in Shortbread's land layer
RULES = [
    ('natural', {'water'}, 'water'),
    ('landuse', {'reservoir', 'basin'}, 'water'),
    ('waterway', {'riverbank', 'dock', 'canal'}, 'river'),
    ('natural', {'bay', 'strait'}, 'bay'),
    ('landuse', {'forest'}, 'forest'),
    ('natural', {'wood'}, 'forest'),
    ('natural', {'heath', 'scrub'}, 'heath'),
    ('leisure', {'park', 'garden', 'golf_course'}, 'park'),
    ('landuse', {'grass', 'meadow', 'village_green', 'recreation_ground', 'cemetery'}, 'park'),
]

# Only classified with --populated, so a caller that never asks for it sees no new kinds.
POPULATED_RULES = [
    ('landuse', {'residential', 'commercial', 'industrial', 'retail'}, 'populated_landuse'),
]
PLACE_KINDS = {'city', 'town', 'village', 'hamlet'}


BUILDING_HEIGHT_TAGS = ('building:levels', 'levels', 'height')


def building_props(tags):
    """Subset of OSM tags kept on building features for HOUSE001 floor extraction."""
    return {k: tags[k] for k in BUILDING_HEIGHT_TAGS if tags.get(k)}


def classify(tags, buildings=False, populated=False):
    """water=river|canal makes a river rather than water."""
    if buildings and tags.get('building', 'no') != 'no':
        return 'building'
    for key, values, kind in RULES:
        if tags.get(key) in values:
            if kind == 'water' and tags.get('water') in ('river', 'canal', 'stream'):
                return 'river'
            return kind
    if populated:
        for key, values, kind in POPULATED_RULES:
            if tags.get(key) in values:
                return kind
    return None


def main(argv):
    import osmium
    import osmium.geom
    from shapely import wkb
    from shapely.geometry import box, mapping, Point
    clip = None
    clip_bounds = None
    if '--bbox' in argv:
        i = argv.index('--bbox')
        coords = [float(v) for v in argv[i + 1].split(',')]
        if len(coords) != 4:
            sys.exit('--bbox wants four numbers: west,south,east,north')
        clip = box(coords[0], coords[1], coords[2], coords[3])
        clip_bounds = (coords[0], coords[1], coords[2], coords[3])
        del argv[i:i + 2]
    kinds = None
    if '--kinds' in argv:
        i = argv.index('--kinds')
        kinds = set(argv[i + 1].split(','))
        del argv[i:i + 2]
    buildings = '--buildings' in argv
    if buildings:
        argv.remove('--buildings')
    populated = '--populated' in argv
    if populated:
        argv.remove('--populated')
    src, dest = argv
    fab = osmium.geom.WKBFactory()
    feats = []

    class H(osmium.SimpleHandler):
        def node(self, n):
            if not populated or n.tags.get('place') not in PLACE_KINDS or (kinds and 'place' not in kinds):
                return
            lon, lat = n.location.lon, n.location.lat
            if clip is not None and not clip.contains(Point(lon, lat)):
                return
            feats.append({'type': 'Feature', 'properties': {'kind': 'place', 'osm': 'node/%d' % n.id,
                                                              'name': n.tags.get('name')},
                          'geometry': mapping(Point(lon, lat))})

        def area(self, a):
            tags = {t.k: t.v for t in a.tags}
            kind = classify(tags, buildings, populated)
            if kind is None or (kinds and kind not in kinds):
                return
            if clip_bounds is not None:
                west, south, east, north = clip_bounds
                min_lon = min_lat = float('inf')
                max_lon = max_lat = float('-inf')
                try:
                    for ring in a.outer_rings():
                        for n in ring:
                            lon, lat = n.lon, n.lat
                            if lon < min_lon:
                                min_lon = lon
                            if lon > max_lon:
                                max_lon = lon
                            if lat < min_lat:
                                min_lat = lat
                            if lat > max_lat:
                                max_lat = lat
                except (RuntimeError, osmium.InvalidLocationError):
                    return
                if min_lon > max_lon or max_lon < west or min_lon > east or max_lat < south or min_lat > north:
                    return
            try:
                g = wkb.loads(fab.create_multipolygon(a), hex=True)
            except (RuntimeError, osmium.InvalidLocationError):
                return
            if clip is not None:
                if not g.intersects(clip):
                    return
                g = g.intersection(clip)
            if g.is_empty or g.area <= 0:
                return
            osm = ('way/%d' if a.from_way() else 'relation/%d') % a.orig_id()
            props = {'kind': kind, 'osm': osm, 'name': a.tags.get('name')}
            if kind == 'building':
                props.update(building_props(tags))
            feats.append({'type': 'Feature', 'properties': props,
                          'geometry': mapping(g)})

    H().apply_file(src, locations=True)
    with open(dest, 'w') as f:
        json.dump({'type': 'FeatureCollection', 'features': feats}, f, ensure_ascii=False)
    count = {}
    for ft in feats:
        count[ft['properties']['kind']] = count.get(ft['properties']['kind'], 0) + 1
    print('land-use polygons', len(feats), dict(sorted(count.items())))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
