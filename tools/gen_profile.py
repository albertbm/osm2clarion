#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write a profile and a local file for updating one country on a card.

    gen_profile.py CARD --country NAME --iso NUMERIC --relation ID --osm PBF --tiles TILES.txt [--out DIR]

The profile goes to DIR/NAME.profile.toml (default local/), the per-machine file to
DIR/NAME.toml. Nothing under profiles/ is written. The settings are the ones Finland on a QY7
was built with; a QY8 profile carries `untested = true` and the build says so.
"""
import os
import re
import shlex
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cardinfo
import cells as cellmod
import clarion_profile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORMATS = {'QY7': 'x08-02', 'QY8': 'x08-03'}
# Area mode flags, as profiles/finland.toml sets them. Per series so a later difference has a place.
BUILD = {
    'QY7': {'mode': 'area', 'keep_names': True, 'upper_names': True, 'plain_letters': True, 'turn_restrictions': True,
            'coarse_graph': True, 'sec4': True, 'signposts': True, 'inter': True, 'point': True},
}
# QY8 rebuilds its own POINT file via poi_point.py; keep untested=True until verified on hardware
BUILD['QY8'] = dict(BUILD['QY7'], untested=True, point=True, poi_genres='eu2011')
BUILD['QY7']['poi_genres'] = 'eu2011'     # petrol stations, shops and banks beside the four base genres
ROADS = {'simplify_metres': 2, 'skip': [], 'l2_classes': 'wide', 'l2_simplify_metres': 5, 'l2_graph': True,
         'lift_secondary': False, 'lift_routes': [], 'speed_unit': 'km/h'}
MPH = {826, 840}       # ISO numeric: United Kingdom, United States
NOTES = {
    ('build', 'mode'): 'the card keeps its map; roads in the cells are rebuilt from OSM',
    ('build', 'untested'): 'no country update has been driven on this series; the build says so',
    ('build', 'local'): 'per-machine paths',
    ('grid', 'cells'): 'the strip step takes these, not the box',
    ('grid', 'boxes'): 'cells outside these boxes are left out',
}


class ProfileError(Exception):
    """The inputs cannot make a profile this tool is willing to write."""


def slug(name):
    """A file and profile name from a country name: ascii, lower case, dashes."""
    s = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')


def unit_for(info):
    """The unit a QY8 card belongs to, from its generation and database year."""
    if info.generation == 218:
        return 'ZE1'
    if info.generation == 214:
        return 'ZE0' if info.db_year == 2014 else 'ME0'
    raise ProfileError('cannot tell which unit a generation %s card is for' % info.generation)


def box_list(b):
    return [b[0], b[1], b[2], b[3]]


def table(b):
    return cellmod.as_box(b)


def check_box(name, bbox):
    """ProfileError when the bbox leaves the database's longitude range, which needs a shift."""
    lo, hi = clarion_profile.EUROPE_BOUNDS[2] / 60, clarion_profile.EUROPE_BOUNDS[3] / 60
    if bbox[0] < lo or bbox[2] > hi:
        raise ProfileError('%s reaches past the database box (%g to %g E); a shift is not generated'
                           % (name, lo, hi))


def profile_data(info, name, iso, relation, cells, bbox, osm, boxes=None, local=None):
    """The profile as nested dicts. `bbox` is (lon_min, lat_min, lon_max, lat_max) from the extract;
    `boxes` are profile-style tables that trim it. Refuses what a country update cannot do yet."""
    series = info.series
    if series not in FORMATS:
        raise ProfileError('card series %r is not QY7 or QY8' % series)
    if info.japanese:
        raise ProfileError('Japanese cards are not supported')
    check_box(name, bbox)
    if not cells:
        raise ProfileError('no cells: the card has no tile in %s' % name)
    key = slug(name)
    year = info.db_year or 'card'
    market = 'European ' if info.market == 'Europe' else ''
    build = dict(BUILD[series])
    if local:
        build['local'] = local
    d = {
        'name': key,
        'description': '%s on the %s %s %sdatabase' % (name, year, series, market),
        'country': int(iso),
        'format': FORMATS[series],
        'build': build,
        'source': {'osm': osm},
        'areas': {key: {'relations': list(relation), 'cells': list(cells), 'bbox': box_list(bbox)}},
        'grid': {'bbox': table(bbox), 'cells': list(cells)},
        'roads': dict(ROADS, speed_unit='mph' if int(iso) in MPH else 'km/h'),
        'addr': {'source': 'osm', 'box': [bbox[1], bbox[3], bbox[0], bbox[2]]},
    }
    if boxes:
        d['grid']['boxes'] = [dict(b) for b in boxes]
    if series == 'QY8':
        unit = unit_for(info)
        d['units'] = {unit: {'version': info.data_version}}
        if unit == 'ME0':
            d['units'][unit]['consent'] = 'required'
    if info.db_code:
        tag = 'v%s' % year
        d['targets'] = {'default': tag, tag: {'label': '%s %s %sdatabase' % (year, series, market),
                                              'volume': info.db_code}}
    return d


def consent_cmd(tool):
    """The command a unit's local file holds for the consent tool at `tool`."""
    return '%s consent -in {img} -in-place' % shlex.quote(tool)


def local_data(info, base, consent_tool=None):
    """The per-machine file: where this card image is. A QY7 build takes it with --base.
    consent_cmd is written only for an ME0 and only when a tool is named; no empty key."""
    d = {}
    if info.series == 'QY8':
        unit = unit_for(info)
        d['units'] = {unit: {'base': base}}
        if unit == 'ME0' and consent_tool:
            d['units'][unit]['consent_cmd'] = consent_cmd(consent_tool)
    return d


def _val(v):
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return '"%s"' % v.replace('\\', '\\\\').replace('"', '\\"')
    if isinstance(v, list):
        return '[%s]' % ', '.join(_val(x) for x in v)
    if isinstance(v, dict):
        return '{ %s }' % ', '.join('%s = %s' % (k, _val(x)) for k, x in v.items())
    raise TypeError(v)


def render(data, header=''):
    """TOML text. Scalars first, then each table; tables nested two deep print as [a.b]."""
    out = [header.rstrip() + '\n'] if header else []

    def emit(path, t):
        scalars = {k: v for k, v in t.items() if not _is_table(v)}
        subs = {k: v for k, v in t.items() if _is_table(v)}
        if path and scalars:
            out.append('\n[%s]' % '.'.join(path))
        for k, v in scalars.items():
            note = NOTES.get((path[-1] if path else '', k))
            out.append('%s = %s%s' % (k, _val(v), '   # ' + note if note else ''))
        for k, v in subs.items():
            emit(path + [k], v)

    emit([], data)
    return '\n'.join(out) + '\n'


def _is_table(v):
    return isinstance(v, dict)


def write(prof, local, out_dir=None, name=None):
    """Write both files; returns their paths. Never touches profiles/."""
    out_dir = out_dir or os.path.join(ROOT, 'local')
    os.makedirs(out_dir, exist_ok=True)
    key = name or prof['name']
    paths = (os.path.join(out_dir, key + '.profile.toml'), os.path.join(out_dir, key + '.toml'))
    head = '# Made by gen_profile.py. Edit freely; running it again overwrites this file.'
    with open(paths[0], 'w', encoding='utf-8') as f:
        f.write(render(prof, head))
    with open(paths[1], 'w', encoding='utf-8') as f:
        f.write(render(local, '# Paths and values for this machine.'))
    return paths


def main(argv):
    import argparse
    import cli_help
    cli_help.help_exit(__doc__)
    ap = argparse.ArgumentParser(usage='gen_profile.py CARD --country NAME --iso NUMERIC --relation ID '
                                 '--osm PBF --tiles TILES.txt [--out DIR]')
    ap.add_argument('card')
    ap.add_argument('--country', required=True)
    ap.add_argument('--iso', required=True, type=int, help='ISO 3166 numeric')
    ap.add_argument('--relation', required=True, help='admin_level 2 relation id(s), comma separated')
    ap.add_argument('--osm', required=True)
    ap.add_argument('--tiles', required=True, help='the card tile names, one a line')
    ap.add_argument('--out')
    a = ap.parse_args(argv)
    info = cardinfo.read(a.card)
    box = cellmod.bbox_of(a.osm)
    with open(a.tiles, encoding='utf-8') as f:
        tiles = [t.strip() for t in f if t.strip()]
    key = slug(a.country)
    try:
        prof = profile_data(info, a.country, a.iso, [int(r) for r in a.relation.split(',')],
                            cellmod.cells_for_bbox(box, tiles), box,
                            'build/' + os.path.basename(a.osm), local='local/%s.toml' % key)
    except ProfileError as e:
        raise SystemExit(str(e))
    for p in write(prof, local_data(info, os.path.abspath(a.card)), a.out):
        print('wrote', p)


if __name__ == '__main__':
    main(sys.argv[1:])
