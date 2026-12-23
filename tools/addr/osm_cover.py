#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""How much of a country's building stock carries an address in OSM.

    osm_cover.py EXTRACT.osm.pbf

Counts buildings, and the buildings and points (entrances, address nodes) that have both
addr:housenumber and addr:street. A low share means street search would find few houses;
a register file is the better source where the country has one (see REGISTERS).
"""
import os
import sys
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

WARN_BELOW = 0.20
Cover = namedtuple('Cover', 'buildings addressed')

# ISO alpha-2 -> (reader for [addr] register, what the data is, its licence). A reader needs its
# file at [data] addresses; other countries have none yet, so OSM tags are their only source.
REGISTERS = {
    'IS': ('stadfangaskra', 'Staðfangaskrá, the address register from HMS', 'open data, fasteignaskra.is'),
    'FI': ('ryhti', 'Ryhti open_address, from Syke', 'CC BY 4.0'),
    'NO': ('kartverket', 'Matrikkelen - Adresse, from Kartverket', 'CC BY 4.0'),
    'DK': ('dar', 'Danmarks Adresseregister, from Klimadatastyrelsen', 'CC BY 4.0'),
}


def register_for(iso2):
    """(reader, description, licence) for a country's register, or None."""
    return REGISTERS.get((iso2 or '').upper())


def count(pbf):
    """Cover for an extract. Reads tags only, so it stays fast on a whole country."""
    import osmium
    import osmium.filter
    import osmium.osm

    flt = osmium.filter.KeyFilter('building', 'addr:housenumber')
    buildings = addressed = 0
    for o in osmium.FileProcessor(pbf).with_filter(flt):
        is_node = isinstance(o, osmium.osm.Node)
        if is_node:
            built = False
        elif isinstance(o, (osmium.osm.Way, osmium.osm.Relation)):
            built = o.tags.get('building', 'no') != 'no'
        else:
            if isinstance(o, osmium.osm.Changeset):
                # Keep the original AttributeError for changeset input.
                getattr(o, 'is_node')()
            continue
        buildings += built
        if o.tags.get('addr:housenumber') and o.tags.get('addr:street') and (built or is_node):
            addressed += 1
    return Cover(buildings, addressed)


def share(cover):
    """The share as 0..1; points inside a counted building can push it over 1, so it is capped."""
    if not cover.buildings:
        return 0.0
    return min(1.0, cover.addressed / cover.buildings)


def report(cover):
    """(percent text, warning or None)."""
    pct = '%.0f %%' % (100 * share(cover))
    if not cover.buildings:
        return pct, 'The extract has no buildings, so there is nothing to count.'
    if share(cover) < WARN_BELOW:
        return pct, ('Under %d %% of buildings have an address in OSM. Street search will find few '
                     'houses; use a register file if the country has one.' % round(100 * WARN_BELOW))
    return pct, None


def main(argv):
    import cli_help
    cli_help.help_exit(__doc__)
    if len(argv) != 1:
        raise SystemExit('usage: osm_cover.py EXTRACT.osm.pbf')
    c = count(argv[0])
    pct, warn = report(c)
    print('%d buildings, %d with an address: %s' % (c.buildings, c.addressed, pct))
    if warn:
        print('warning:', warn)


if __name__ == '__main__':
    main(sys.argv[1:])
