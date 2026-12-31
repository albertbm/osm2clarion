#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Parts of a card's background redrawn from OSM inside one area (area mode).

An area build keeps the base card's background, so its woods, water and towns are as old as
the card. This swaps single classes of the background records for OSM's, inside the area's
boundary only, on levels 1 and 2 (the tiles) and 3 to 5 (LEV3456R.DAT):

    theme   layer  kind      class  what                       levels
    built   0      polygon   02b    built-up land              1-5
    green   3      polygon   01a    wood                       1-4
    green   3      polygon   01b    heath                      1-4
    green   3      polygon   01d    park                       1-3
    water   7      polygon   015    lake, pond, reservoir      1-5
    water   8      polygon   010    river, as an area          1-4
    water   8      line      010    river (stream: 1-2 only)   1-5 (4, 5: RIVER_KM)
    water   9      polygon   011    canal, as an area          1-3
    water   9      line      011    canal                      1-3
    rail    10     line      001    railway (no sidings)       1-2
    sites   4      polygon   026    airport grounds            1-4
    sites   4      polygon   02a    runway                     1-2
    sites   5      polygon   025    cemetery                   1-2
    sites   5      polygon   01e    golf course                1-2
    sites   5      polygon   020    shopping centre, retail    1-2
    sites   5      polygon   021    stadium, sports centre     1-2
    sites   5      polygon   022    industrial land            1-2
    sites   5      polygon   073    university                 1-2
    sites   5      polygon   074    hospital                   1-2
    borders 11     line      008    region border (admin_level 4)        1-5
    borders 11     line      009    county border (admin_level 6)        1-4
    borders 11     line      00a    municipality border (admin_level 8)  1-2
    names   -      label     -      the names the record lacks (LABELS)   1-5 (4, 5: cities)
    names   25     point     -      the icon that goes with a name        1-2
    names   -      label     -      bays, fjords and straits (BAY_KM)     1-3

With --level6, level 6 (one record for the whole card, all of Europe) is drawn again inside the
boundary: its lakes and rivers (L6_AREA, L6_RIVER); the card's shapes clear of the boundary stay
as they are.
A bay's name goes on water the record already draws, also off the boundary where that ends
at the shore; such a record gets its names and is otherwise left as it is. The sea's own name
gives its place to a bay's. With --bays all, levels 1 and 2 name every named bay (BAY_KM).
With --border (extract and apply), the card's country border near OSM's outline is drawn along
OSM's (country_border, levels 1 to 5, within BORDER_TOL metres), and no region line runs along
the area's own outline or the coast where the regions end at the shore.
Everything else stays the card's: other classes of those layers, the country border elsewhere
(and on level 6).
A level-5 record also carries the roads of its parcel (w7/w8); they are kept as they are. Names are only added: lakes, waterways, national parks, parks, places and suburbs,
airports, golf courses, shopping centres, stadiums, castles, theme parks, universities, town
halls, museums, cemeteries. A tile whose roads step ran without --keep-names holds none of
the card's own place and site labels; there the card's icons of those kinds go too, and each
name comes with its icon. With --keep-names both stay and OSM's are added. A name whose
text would run into one the record has is left out (CHAR_W, RANK). WATER_KM: a
waterway is named on a coarse level only when the whole of it is long enough.

A parcel wholly inside the boundary gets OSM's shapes of a class in place of the card's. A parcel the boundary crosses keeps the card's shapes outside
the boundary, cut at it, and gets OSM's inside. A record that does not rebuild byte for byte
is left as it is.

    bg_osm.py extract PBF OUT.pickle --relation ID[,ID] [--admin 4,6,8] [--border] [--clip] [--seats NAME,NAME]
    bg_osm.py merge OUT.pickle IN.pickle [IN.pickle ...] [--box LON0,LAT0,LON1,LAT1]
    bg_osm.py apply --profile NAME AREAS.pickle [--themes green,water,built,rail,sites,borders,names] [--levels 5] [--border] [--level6] [--coarse-detail full|light] [--no-woods OUTLINE.wkb|all] [--bays all] [--jobs N (default: the cores; 1 draws in this process)] FILE_IN FILE_OUT ...

--clip cuts every shape at the relation's own boundary, so the extracts of two countries
that share a border hold each piece once (an extract reaches past its country). merge joins
such extracts: the boundary is the union of theirs and the shapes are all of them; with --box,
only the shapes that reach into the box, and the boundary within a degree of it.

FILE is a map tile or LEV3456R.DAT. Meadows and grass are left out: the card draws none and
in farmland they would paint whole parcels green. Needs osmium and shapely.
"""
import os
import pickle
import re
import struct
import sys
from typing import Any, Iterable, TypedDict, cast

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

POLY, LINE = 0x80, 0x40


import clarion_bg  # noqa: E402
import clarion_format  # noqa: E402
from clarion_bg import Group, Record, Shape, Sub  # noqa: E402


def subs_of(layer: Group | None) -> list[Sub]:
    """The subgroups of a record's layer, in the file's order; one left unparsed comes as it is, with 'raw'."""
    if not layer:
        return []
    first = cast(Sub, layer)
    return [first] + first.get('more', [])


class Failures:
    """How many overlays GEOS gave up on since the count was last set to 0."""
    count = 0


# (theme, layer, kind, class, OSM kinds first-wins, levels)
SPECS = [
    ('built', 0, POLY, 0x2b, ('built',), (1, 2, 3, 4, 5)),
    ('green', 3, POLY, 0x1a, ('forest',), (1, 2, 3, 4)),
    ('green', 3, POLY, 0x1d, ('park',), (1, 2, 3)),
    ('green', 3, POLY, 0x1b, ('heath',), (1, 2, 3, 4)),
    ('water', 7, POLY, 0x15, ('lake',), (1, 2, 3, 4, 5, 6)),
    ('water', 8, POLY, 0x10, ('riverarea',), (1, 2, 3, 4)),
    ('water', 8, LINE, 0x10, ('river', 'stream'), (1, 2, 3, 4, 5, 6)),
    ('water', 9, POLY, 0x11, ('canalarea',), (1, 2, 3)),
    ('water', 9, LINE, 0x11, ('canal',), (1, 2, 3)),
    ('rail', 10, LINE, 0x01, ('rail',), (1, 2)),
    ('sites', 4, POLY, 0x26, ('airport',), (1, 2, 3, 4)),
    ('sites', 4, POLY, 0x2a, ('runway',), (1, 2)),
    ('sites', 5, POLY, 0x25, ('cemetery',), (1, 2)),
    ('sites', 5, POLY, 0x1e, ('golf',), (1, 2)),
    ('sites', 5, POLY, 0x20, ('retail',), (1, 2)),
    ('sites', 5, POLY, 0x21, ('sports',), (1, 2)),
    ('sites', 5, POLY, 0x22, ('industrial',), (1, 2)),
    ('sites', 5, POLY, 0x73, ('university',), (1, 2)),
    ('sites', 5, POLY, 0x74, ('hospital',), (1, 2)),
    ('borders', 11, LINE, 0x08, ('adm4',), (1, 2, 3, 4, 5)),
    ('borders', 11, LINE, 0x09, ('adm6',), (1, 2, 3, 4)),
    ('borders', 11, LINE, 0x0a, ('adm8',), (1, 2)),
]
THEMES = ('green', 'water', 'built', 'rail', 'sites', 'borders', 'names')
ADMIN = ('4', '6', '8')                             # admin_level of region, county and municipality borders (extract --admin)
ADMIN_KINDS = ('adm4', 'adm6', 'adm8')
RUNWAY_M = 45                                       # a runway's width where OSM gives none
LINE_LEVELS = {'stream': (1, 2)}
# A river is drawn on level 4 or 5 only when the whole of it (whole_lengths: its pieces of one
# name joined end to end) is at least this long. Measured on the 2011 card inside Poland: its
# levels 4 and 5 draw about 8,800 km of the OSM rivers (lines and river areas of layer 8 class
# 0x10 within 1.5 km; 8,809 km on level 4, 8,718 on level 5), and the OSM rivers of 80 km or
# more come to 8,743 km (60 km: 11,352; 100 km: 7,124).
# Level 6 (--level6), measured on the 2011 card's one level-6 record against OSM Poland: its
# rivers inside Poland come to 3,246 km, the OSM rivers of 250 km whole length or more to 3,504
# (200 km: 4,898; 300 km: 2,249). It draws 3 lakes in Poland, and OSM has 3 of 60 km2 or more
# (the next is 48); a level-6 square parcel unit is about 9.4 km2 there, so 25 * 0.25 (AREA_FACTOR)
# is about 59 km2. The speck floor changes nothing on this level (the record comes out byte for
# byte the same with none), so it is the levels 3 and 4 one.
L6_RIVER, L6_AREA, L6_SPECK = 250, 25, 50
RIVER_KM = {4: 80, 5: 80, 6: L6_RIVER}
# --coarse-detail light, levels 3 and 4, nearer to what the 2014 QY7 coarse file draws of Finland
# and Denmark. The smallest whole lake in square parcel units: on level 3 the card draws 12% of the
# lakes from 2896 and 64% from 4096; on level 4 it draws few under 16384, but that drops lakes of 57 km2.
LIGHT_LAKE = {3: 4096, 4: 8192}
LIGHT_NO_CANAL = (3,)          # the card has 3 canal lines on level 3
LIGHT_WOOD = (3, 4)            # where --no-woods leaves woods out
PREFIX = {1: 0xc100, 2: 0x5000, 3: 0xa000, 4: 0x8000, 5: 0x8000, 6: 0x8000}   # a shape type's high byte, read off the 2011 card
# What a format changes in the tables around here. The shipped QY8 cards are the reference.
# Level 1 on the EU tiles (Leeds B50R068R, Koeln B48R060R, Oslo B58R060R, Helsinki B58R050R) and the
# US tiles (Quebec B40R0B0R, Providence B38R0B0R, Orlando B28R0B8R) is 0xc0 in every polygon, never 0xc1.
FORMAT_PREFIX = {'x08-03': {1: 0xc000}}
# The US card has no built-up kind (0x2b) on levels 1 and 2: around Quebec, Providence and Orlando
# layer 0 is empty there (class 0x2d, 37 level-1 shapes in the 124 MB Quebec tile), and on level 5 of
# LEV3456R; level 3 has class 0x2d (2,515 shapes). The EU tiles do draw 0x2b, one fill over each town.
FORMAT_NO_BUILT = {'x08-03': (1, 2, 5)}
# The 2017 European QY8 coarse file has airport ground (class 0x26) on level 3 only (160 shapes) and
# region lines (class 0x08) up to level 4 (1,026 shapes): none of the first on level 4, none of the
# second on level 5.
FORMAT_NO_KIND = {'x08-03': {'built': FORMAT_NO_BUILT['x08-03'], 'airport': (4,), 'adm4': (5,)}}
# Smallest patch in square parcel units. The US park (0x1d) 5th percentile is 435 on level 1 (Orlando,
# 254 parks; Providence 950, Quebec 1,160) and 81 on level 2 (Orlando; Providence 58, Quebec 83).
FORMAT_MIN_AREA = {'x08-03': {1: 450, 2: 70}}
# The largest background record a level may have, in bytes plain, where the stock cards show more or
# less room than MAX_PLAIN. QY8 levels 1 and 2: the US tiles' largest, 81,888 (Providence) and 169,624
# (Providence; Orlando 62,268, Quebec 88,172; EU Koeln 147,840). The coarse levels: the largest record
# of the 2017 European QY8 file (level 3: 249,272, 4: 317,860, 5: 181,200, 6: 43,380) and of the 2014
# European QY7 file (3: 216,520, 4: 256,380, 5: 178,560). Level 4 on QY8 stays under 262,140, the
# furthest a 16-bit offset in 4-byte units reaches. A record too large is thinned smallest patches
# first, and a site kind (mall, school, hospital, sports, cemetery, airport) is not thinned.
FORMAT_MAX_PLAIN = {'x08-03': {1: 82000, 2: 170000, 3: 249000, 4: 262000, 5: 181000, 6: 43000},
                    'x08-02': {3: 216000, 4: 256000, 5: 178000}}
FORMAT_SITES_STAY = ('x08-03',)


def format_specs(specs, name):
    """specs with a format's level changes applied; a format that changes nothing gets them back as they are."""
    skip = FORMAT_NO_KIND.get(name, {})
    if not skip:
        return specs
    out = []
    for s in specs:
        levels = tuple(v for v in s[5] if v not in skip.get(s[4][0], ()))
        if levels:
            out.append(s[:5] + (levels,))
    return out
PARCEL = {1: (1 / 32, 1 / 48), 2: (1 / 8, 1 / 12), 3: (1 / 2, 1 / 3), 4: (2, 4 / 3), 5: (8, 16 / 3),
          6: (88, 176 / 3)}   # degrees of lon, lat; level 6 is one record for the whole card (EU 2011 box)
UNITS = 2048
# Smallest patch drawn, in square parcel units. The 2011 card's 5th percentile is 400-560
# (level 1), 70-200 (level 2), about 300 (levels 3, 4) for wood and built-up land, and a
# quarter of that for lakes; OSM is cut into far more pieces, so the floors sit above it.
# Level 5: built-up land 5th percentile 792 (22 shapes), so 1000 sits above it as 400 does
# over level 4's 300.
MIN_AREA = {1: 1500, 2: 600, 3: 500, 4: 400, 5: 1000, 6: L6_AREA}
# A coarse level drops a piece smaller than its floor over this before the pieces are joined:
# a town's blocks are each far below its floor. A level-5 parcel unit is 4 level-4 units each
# way, so 800 = 50 * 16 drops pieces of the same ground size as levels 3 and 4 do.
SPECK = {3: 50, 4: 50, 5: 800, 6: L6_SPECK}
AREA_FACTOR = {'runway': 0.05, 'built': 0.7, 'lake': 0.25, 'riverarea': 0.25, 'canalarea': 0.25, 'airport': 0.5, 'cemetery': 0.5,
               'golf': 0.5, 'retail': 0.5, 'sports': 0.5, 'industrial': 0.7, 'university': 0.5, 'hospital': 0.5}
# OSM maps a town block by block and a wood stand by stand; the card draws one shape. Before
# the area floor is applied the pieces are closed over gaps of twice this many parcel units
# (and, for built-up land, of at least CLOSE_DEG degrees: a street).
CLOSE_UNITS = {'built': 1.5, 'forest': 1.0}
CLOSE_DEG = {'built': 1.2e-4}
MIN_LINE = 12                          # shortest line piece drawn, in parcel units
SIMPLIFY = 1.5e-5                      # extract: about one level-1 parcel unit
NLAYERS = 26                           # the layer table of every shipped record that has one
MAX_PLAIN = 150000                     # a record larger than this is thinned out (FORMAT_MAX_PLAIN: per format and level)
# What goes first from a record that is too large: wood, then lakes and rivers, then built-up
# land, and only then the rest. The names stay through all of it.
THIN_ORDER = ('green', 'water', 'built', 'rail', 'sites', 'borders')
BG_W2 = (0x19, 0xfa)

# Names (theme 'names'): (OSM kinds, label code, type bits, flags, levels, smallest size in
# parcel units: an area for polygons, a length for lines, None for points; the class of the
# icon point drawn with it in layer 25, or None; the text offset word of a point label).
# Label code and icon class go in pairs on the 2011 card (0x68 with 0x0c, 0xce with 0x76,
# 0xcb with 0x6e ...). A record that carries no label of the card's own (a tile whose roads
# step dropped them: no --keep-names) also loses the card's icons of these classes, so that
# every icon left has its name; otherwise icons are only added. A name is added
# only where the parcel's record does not carry it already, and after every entry the record
# has: the road labels are found by their offset in the section, which must not move.
# A level shows at two scale bands, each with its bit in the label's type word: (the nearer band,
# the wider one, or None where the level has one band).
LABEL_BANDS = {1: (0x8000, 0x4000), 2: (0x4000, 0x1000), 3: (0x8000, 0x2000), 4: (0x8000, None), 5: (0x8000, None)}
LABEL_OFFSET = 0x0c00                                          # the text offset word of most of the QY7 card's point labels
LABELS = [
    (('lake',), 0x88, 0x100, 0x2800, (1, 2, 3), 6000, None, None),
    (('river',), 0x82, 0x100, 0x2800, (1, 2, 3), 900, None, None),
    (('stream',), 0x82, 0x100, 0x2800, (1, 2), 900, None, None),
    (('canal',), 0x85, 0x100, 0x2800, (1, 2), 900, None, None),
    (('natpark',), 0x8d, 0x100, 0x2800, (1, 2), None, None, None),
    (('park',), 0xce, 0, 0x4800, (1, 2), 5000, 0x76, 0x0c00),
    (('city', 'town'), 0x68, 0, 0x4800, (1, 2, 3, 4, 5), None, 0x0c, 0x0c00),    # on levels 4 and 5 those owed() names
    (('village',), 0x68, 0, 0x4800, (1, 2), None, 0x0c, 0x0c00),
    (('hamlet',), 0x68, 0, 0x4800, (1,), None, 0x0c, 0x0c00),
    (('suburb',), 0x69, 0x100, 0x4800, (1,), None, None, 0x2c00),
    (('p_airport',), 0x91, 0, 0x4800, (1, 2, 3), None, 0x26, 0x2c00),
    (('p_airfield',), 0xa0, 0, 0x4800, (1,), None, 0x31, 0x2c00),
    (('p_golf',), 0x90, 0, 0x4800, (1, 2), None, 0x1e, 0x2c00),
    (('p_mall',), 0x92, 0, 0x4800, (1,), None, 0x20, 0x2c00),
    (('p_stadium',), 0x93, 0, 0x4800, (1,), None, 0x21, 0x2c00),
    (('p_castle',), 0x9e, 0, 0x4800, (1,), None, 0x23, 0x2c00),
    (('p_fun',), 0x9d, 0, 0x4800, (1, 2), None, 0x24, 0x2c00),
    (('p_university',), 0xc9, 0, 0x4800, (1,), None, 0x73, 0x2c00),
    (('p_townhall',), 0xcb, 0, 0x4800, (1,), None, 0x6e, 0x2c00),
    (('p_museum',), 0xd1, 0, 0x4800, (1,), None, 0x64, 0x2c00),
    (('p_cemetery',), 0x95, 0x100, 0x4800, (1,), None, None, 0x2c00),
    (('bay',), 0x87, 0x100, 0x2800, (1, 2, 3), None, None, None),      # 0x89 where the sea polygon is under it (bay_points)
]
# Bays, fjords and straits (natural=bay, natural=strait: an area, a way along the water or a
# node). Stock QY8 (2017 card, the Bergen and Trondheim tile and the coarse file) against OSM
# Norway. The code goes by the shape under the name: all 3,719 labels of 0x87 on level 1 lie on
# a layer-7 shape of class 0x14, and a fjord that is part of the sea polygon has its own name
# under the sea's code, 0x89 (155 names: SILDEGAPET, SIRAFJORDEN, STAVFJORDEN). Levels 1 and 2
# repeat a name at the sea name's spacing, the wide band at twice that; a name with one label is
# on the near band alone (51 of 51), and so is every name on level 3 (34 labels, 28 names).
# Levels 4 and 5 have none. No name is nearer to land than 46 units on the near band and 93 on
# the wide one, as the sea's (bg_encode.SEA_CLEAR). The 2014 QY7 card has one label a name on
# each level (136 of 144 names), on both bands (c187 on 149 of 152, 5087 on 119 of 132).
# Stock names the long fjords: of the ways along a fjord 15 of 1,026 under 3 km, 42 of 192
# from 3 to 6 km, 179 of 341 from 6 km on level 1, much the same on level 2, and 5 of 88 of
# 50 km or more on level 3; of 3,741 nodes it names 6. BAY_KM is the smallest a level names, a
# way by its length and an area by the longer side of its box; a node has no size. With
# apply --bays all (the profile's [build] background_bays) levels 1 and 2 name every one, and
# a bay with no name on the wide band's spacing gets one there where it has room. That is not
# stock's: a small cove would show at 50 and 100 m and at 500 m, and not at 200 m or 1 km.
BAY_KM = {1: 6, 2: 6, 3: 50}
BAY_ALL = (1, 2)
BAY_LABEL, BAY_SHAPE = 0x87, (7, 0x14)      # the label code and the (layer, class) of a fjord drawn apart from the sea
BAY_REACH = 1.0                             # degrees: extract keeps a bay this far off the boundary, which may end at the shore
ICON_LAYER = 25
# A label is left out where its text would run into another: the unit draws every label it is
# given. A character is taken as CHAR_W x CHAR_H parcel units around the label's point (measured
# at the middle scale of a level on the 2011 QY7 screen; the levels scale alike). A level's
# names are decided together (plan_labels): the kinds in the order of RANK, within a kind the
# biggest first, each against the names given before it in its own parcel and the eight around.
# So a town keeps its name beside a museum's whichever record is redrawn first, and of two
# towns too close for both the bigger is named. An airport with an IATA code comes first: it is
# named on every level that names airports, and a town beside it takes another place.
# QY8 decides each band by itself, the near band with letters half as wide in parcel units
# (stock's labels start to meet at the same letter width on both bands once the near band's
# is halved), and tries under and over the icon before it gives a name up. A letter is as wide
# on the screen at every latitude, so it takes more parcel units in the north (stretch).
CHAR_W, CHAR_H = clarion_bg.LETTER
CHAR_LAT = clarion_bg.LETTER_LAT    # where CHAR_W was measured: a parcel unit is narrower on the ground further north
MAX_LETTERS = 36            # the longest name on the stock QY8 tiles; a longer one is left out there
BESIDE = 0x2c00             # QY7, this offset word: the text starts beside its icon; others are centred on the point
# How a format writes a label (label_entries). The 2011 QY7 card gave LABELS its type bits and
# offset words. Three things the 2014 QY7 card (coarse file and ten Nordic tiles) settles
# otherwise: bit 0x100 is on level-1 water, suburb, area and cemetery names only (levels 2 and 3
# have 0x50xx, 0x40xx, 0xa0xx, 0x80xx and no 0x51xx or 0xa1xx); a river on level 3 has code 0x83
# (1,730 labels, none with 0x82); the beside word is 0x2d00 on level 1 (12,076 labels) and 0x2c00
# above.
# The 2017 QY8 card (coarse file and five tiles) has none of the QY7 forms. A label is one entry
# per band, the wider band's first, with no bit 0x100, and an icon point per band. The offset
# word of a label with an icon is 0x34d9 on levels 1 to 3 (110,297 of 304,809 place labels on
# level 1, then 0x35d9 and 0x34d8) and 0x33da on levels 4 and 5 (621 of 1,999); it is the same
# for 3 letters as for 22, so the text starts beside the icon. Where that place is taken the
# text goes under the icon (0xe68a: one letter west, one line south; 0xe68d on levels 4 and 5)
# or over it (0xe627). Of the level-2 place labels 136,103 are beside, 33,545 under and 26,813
# over; golf courses 1,467, 386 and 347. Counting the labels that meet another under either
# reading of the low byte says negative is south: on the wide band of the Oslo tile's level 2,
# 384 of 7,074 beside labels meet one against 1,970 the other way. A band has its own choice:
# OS is under its icon at 1 km and beside it at 500 m.
# A label without an icon (suburb, cemetery) has its text centred: the high byte is minus 13.15
# a letter (3 letters -39, 9 letters -118) and the low byte -39. Ten letters no longer fit a
# signed byte, so bits 12 to 14 of the label's x word hold k and both bytes are divided by
# k + 1: k is the letters over ten (7,576 suburb and 3,693 cemetery labels: the bytes times
# k + 1 give -13.1 a letter and -39 for every k).
BESIDE_L1 = 0x2d00
QY8 = 'x08-03'
QY8_OFFSET = {1: 0x34d9, 2: 0x34d9, 3: 0x34d9, 4: 0x33da, 5: 0x33da}
QY8_UNDER = {1: 0xe68a, 2: 0xe68a, 3: 0xe68a, 4: 0xe68d, 5: 0xe68d}
QY8_OVER = {1: 0xe627, 2: 0xe627, 3: 0xe627, 4: 0xe627, 5: 0xe627}
QY8_LETTER = 26.3           # a letter's width in the units of the offset word's high byte
QY8_LINE = 79               # a line's height in the units of its low byte
X_BITS = 0x7ff              # a label's place in its x word; the offset scale k sits above it
X_SCALE = 12
# On the wider band stock QY8 has every place on levels 1 and 2, and on level 3 the big ones
# (Finland, Norway, Denmark: 25 of the 29 named towns of 15,000 to 20,000 people, 15 of 33 of
# 10,000 to 15,000, 8 of 89 of 5,000 to 10,000); the 2014 QY7 card the same (0xa068 against
# 0x8068). A lake is there from about 150,000 square parcel units (Helsinki tile, level 1:
# median 0.32 km2 on both bands against 0.05 km2 on the near one alone; level 2: 4.7 against
# 0.8) and never on level 3 (1,781 labels, all 0x8088). Suburb, cemetery and park-area names
# are mostly on the near band alone (23%, 44%, 26% on both). Level 3 names an airport on the
# near band alone (310 labels, none on the wide band).
WIDE_PLACE, WIDE_LAKE = 15000, 150000
QY8_NEAR_ONLY = ('suburb', 'p_cemetery', 'natpark')
QY8_NEAR_ONLY_AT = {3: ('lake', 'p_airport', 'bay')}


def s8(b):
    return b - 256 if b > 127 else b


def offset_scale(letters):
    """k of a centred QY8 label: its offset bytes are the offset over k + 1."""
    return letters // 10


def centred_offset(letters):
    """The QY8 offset word of a label without an icon: its text centred on the point."""
    over = offset_scale(letters) + 1
    return (-int(letters * QY8_LETTER / 2 / over) & 0xff) << 8 | (-(39 // over) & 0xff)


def positions(fmt, level, row, off):
    """The offset words a name may take, the first choice first."""
    if fmt != QY8 or row[6] is None or off is None:
        return [off]
    return [off, QY8_UNDER[level], QY8_OVER[level]]


def label_entries(fmt, level, row, text, wide):
    """([(type word, flags, offset word or None)], [icon type word]) a format writes for one
    name on a level. row: its LABELS row; wide: whether it is big enough for the wider band."""
    kinds, code, bits, flags, _levels, _floor, icon, off = row
    near, far = LABEL_BANDS[level]
    if level == 3 and code == 0x82:
        code = 0x83
    if fmt == QY8:
        if far is None or not wide or kinds[0] in QY8_NEAR_ONLY or kinds[0] in QY8_NEAR_ONLY_AT.get(level, ()):
            bands = [near]
        else:
            bands = [far, near]
        if not flags & 0x4000:
            off = None
        elif icon is None:
            off = centred_offset(len(text.decode('utf-8', 'replace')))
        else:
            off = QY8_OFFSET[level]
        return [(band | code, flags, off) for band in bands], [band | icon for band in bands if icon is not None]
    band = near | (far or 0) if wide or kinds[0] not in PLACE_KINDS else near
    if (level, kinds[0]) == (3, 'p_airport'):
        band = near            # 0x8091 on the 2014 card too, never 0xa091
    if off == BESIDE and level == 1:
        off = BESIDE_L1
    return [(band | (bits if level == 1 else 0) | code, flags, off)], [band | icon] if icon is not None else []


RANK = ('p_airport', 'city', 'village', 'lake', 'river', 'natpark', 'park', 'suburb', 'hamlet', 'bay', 'p_castle', 'p_stadium',
        'p_museum', 'p_university', 'p_mall', 'p_fun', 'p_golf', 'p_townhall', 'p_airfield', 'p_cemetery', 'canal', 'stream')
SEA_LABEL = 0x89            # the cards step writes the sea's name on a grid of its own; it gives way to every name


def code_rank(code):
    """Where a label the record already has stands in RANK, by its code: a place label between
    a city and a village, since most on the card are villages and farms, the sea's name last, a
    code of the card's own that is not written here just below a village, so a city, town or
    village does not give way to it."""
    if code == SEA_LABEL:
        return len(RANK)
    if code == PLACE_LABEL:
        return RANK.index('city') + 0.5
    return min((RANK.index(r[0][0]) for r in LABELS if r[1] == code), default=RANK.index('village') + 0.5)


PLACE_LABEL = 0x68
# The smallest town a coarse level names. Stock QY8 (2017 European card) against the OSM places
# of Finland, Norway and Denmark. Level 4 has 45 of the 52 cities and, of the towns, 17 of the
# 77 of 20,000 people or more and 6 of the 645 below. Stock is choosier than a floor (it leaves
# Porvoo, 51,885, and Moss, 50,647, unnamed) and what it goes by is not in OSM; 20,000 is the
# size below which it names next to none. Level 5 has 9 of the 12 places of 200,000 or more,
# 2 of the 7 of 100,000 to 200,000 and none smaller. A national capital is on both whatever its
# size (VADUZ, ANDORRA LA VELLA, SAN MARINO, MONACO).
# Level 4 also names the seat of a region whatever its size: 13 of the 14 places tagged
# capital=4 (the other is Longyearbyen, off the map), among them VADSØ (4,847 people) and
# STEINKJER (13,123), and of the towns under 20,000 with no such tag only MARIEHAMN and three
# old Danish county seats. How far the next bigger place is does not count: Alta (16,382,
# 168 km), Kuusamo (15,213, 167 km) and Ivalo (3,062, 143 km) are not there. A place_size has
# 'seat' for those; where OSM has no capital tag the build names the seats (extract --seats,
# [build] background_seats).
# Levels 1 to 3 name every city and town:
# stock has 406 of 477 on level 1, 422 on level 2, 52 of 52 cities and 65 of 77 towns of 20,000
# on level 3.
PLACE_FLOOR = {4: 20000, 5: 200000}
PLACE_KINDS = ('city', 'town', 'village', 'hamlet')


def owed(level, kind, size):
    """Whether a level names a city or town of this size (a place_size dict)."""
    if level <= 3 or size.get('capital') or (level == 4 and (kind == 'city' or size.get('seat'))):
        return True
    return size.get('population', 0) >= PLACE_FLOOR[level]


def place_order(kind, name, size):
    """Sort key of a place: the capital, then the most people, then city before town."""
    return not size.get('capital'), -size.get('population', 0), PLACE_KINDS.index(kind), name


def parcel_key(level, lon, lat):
    """(level, column, row) of the parcel a point lies in, counted from mesh 0; a parcel's own
    south-west corner gives its own. Not round(lon / w): level-5 parcels start at 4 degrees
    in 8 (20 W, 12 W), and both of those round to the same column."""
    import math
    w, h = PARCEL[level]
    return level, math.floor((lon + 924) / w + 1e-6), math.floor(lat / h + 1e-6)


def stretch(lat):
    """How much wider a letter is in parcel units at a latitude than where CHAR_W was measured."""
    import math
    return math.cos(math.radians(CHAR_LAT)) / math.cos(math.radians(min(abs(lat), 80)))


def label_box(x, y, text, off=None, unicode=False, scale=1.0, lat=CHAR_LAT):
    """The space a label's text takes, in parcel units. unicode: a QY8 label, its text UTF-8
    (a letter may be two bytes), its offset word the text's start from the point and x the
    whole x word. scale: the letter's size against CHAR_W; the near band's is half."""
    if unicode:
        k, x = x >> X_SCALE, x & X_BITS
        cw, ch = CHAR_W * scale * stretch(lat), CHAR_H * scale
        wide = len(text.decode('utf-8', 'replace')) * cw
        if off is None:
            return x - wide / 2, y - ch / 2, x + wide / 2, y + ch / 2
        x0 = x + s8(off >> 8) * (k + 1) / QY8_LETTER * cw
        mid = y + (s8(off & 0xff) * (k + 1) + 39) / QY8_LINE * ch
        return x0, mid - ch / 2, x0 + wide, mid + ch / 2
    wide = len(text) * CHAR_W * stretch(lat)
    x0 = x if off in (BESIDE, BESIDE_L1) else x - wide / 2
    return x0, y - CHAR_H / 2, x0 + wide, y + CHAR_H / 2


def boxes_meet(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def band_scale(level, band):
    """A letter's size on a QY8 band against CHAR_W: the near band shows at half the scale."""
    near, far = LABEL_BANDS[level]
    return 0.5 if far is not None and band == near else 1.0


def same_band(a, b):
    """Whether two placed boxes show at one scale; a box with no band shows at every scale."""
    return len(a) < 7 or len(b) < 7 or a[6] is None or b[6] is None or a[6] == b[6]
ICONS = frozenset(r[6] for r in LABELS if r[6] is not None)
ROAD_LABEL = 0x00ff
LAKE_LABEL = 0x88
# A waterway's name is written at a level only when the whole waterway (its ways of one name
# joined end to end) is this long, in km: a mill stream is not named at 5 miles to the inch.
WATER_KM = {1: 0, 2: 15, 3: 100}

AREA_RULES = [
    ('landuse', {'forest'}, 'forest'), ('natural', {'wood'}, 'forest'), ('natural', {'heath'}, 'heath'),
    ('leisure', {'park', 'garden'}, 'park'), ('landuse', {'village_green'}, 'park'),
    ('landuse', {'residential', 'commercial', 'retail', 'industrial'}, 'built'),
    ('natural', {'water'}, 'lake'), ('landuse', {'reservoir', 'basin'}, 'lake'),
    ('waterway', {'riverbank'}, 'riverarea'), ('waterway', {'dock'}, 'canalarea'),
    ('aeroway', {'aerodrome'}, 'airport'), ('landuse', {'cemetery'}, 'cemetery'),
    ('leisure', {'golf_course'}, 'golf'), ('leisure', {'stadium', 'sports_centre'}, 'sports'),
    ('amenity', {'university', 'college'}, 'university'), ('amenity', {'hospital'}, 'hospital'),
]
# drawn on top of built-up land, so these areas are both
ALSO = [('landuse', {'retail'}, 'retail'), ('shop', {'mall'}, 'retail'), ('landuse', {'industrial'}, 'industrial')]
WATER_AS = {'river': 'riverarea', 'stream': 'riverarea', 'canal': 'canalarea', 'ditch': None, 'drain': None,
            'wastewater': None}


PLACES = {'city': 'city', 'town': 'town', 'village': 'village', 'hamlet': 'hamlet', 'suburb': 'suburb'}
BAYS = ('bay', 'strait')            # natural=*: named water that is part of the sea
POI_RULES = [
    ('leisure', {'golf_course'}, 'p_golf'), ('shop', {'mall'}, 'p_mall'), ('leisure', {'stadium'}, 'p_stadium'),
    ('historic', {'castle'}, 'p_castle'), ('tourism', {'theme_park'}, 'p_fun'), ('leisure', {'water_park'}, 'p_fun'),
    ('tourism', {'museum'}, 'p_museum'), ('amenity', {'townhall'}, 'p_townhall'),
    ('amenity', {'university'}, 'p_university'), ('landuse', {'cemetery'}, 'p_cemetery'),
    ('boundary', {'national_park'}, 'natpark'),
]


SEAT_TAGS = ('2', '3', '4')         # capital=N: the seat of a unit of that admin_level


def place_size(tags, seats=()):
    """{'population': n, 'capital': True, 'seat': True} of a place's tags, each only when the
    tags give it. seats: the names of the places that are a region's seat with no tag saying so."""
    out = {}
    digits = re.sub(r'[\s.,\u00a0]', '', tags.get('population', ''))
    if digits.isdigit():
        out['population'] = int(digits)
    if tags.get('capital') == 'yes':
        out['capital'] = True
    if tags.get('capital') in SEAT_TAGS or tags.get('name') in seats:
        out['seat'] = True
    return out


def poi_kind(tags):
    """The kind of a named OSM object that gets a label of its own (and most an icon), or None."""
    if not tags.get('name'):
        return None
    if tags.get('aeroway') == 'aerodrome':
        return 'p_airport' if tags.get('iata') else 'p_airfield'
    for key, values, kind in POI_RULES:
        if tags.get(key) in values:
            return kind
    return None


def ring_segments(polys, shared=False):
    """The segments of the polygons' rings, each once and from its lesser end: an (n, 4) array.
    shared: only those of two rings or more (a border between neighbours, not an outer edge)."""
    import numpy as np
    parts = []
    for g in polys:
        for p in (g.geoms if hasattr(g, 'geoms') else [g]):
            for ring in [p.exterior, *p.interiors]:
                c = np.asarray(ring.coords)
                seg = np.hstack([c[:-1], c[1:]])
                flip = (seg[:, 0] > seg[:, 2]) | ((seg[:, 0] == seg[:, 2]) & (seg[:, 1] > seg[:, 3]))
                seg[flip] = seg[flip][:, [2, 3, 0, 1]]
                parts.append(seg)
    if not parts:
        return np.zeros((0, 4))
    seg, n = np.unique(np.vstack(parts), axis=0, return_counts=True)
    return seg[n > 1] if shared else seg


def border_lines(polys, edge, levels=ADMIN, shared=False):
    """{kind: [line]} of {admin_level: [polygon]}, levels from the highest unit down: each
    stretch of border once, under the highest unit it bounds, inside the area only and none
    of the area's own outline (the card draws that itself). Neighbours share their OSM ways,
    so a common border is the same segments in both."""
    import numpy as np
    import shapely
    from shapely.ops import linemerge
    out, above = {}, np.zeros((0, 4))
    shapely.prepare(edge)
    rim = edge.boundary.buffer(4 * SIMPLIFY, 2)
    shapely.prepare(rim)
    row = np.dtype((np.void, 32))
    shore = None
    if shared:
        # the outer edge of the highest units: the country's outline and, where the regions end
        # at the shore inside the area (territorial waters), the coast
        from shapely.ops import unary_union
        top = next((polys[lv] for lv in levels if polys.get(lv)), None)
        if top:
            shore = unary_union(top).boundary.buffer(1e-7, 1)
            shapely.prepare(shore)
    for level, kind in zip(levels, ADMIN_KINDS):
        seg = ring_segments(polys.get(level) or [], False)
        if shore is not None and len(seg):
            # shared (extract --border): an edge no neighbour of the level has is no region line
            # where it lies on that outer edge; elsewhere (a unit alone in its parent, such as a
            # town with no town beside it) it stays the unit's outline
            both = ring_segments(polys.get(level) or [], True)
            alone = ~np.isin(seg.view(row).ravel(), np.ascontiguousarray(both).view(row).ravel())
            mx, my = (seg[:, 0] + seg[:, 2]) / 2, (seg[:, 1] + seg[:, 3]) / 2
            seg = seg[~(alone & shapely.contains_xy(shore, mx, my))]
        if not len(seg):
            continue
        new = seg[~np.isin(np.ascontiguousarray(seg).view(row).ravel(), np.ascontiguousarray(above).view(row).ravel())]
        above = np.vstack([above, new])
        mx, my = (new[:, 0] + new[:, 2]) / 2, (new[:, 1] + new[:, 3]) / 2
        new = new[shapely.contains_xy(edge, mx, my) & ~shapely.contains_xy(rim, mx, my)]
        if not len(new):
            continue
        merged = linemerge(cast(Any, shapely.linestrings(new.reshape(-1, 2, 2))).tolist())
        keep = [l.simplify(SIMPLIFY) for l in lines(merged) if l.length > 4 * SIMPLIFY]
        if keep:
            out[kind] = keep
    return out


def classify(tags):
    """The kinds of an OSM area: a tuple, empty when the background draws none of it."""
    out = []
    for key, values, kind in AREA_RULES:
        if tags.get(key) in values:
            if kind == 'lake' and tags.get('water') in WATER_AS:
                kind = WATER_AS[tags['water']]
            if kind:
                out.append(kind)
            break
    out += [kind for key, values, kind in ALSO if tags.get(key) in values and kind not in out]
    return tuple(out)


def classify_way(tags):
    """The kind of an OSM waterway or railway line, or None. A stream counts only with a
    name; a railway only as running track, above ground."""
    if tags.get('railway') == 'rail':
        if tags.get('service') or tags.get('tunnel') == 'yes':
            return None
        return 'rail'
    v = tags.get('waterway')
    if tags.get('tunnel') in ('yes', 'culvert') or tags.get('intermittent') == 'yes':
        return None
    if v == 'river' or v == 'canal':
        return v
    if v == 'stream' and tags.get('name'):
        return 'stream'
    return None


def extract(argv):
    import osmium
    import osmium.filter
    import osmium.geom
    from shapely import wkb
    from shapely.geometry import Point
    from shapely.prepared import prep
    rel = set()
    levels = ADMIN
    if '--admin' in argv:
        i = argv.index('--admin'); levels = tuple(argv[i + 1].split(',')); del argv[i:i + 2]
    shared = '--border' in argv
    if shared: argv.remove('--border')
    clip = '--clip' in argv
    if clip: argv.remove('--clip')
    if '--relation' in argv:
        i = argv.index('--relation'); rel = {int(v) for v in argv[i + 1].split(',')}; del argv[i:i + 2]
    seats = ()
    if '--seats' in argv:
        i = argv.index('--seats'); seats = tuple(v.strip() for v in argv[i + 1].split(',') if v.strip()); del argv[i:i + 2]
    src, dest = argv
    if not rel:
        raise SystemExit('extract wants --relation ID: the boundary the background is redrawn inside')
    fab = osmium.geom.WKBFactory()
    items, inside, count, admin, bays = [], {}, {}, {}, []
    floor = MIN_AREA[1] * min(AREA_FACTOR.values()) * PARCEL[1][0] * PARCEL[1][1] / UNITS ** 2 / 4

    def keep(kind, g, tags=None):
        name = (tags or {}).get('name')
        size = place_size(tags, seats if kind in ('city', 'town') else ()) if kind in PLACES.values() and tags else {}
        items.append((kind, g.wkb, name, size) if size else (kind, g.wkb, name) if name else (kind, g.wkb))
        count[kind] = count.get(kind, 0) + 1

    class H(osmium.SimpleHandler):
        def node(self, n):
            if not n.tags.get('name'):
                return
            tags = {t.k: t.v for t in n.tags}
            kind = PLACES.get(tags.get('place', '')) or poi_kind(tags)
            if kind:
                keep(kind, Point(n.location.lon, n.location.lat), tags)
            elif tags.get('natural') in BAYS:
                bays.append((Point(n.location.lon, n.location.lat), tags['name']))

        def way(self, w):
            tags = {t.k: t.v for t in w.tags}
            runway = tags.get('aeroway') == 'runway'
            kind = 'runway' if runway else classify_way(tags)
            # a closed way comes again as an area
            bay = kind is None and tags.get('natural') in BAYS and tags.get('name') and not w.is_closed()
            if kind is None and not bay:
                return
            try:
                g = wkb.loads(fab.create_linestring(w), hex=True)
            except (RuntimeError, osmium.InvalidLocationError):
                return
            if runway:
                try:
                    width = float(tags.get('width', '').split()[0])
                except (ValueError, IndexError):
                    width = RUNWAY_M
                keep('runway', g.buffer(max(15.0, min(100.0, width)) / 2 / 111320 * 1.3, cap_style='flat'))
                return
            g = g.simplify(SIMPLIFY)
            if bay:
                bays.append((g, tags['name']))
            elif not g.is_empty:
                keep(kind, g, tags)

        def area(self, a):
            if not a.from_way() and a.orig_id() in rel:
                try:
                    inside[a.orig_id()] = wkb.loads(fab.create_multipolygon(a), hex=True)
                except (RuntimeError, osmium.InvalidLocationError) as e:
                    raise SystemExit('relation %d does not close: %s' % (a.orig_id(), e))
            tags = {t.k: t.v for t in a.tags}
            kinds = classify(tags)
            poi = poi_kind(tags)
            level = tags.get('admin_level') if tags.get('boundary') == 'administrative' and not a.from_way() else None
            bay = tags.get('natural') in BAYS and tags.get('name')
            if not kinds and not poi and level not in levels and not bay:
                return
            try:
                g = wkb.loads(fab.create_multipolygon(a), hex=True)
            except (RuntimeError, osmium.InvalidLocationError):
                return
            if level in levels:
                admin.setdefault(level, []).append(g)
            if poi:
                keep(poi, valid(g).representative_point(), tags)
            if bay:
                bays.append((g.simplify(SIMPLIFY * 4), tags['name']))
            g = g.simplify(SIMPLIFY)
            if g.is_empty or g.area < floor:
                return
            for kind in kinds:
                keep(kind, g, tags)

    # nothing the handler keeps is without one of these keys: an untagged node, a building or
    # an unnamed street never reaches Python (9 in 10 objects of an extract)
    keys = ({'name', 'railway', 'waterway', 'aeroway', 'boundary'}
            | {key for key, _values, _kind in (*AREA_RULES, *ALSO, *POI_RULES)})
    H().apply_file(src, locations=True, idx='flex_mem', filters=[osmium.filter.KeyFilter(*sorted(keys))])
    edge = boundary(rel, inside, src)
    found = {it[2] for it in items if it[0] in ('city', 'town') and len(it) > 3 and it[3].get('seat')}
    if set(seats) - found:
        raise SystemExit('--seats: no city or town named %s in %s' % (', '.join(sorted(set(seats) - found)), src))
    if clip:
        n = len(items)
        items[:] = clip_items(items, edge)
        print('clipped at the boundary: %d of %d shapes kept' % (len(items), n))
    # after the clip: a bay lies off the shore, where many a boundary ends
    waters = prep(edge.simplify(0.01).buffer(BAY_REACH))
    for g, name in bays:
        if not g.is_empty and waters.intersects(g):
            keep('bay', g, {'name': name})
    near = edge.simplify(0.01).buffer(0.06)          # the outline in full detail takes very long to buffer
    for kind, ls in border_lines({k: [p for p in v if p.intersects(near)] for k, v in admin.items()}, edge, levels, shared).items():
        for l in ls:
            keep(kind, l)
    with open(dest, 'wb') as f:
        # bays: an extract made before bays were read has no such entry (label_check)
        pickle.dump(dict(inside=edge.wkb, items=items, bays=count.get('bay', 0)), f)
    print('background areas', len(items), dict(sorted(count.items())), 'inside %.2f deg2' % edge.area)


def clip_items(items, edge):
    """The items cut at edge: a shape inside stays whole, one outside goes, one across the
    boundary keeps its part inside (cut piece by piece, since the outline in full is slow)."""
    from shapely import wkb
    from shapely.geometry import box
    from shapely.ops import unary_union
    from shapely.prepared import prep
    from shapely.strtree import STRtree
    inner = prep(edge)
    a, b, c, e = edge.bounds
    pieces = [g for x in range(int(a // 0.5), int(c // 0.5) + 1) for y in range(int(b // 0.5), int(e // 0.5) + 1)
              if not (g := edge.intersection(box(x * 0.5, y * 0.5, x * 0.5 + 0.5, y * 0.5 + 0.5))).is_empty]
    tree = STRtree(pieces)
    out = []
    for it in items:
        g = wkb.loads(it[1])
        if inner.contains(g):
            out.append(it)
            continue
        if g.geom_type == 'Point' or not inner.intersects(g):
            continue
        g = valid(g)
        cut = unary_union([g.intersection(pieces[i]) for i in tree.query(g)])
        if g.geom_type in ('Polygon', 'MultiPolygon'):
            cut = unary_union([p for p in getattr(cut, 'geoms', [cut]) if p.geom_type in ('Polygon', 'MultiPolygon')])
        elif g.geom_type in ('LineString', 'MultiLineString'):
            cut = unary_union([p for p in getattr(cut, 'geoms', [cut]) if p.geom_type in ('LineString', 'MultiLineString')])
        if not cut.is_empty:
            out.append((it[0], cut.wkb, *it[2:]))
    return out


def merge(argv):
    """bg_osm.py merge: clipped extracts of several countries as one."""
    from shapely import wkb
    from shapely.geometry import box
    from shapely.ops import unary_union
    area = None
    if '--box' in argv:
        i = argv.index('--box'); lon0, lat0, lon1, lat1 = map(float, argv[i + 1].split(',')); del argv[i:i + 2]
        area = box(lon0, lat0, lon1, lat1)
    if len(argv) < 2:
        sys.exit(__doc__)
    dest, srcs = argv[0], argv[1:]
    edges, items, bays = [], [], []
    for src in srcs:
        with open(src, 'rb') as f:
            d = pickle.load(f)
        edges.append(wkb.loads(d['inside']))
        bays.append(d.get('bays'))
        if area is None:
            items += d['items']
            continue
        items += [it for it in d['items'] if wkb.loads(it[1]).intersects(area)]
    edge = unary_union(edges)
    if area is not None:
        edge = edge.intersection(area.buffer(1.0, join_style='mitre'))
    with open(dest + '.tmp', 'wb') as f:
        pickle.dump(dict(inside=edge.wkb, items=items, **({} if None in bays else dict(bays=sum(bays)))), f)
    os.replace(dest + '.tmp', dest)
    print('background areas', len(items), 'from', len(srcs), 'extracts, inside %.2f deg2' % edge.area)


def boundary(rel, found, src='the extract'):
    """The union of the boundaries found {relation id: geometry}; stops unless every relation
    asked for is among them. One that a clipped extract holds only a part of does not
    assemble, and redrawing the others alone would leave its land as the card has it."""
    from shapely.ops import unary_union
    missing = sorted(set(rel) - set(found))
    if missing:
        raise SystemExit('relation %s of %s does not assemble as an area in %s; nothing is redrawn'
                         % (', '.join(map(str, missing)), ', '.join(map(str, sorted(rel))), src))
    return unary_union([found[r] for r in sorted(found)])


def valid(g):
    return g if g.is_valid else g.buffer(0)


def on_every_core(fn, geoms, *args):
    """fn(geoms, *args) in one thread a core: shapely's array functions run GEOS outside the interpreter lock."""
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor
    cores = os.cpu_count() or 1
    if len(geoms) < 1000:
        return fn(geoms, *args)
    with ThreadPoolExecutor(cores) as pool:        # many small parts: the big shapes lie together
        return np.concatenate(list(pool.map(lambda part: fn(part, *args), np.array_split(geoms, 32 * cores))))


UNION_FROM, UNION_KEEP = 20_000, 2_000_000     # points: a union worth keeping, and how many stay


def covered(areas, shapes):
    """unary_union of the valid forms of shapes. A lake of half a million points lies under
    hundreds of parcels: each one is checked once, and its union with the same others is kept."""
    import shapely
    from shapely.ops import unary_union
    checked, unions = areas.checked, areas.unions
    key = tuple(map(id, shapes))
    if (got := unions.pop(key, None)) is not None:
        unions[key] = got
        return got[0]
    for g in shapes:
        if id(g) not in checked:
            checked[id(g)] = (g, valid(g))          # g kept so its id stays its own
    union = unary_union([checked[id(g)][1] for g in shapes])
    size = int(shapely.get_num_coordinates(shapes).sum())
    if size >= UNION_FROM:
        unions[key] = (union, size, shapes)
        while len(unions) > 1 and sum(n for _, n, _ in unions.values()) > UNION_KEEP:
            del unions[next(iter(unions))]          # the one unused longest
    return union


def outside(shapes, area):
    """The parts of the polygons that lie outside area."""
    from shapely.geometry import box
    from shapely.prepared import prep
    from shapely.strtree import STRtree
    whole = prep(area)
    cells, tree = [], None
    out = []
    for g in shapes:
        if not whole.intersects(g):
            out.append(g)
        elif not whole.contains(g):
            if tree is None:        # cut in pieces, so a wood on the border does not walk the whole outline
                a, b, c, d = area.bounds
                cells = [p for i in range(int((c - a) * 2) + 1) for j in range(int((d - b) * 2) + 1)
                         if not (p := area.intersection(box(a + i / 2, b + j / 2, a + i / 2 + 0.5, b + j / 2 + 0.5))).is_empty]
                tree = STRtree(cells)
            for i in sorted(tree.query(g)):
                if not g.is_empty:
                    g = overlay('difference', g, cells[i])
            if not g.is_empty:
                out.append(only_polygons(g))
    return [g for g in out if not g.is_empty]


class Areas:
    """The OSM shapes and the boundary, with what one parcel needs of them."""

    def __init__(self, path, themes=THEMES, drawn: Iterable[int] = range(1, 7)):
        """drawn: the levels of the files to be redrawn; what no such level draws or names is not loaded."""
        from shapely import wkb
        from shapely.prepared import prep
        from shapely.geometry import box
        self.levels: set[int] | None = None  # only these levels are redrawn (apply --levels); None: all
        self.level6 = False                  # apply --level6: the one level-6 record of the card too
        self.coarse_only = False             # no tile to redraw: the full-detail shapes go once coarsen has read them
        self.border = False                  # apply --border: the card's country border along OSM's (country_border)
        self.prefix = PREFIX                 # a shape type's high byte per level; main sets the format's (FORMAT_PREFIX)
        self.min_area = MIN_AREA             # the same of the smallest patch (FORMAT_MIN_AREA)
        self.max_plain: dict[int, int] = {}  # a level's largest record where the format's differs (FORMAT_MAX_PLAIN)
        self.sites_stay = False              # a record too large is thinned without its site kinds (FORMAT_SITES_STAY)
        self.unicode = False                 # names keep every letter, as a UTF-8 format writes them (QY8)
        self.fmt = 'x08-02'                  # the format whose label forms are written (label_entries)
        self.light = False                   # apply --coarse-detail light
        self.no_woods: Any = None            # where light leaves woods out: True everywhere, or a shape
        # parcel_key -> boxes of the labels given there, in degrees: (x0, y0, x1, y1, text, rank)
        self.placed = {}
        self.had = {}                   # the same of the labels the card's records carry (note_labels)
        self.texts = {}                 # parcel_key -> (texts, lake_key of the lake names) the record carries
        self.cands = {}                 # level -> the names its parcels could carry (note_file), for plan_labels
        self.plan = None                # parcel_key -> [(label, icon or None)] once plan_labels has run
        self.sizes = {}                 # id of a place's point -> its place_size
        self.bays: str | None = None    # 'all': levels 1 and 2 name every bay (apply --bays all); None: BAY_KM
        self.shore = {}                 # (level, column, row) -> a record's land and fjord shapes (note_shore)
        self.seas = {}                  # parcel_key -> [(type, x, y, box)] of the sea names its record carries
        self.stone = {}                 # parcel_key -> {(type, x, y)} of the sea names a bay's name takes the place of
        self.middles = {}               # id of a named shape -> (the shape, its representative point), see middle()
        from shapely.strtree import STRtree
        with open(path, 'rb') as f:
            d = pickle.load(f)
        self.themes = set(themes)
        self.specs = [s for s in SPECS if s[0] in self.themes]
        drawn = set(drawn)
        wanted = {k for s in self.specs for k in s[4] if drawn.intersection(s[5]) and drawn.intersection(LINE_LEVELS.get(k) or s[5])}
        self.edge = wkb.loads(d['inside'])
        self.inside = prep(self.edge)
        self.outline = self.edge.boundary       # the area's own outline: the country border where it runs on land
        # the boundary in pieces, so cutting a parcel at it does not walk the whole outline
        a, b, c, e = self.edge.bounds
        cells, x = [], a
        while x < c:
            y = b
            while y < e:
                g = self.edge.intersection(box(x, y, x + 0.5, y + 0.5))
                if not g.is_empty:
                    cells.append(g)
                y += 0.5
            x += 0.5
        self.cells, self.cell_tree = cells, STRtree(cells)
        self.geoms, named = {}, {}
        label_kinds = {k for r in LABELS if drawn.intersection(r[4]) for k in r[0]} if 'names' in self.themes else set()
        rivers = []
        for it in d['items']:
            kind, b = it[0], it[1]
            g = None
            if kind in wanted:
                g = wkb.loads(b)
                self.geoms.setdefault(kind, []).append(g)
            if kind == 'river' and kind in wanted and len(it) > 2:
                rivers.append((g, it[2]))
            if kind in label_kinds and len(it) > 2:
                g = g if g is not None else wkb.loads(b)
                named.setdefault(kind, []).append((g, it[2]))
                if len(it) > 3 and kind in PLACE_KINDS:
                    self.sizes[id(g)] = it[3]
        self.base = {k: (v, STRtree(v)) for k, v in self.geoms.items()}
        named = {k: whole_lengths(v) for k, v in named.items()}
        self.named = {k: (v, STRtree([i[0] for i in v])) for k, v in named.items()}
        self.coarse = {}
        self.river_km = whole_lengths(rivers)    # named rivers with the length of the whole river
        self.checked: dict = {}
        self.unions: dict = {}

    def middle(self, g):
        """valid(g).representative_point(), kept: a lake or a forest named in OSM is one shape
        every parcel it touches asks for, and checking a big one is slow."""
        got = self.middles.get(id(g))
        if got is None:
            got = self.middles[id(g)] = (g, valid(g).representative_point())     # g kept so its id stays its own
        return got[1]

    def land(self, rect):
        """The part of rect inside the boundary."""
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
        parts = [self.cells[int(i)].intersection(rect) for i in self.cell_tree.query(rect)]
        parts = [p for p in parts if not p.is_empty]
        return unary_union(parts) if parts else Polygon()

    def tree(self, kind, level):
        """A kind's shapes for a level: the coarse levels get them simplified and the specks dropped."""
        import numpy as np
        import shapely
        from shapely.strtree import STRtree
        if (kind, level) not in self.coarse and kind not in self.base:
            return [], None
        if level <= 2:
            return self.base[kind]
        if self.light and (kind == 'canal' and level in LIGHT_NO_CANAL or
                           kind == 'forest' and level in LIGHT_WOOD and self.no_woods is True):
            return [], None
        if (kind, level) not in self.coarse and kind == 'river' and level in RIVER_KM:
            long = [g for g, _, km in self.river_km if km is not None and km >= RIVER_KM[level]]
            out = [g for g in (g.simplify(PARCEL[level][0] / UNITS * 0.4) for g in long) if not g.is_empty]
            self.coarse[kind, level] = (out, STRtree(out) if out else None)
        if (kind, level) not in self.coarse:
            w, h = PARCEL[level]
            unit = w / UNITS
            floor = MIN_AREA[level] * AREA_FACTOR.get(kind, 1) * (w / UNITS) * (h / UNITS) / SPECK[level]
            if self.light and kind == 'lake' and level in LIGHT_LAKE:     # the whole lake, so none loses a piece at a parcel edge
                floor = LIGHT_LAKE[level] * (w / UNITS) * (h / UNITS)
            geoms = np.array(self.base[kind][0], dtype=object)
            poly = np.isin(shapely.get_type_id(geoms), (shapely.GeometryType.POLYGON, shapely.GeometryType.MULTIPOLYGON))
            keep = ~(poly & (shapely.area(geoms) < floor))
            simple, poly = on_every_core(shapely.simplify, geoms[keep], unit * 0.4), poly[keep]
            for i in np.flatnonzero(poly & ~on_every_core(shapely.is_valid, simple)):
                simple[i] = valid(simple[i])
            out = simple[~shapely.is_empty(simple)].tolist()
            if self.light and kind == 'forest' and level in LIGHT_WOOD and self.no_woods is not None:
                out = outside(out, self.no_woods)
            self.coarse[kind, level] = (out, STRtree(out) if out else None)
        return self.coarse[kind, level]

    def coarsen(self, levels):
        """Build the shapes of the coarse levels among `levels` now, so forked processes share one copy."""
        levels = sorted(v for v in levels if v > 2 and not (self.levels and v not in self.levels))
        if not levels:
            return
        for kind in list(self.base):
            for level in levels:
                if any(kind in s[4] and level in s[5] and (s[2] == POLY or level in LINE_LEVELS.get(kind, s[5]))
                       for s in self.specs):
                    self.tree(kind, level)
            if self.coarse_only:         # one kind at a time, so the next one's shapes reuse the room
                del self.base[kind], self.geoms[kind]
                if kind == 'river':
                    self.river_km = []

    def forget_names(self):
        """Drop what only plan_labels reads."""
        self.named, self.sizes, self.cands, self.middles = {}, {}, {}, {}
        self.shore, self.had, self.texts, self.placed = {}, {}, {}, {}

    def named_near(self, kind, rect):
        if kind not in self.named:
            return []
        items, tree = self.named[kind]
        return [items[int(i)] for i in tree.query(rect) if items[int(i)][0].intersects(rect)]

    def near(self, kind, level, rect):
        geoms, tree = self.tree(kind, level)
        if tree is None:
            return []
        return [geoms[int(i)] for i in tree.query(rect) if geoms[int(i)].intersects(rect)]


def only_polygons(g):
    from shapely.ops import unary_union
    if g.geom_type in ('Polygon', 'MultiPolygon'):
        return g
    return unary_union(list(polygons(g)))


def overlay(op, a, b):
    """a.intersection(b) or a.difference(b); GEOS gives up on some inputs, which then go
    through a zero-width buffer first."""
    import shapely
    try:
        return getattr(a, op)(b)
    except shapely.errors.GEOSException:
        fix = lambda g: only_polygons(g).buffer(0) if g.geom_type not in ('LineString', 'MultiLineString') else g
        try:
            return getattr(fix(a), op)(fix(b))
        except shapely.errors.GEOSException:
            Failures.count += 1
            return a if op == 'difference' else shapely.geometry.Polygon()


def unit_coords(pts, lon0, lat0, w, h):
    return [(lon0 + x / UNITS * w, lat0 + y / UNITS * h) for x, y in pts]


def polygons(g):
    for p in (g.geoms if hasattr(g, 'geoms') else [g]):
        if p.geom_type == 'Polygon' and not p.is_empty:
            yield p
        elif hasattr(p, 'geoms'):
            yield from polygons(p)


def lines(g):
    for p in (g.geoms if hasattr(g, 'geoms') else [g]):
        if p.geom_type == 'LineString' and not p.is_empty:
            yield p
        elif hasattr(p, 'geoms'):
            yield from lines(p)


def poly_shapes(g, typ, lon0, lat0, w, h, min_units, min_hole=None):
    """Ring shapes of a (multi)polygon already cut to the parcel."""
    import bg_encode
    from shapely.geometry import Polygon
    unit2 = (w / UNITS) * (h / UNITS)
    out = []
    for p in polygons(g):
        if p.area < min_units * unit2:
            continue
        if min_hole is not None:
            p = Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area >= min_hole * unit2])
        for q in bg_encode.no_holes(p):
            if q.geom_type != 'Polygon' or q.is_empty:
                continue
            s = bg_encode.ring_shape(q.exterior, lon0, lat0, w, h, typ)
            if s:
                out.append(s)
    return out


def line_shapes(g, typ, lon0, lat0, w, h, min_units: float = MIN_LINE):
    import bg_encode
    from shapely.ops import linemerge
    parts = list(lines(g))
    if not parts:
        return []
    merged = linemerge(parts) if len(parts) > 1 else parts[0]
    out = []
    for ln in lines(merged):
        if ln.length < min_units * w / UNITS:
            continue
        out += bg_encode.line_shapes(ln, lon0, lat0, w, h, typ)
    return out


def split_extra(plain):
    """(record with its layer table at unit 11, the units that sat in front of it). A parcel
    that reaches into further countries lists them in units 11 up to the table (73 coarse
    records of the 2011 card have one such unit); the list is kept and put back by join_extra."""
    w = list(struct.unpack_from('>22H', plain))
    if w[9] in (0, 0xffff) or w[9] <= 11 or w[7] != 0xffff:
        return plain, b''
    n = w[9] - 11
    for i in (9, 11, 13, 15, 17):
        if w[i] not in (0, 0xffff):
            w[i] -= n
    return struct.pack('>22H', *w) + plain[44 + 4 * n:], plain[44:44 + 4 * n]


def join_extra(plain, extra):
    if not extra:
        return plain
    w = list(struct.unpack_from('>22H', plain))
    n = len(extra) // 4
    for i in (9, 11, 13, 15, 17):
        if w[i] not in (0, 0xffff):
            w[i] += n
    return struct.pack('>22H', *w) + extra + plain[44:]


def fold(text, unicode=False):
    """A name as a QY7 card writes it: upper case, the letters of Latin-1 as they are. The 2014
    card's labels in Denmark, Norway, Sweden and Finland keep Æ, Ø, Å, Ä, Ö, É and the Á of
    Sami names as Latin-1 bytes (SÆRSLEV, RØDBYHAVN, JYVÄSKYLÄ). A letter Latin-1 lacks takes
    the factory's spelling as in a road name (clarion_format.NAME_FOLD: GYÔR), or else loses
    its mark (BIALYSTOK, GDANSK, CUNOJOHKA; Ŋ as N), and what is no Latin letter is dropped.
    With [build] map_letters the letters of the set go to their slots instead.
    unicode: upper case, every letter kept, in UTF-8 as QY8 cards write their names (GLÆSIBÆR)."""
    if unicode:
        return text.upper().strip().encode('utf-8')
    import unicodedata
    slots = set(clarion_format.MAP_LETTERS.values())
    own = lambda c: c in slots or '\xc0' <= c <= '\xff' and c != '\xd7'
    plain = lambda c: (clarion_format.NAME_FOLD.get(c) or clarion_format.PLAIN.get(c) or unicodedata.normalize('NFKD', c)).upper()
    t = clarion_format.slot_letters(text.upper().replace('\u00df', 'SS'))
    t = ''.join(c if own(c) else plain(c) for c in t)
    return ''.join(c for c in t if ' ' <= c < '\x7f' or own(c)).strip().encode('latin-1')


def read_names(sec):
    """(entries, where they end, sub-table offset in bytes or None) of a names section, or
    None when it is not in the form this reads. An entry is (type, flags, x, y, offset word
    or None, text bytes)."""
    if len(sec) < 24:
        return None
    six, n = struct.unpack_from('>HH', sec, 0)
    pairs = struct.unpack_from('>10H', sec, 4)
    if (six, n) == (0xffff, 0):
        six = 6                                     # no entries, the sub-table alone
    if six != 6 or any(pairs[i] != 0xffff for i in (0, 4, 6, 8)):
        return None
    sub = 4 * pairs[2] if pairs[2] != 0xffff else None
    end = sub if sub is not None else len(sec)
    p, out = 24, []
    try:
        for _ in range(n):
            typ, flags, x, y = struct.unpack_from('>HHHH', sec, p); p += 8
            off = None
            if flags & 0x4000:
                off = struct.unpack_from('>H', sec, p)[0]; p += 2
            ln = struct.unpack_from('>H', sec, p)[0]; p += 2
            out.append((typ, flags, x, y, off, sec[p:p + ln])); p += ln
    except struct.error:
        return None
    if p > end or end - p > 3 or any(sec[p:end]):
        return None
    return out, p, sub


def entry_bytes(typ, flags, x, y, text, off=None):
    raw = text + b'\0' * (len(text) % 2)
    if flags & 0x4000:
        return struct.pack('>HHHHHH', typ, flags, x, y, LABEL_OFFSET if off is None else off, len(raw)) + raw
    return struct.pack('>HHHHH', typ, flags, x, y, len(raw)) + raw


def add_names(sec, labels):
    """The names section with labels [(type, flags, x, y, text bytes)] added after its
    entries, or None when the section is not in a form this reads. sec None: a new section."""
    if sec is None:
        body = b''.join(entry_bytes(*l) for l in labels)
        return struct.pack('>HH', 6, len(labels)) + b'\xff\xff\0\0' * 5 + body + b'\0' * (-len(body) % 4)
    got = read_names(sec)
    if got is None:
        return None
    ents, p, sub = got
    body = sec[24:p] + b''.join(entry_bytes(*l) for l in labels)
    body += b'\0' * (-len(body) % 4)
    hdr = bytearray(sec[:24])
    struct.pack_into('>HH', hdr, 0, 6, len(ents) + len(labels))
    if sub is None:
        return bytes(hdr) + body
    struct.pack_into('>H', hdr, 8, (24 + len(body)) // 4)
    return bytes(hdr) + body + sec[sub:]


def whole_lengths(items):
    """[(shape, name, km)] of named [(shape, name)]: km is the length of the whole waterway a
    line belongs to (the lines of one name that meet end to end), None for other shapes."""
    import math
    parent = {}

    def find(a):
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def ends(g, name):
        c = g.coords
        return [(name, round(c[i][0], 6), round(c[i][1], 6)) for i in (0, -1)]

    def km(g):
        c = list(g.coords)
        k = 111.2 * math.cos(math.radians(c[0][1]))
        return sum(math.hypot((x1 - x0) * k, (y1 - y0) * 111.2) for (x0, y0), (x1, y1) in zip(c, c[1:]))

    lens = {}
    for g, name in items:
        if g.geom_type == 'LineString':
            a, b = (find(e) for e in ends(g, name))
            parent[a] = b
    for g, name in items:
        if g.geom_type == 'LineString':
            r = find(ends(g, name)[0])
            lens[r] = lens.get(r, 0) + km(g)
    return [(g, name, lens[find(ends(g, name)[0])] if g.geom_type == 'LineString' else None) for g, name in items]


def lake_key(text):
    """A lake's name without the word for lake: the card writes SNIARDWY, OSM Jezioro Śniardwy."""
    for word in (b'JEZIORO ', b'JEZ. '):
        if text.startswith(word):
            return text[len(word):]
    return text


def label_row(kind, level):
    """The LABELS row a kind is written by on a level, or None where the level does not name it."""
    return next((r for r in LABELS if kind in r[0] and level in r[4]), None)


def candidate(row, order, key, lon0, lat0, pt, name, wide=True):
    """A name a parcel could carry: (rank, order within its kind, parcel_key, the parcel's lon0
    and lat0, its LABELS row, point, name, whether it is big enough for the wider band)."""
    return (RANK.index(row[0][0]), order, key, lon0, lat0, row, pt, name, wide)


def wide_place(level, kind, size):
    """Whether a place is on the wider band of a level too (WIDE_PLACE)."""
    return level != 3 or kind == 'city' or bool(size.get('capital')) or size.get('population', 0) >= WIDE_PLACE


def parcel_candidates(areas, level, rect, land, lon0, lat0, w, h, places=True):
    """The OSM names a parcel could carry, each a candidate(): a waterway where its longest
    piece in the parcel has its middle, an area where its own middle is, so one parcel carries
    it. Within a kind the order is a place's place_order, the longest waterway and the largest
    area first.
    places: cities, towns, villages and hamlets too; plan_labels takes those from the whole extract."""
    from shapely.ops import linemerge, unary_union
    unit2 = (w / UNITS) * (h / UNITS)
    key, out = parcel_key(level, lon0, lat0), []

    def add(row, order, pt, name, wide=True):
        if rect.contains(pt) and land.contains(pt):
            out.append(candidate(row, order, key, lon0, lat0, pt, name, wide))

    for row in LABELS:
        kinds, floor = row[0], row[5]
        if level not in row[4] or kinds[0] == 'bay':      # bay_candidates has the bays
            continue
        by_name = {}
        for kind in kinds:
            for g, name, km in areas.named_near(kind, rect):
                if kind in PLACE_KINDS:
                    size = areas.sizes.get(id(g), {})
                    if places and owed(level, kind, size):
                        add(row, place_order(kind, name, size), g, name, wide_place(level, kind, size))
                elif km is None or km >= WATER_KM[level]:
                    by_name.setdefault(name, []).append((g, km))
        for name, found in by_name.items():
            gs = [g for g, _ in found]
            kind = gs[0].geom_type
            if kind == 'Point':
                add(row, (0,), gs[0], name)
            elif kind in ('LineString', 'MultiLineString'):
                g = overlay('intersection', unary_union(gs), rect)
                parts = sorted(lines(linemerge(cast(Any, list(lines(g)))) if g.geom_type != 'LineString' else g),
                               key=lambda l: -l.length)
                if parts and parts[0].length >= floor * w / UNITS:
                    add(row, (-max(km or 0 for _, km in found),), parts[0].interpolate(0.5, normalized=True), name)
            else:
                big = max(gs, key=lambda g: g.area)
                if big.area >= floor * unit2:
                    add(row, (-big.area,), areas.middle(big), name, kinds[0] != 'lake' or big.area >= WIDE_LAKE * unit2)
    return out


def place_labels(areas, level, cands, own=None):
    """Give the candidates of one level their labels, the most important first, each kept
    clear of the labels given before it in its own parcel and the eight around, and of the
    labels the card's records have there that are of its own rank or a higher one. A name other
    than a place's is not written twice in that neighbourhood for one kind. Returns parcel_key ->
    [(label or None, icon or None)]: label (type, flags, x, y, text bytes, offset word), icon
    (icon type, x, y); a name has as many of each as its format writes (label_entries). own: parcel_key -> (texts, lake keys, boxes) of the labels a record has,
    where note_labels has not been told of them."""
    w, h = PARCEL[level]
    out = {}
    named, named_wide = set(), set()       # the bays that have a name so far, and one on the wide band
    far = LABEL_BANDS[level][1]
    # stock QY7 writes an airport's name and a town's across each other; QY8 moves the town's instead
    crossing = {RANK.index('p_airport'), RANK.index('city')} if areas.fmt != QY8 else None

    def put(rank, key, lon0, lat0, row, pt, name, wide, skip=()):
        """The type words of the labels the name got at this point, [] for none. skip: the
        bands it has from an earlier point."""
        code = row[1]
        text = fold(name, areas.unicode)
        have, lakes, boxes = (own or {}).get(key) or (*areas.texts.get(key, ((), ())), ())
        if not text or text in have or (code == LAKE_LABEL and lake_key(text) in lakes):
            return []
        if areas.fmt == QY8 and len(text.decode('utf-8', 'replace')) > MAX_LETTERS:
            return []
        x = max(0, min(UNITS - 1, round((pt.x - lon0) / w * UNITS)))
        y = max(0, min(UNITS - 1, round((pt.y - lat0) / h * UNITS)))
        entries, icons = label_entries(areas.fmt, level, row, text, wide)
        per_band = areas.fmt == QY8
        xw = x
        if per_band and row[6] is None and entries[0][2] is not None:
            xw |= offset_scale(len(text.decode('utf-8', 'replace'))) << X_SCALE
        near = [(level, key[1] + i, key[2] + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        given = [o for k in near for o in areas.placed.get(k, ())]
        card = [o for k in near for o in areas.had.get(k, ())] + list(boxes)
        # QY8 decides each band on its own, as stock does; QY7's one entry holds both bands
        groups = [([e], icons[i:i + 1]) for i, e in enumerate(entries)] if per_band else [(entries, icons)]
        done = []
        for group, group_icons in groups:
            band = group[0][0] & 0xff00 if per_band else None
            if band in skip:
                continue
            scale = band_scale(level, band) if per_band else 1.0
            for off in positions(areas.fmt, level, row, group[0][2]):
                b = label_box(xw, y, text, off, areas.unicode, scale, pt.y)
                geo = (lon0 + b[0] / UNITS * w, lat0 + b[1] / UNITS * h, lon0 + b[2] / UNITS * w, lat0 + b[3] / UNITS * h, text, rank, band)
                meets = lambda o: boxes_meet(geo, o) and same_band(geo, o) and {rank, o[5]} != crossing
                if not any(map(meets, given)) and not any(meets(o) and o[5] <= rank for o in card):
                    break
            else:
                continue
            if row[0][0] == 'bay':
                # a bay's name repeats over its water; the card's own name of it, under either code, stands
                if any(o[4] == text and same_band(geo, o) for o in card):
                    continue
                for k in near:
                    for typ, sx, sy, sbox in areas.seas.get(k, ()):
                        if boxes_meet(geo, sbox) and same_band(geo, sbox):
                            areas.stone.setdefault(k, set()).add((typ, sx, sy))
            elif code != PLACE_LABEL and any(o[4] == text and o[5] == rank and same_band(geo, o) for o in given + card):
                continue
            areas.placed.setdefault(key, []).append(geo)
            given.append(geo)
            got = out.setdefault(key, [])
            got += [((typ, flags, xw, y, text, off), None) for typ, flags, _off in group]
            got += [(None, (typ, x, y)) for typ in group_icons]
            done += [typ for typ, _flags, _off in group]
        return done

    for c in sorted(cands, key=lambda c: (c[0], c[1], c[7], c[2])):
        rank, _order, key, lon0, lat0, row, pt, name, wide = c[:9]
        more = c[9] if len(c) > 9 else None       # a bay's other points (bay_candidates)
        if more and more['spare'] and more['bay'] in named:
            continue
        got = set()         # the bands this candidate has its name on
        for k, x0, y0, r, at, roomy in [(key, lon0, lat0, row, pt, more['roomy'] if more else False), *(more['others'] if more else ())]:
            # with every bay named, a bay not yet on the wide band goes there at its next place with room
            also = roomy and more is not None and more['bay'] not in named_wide
            types = put(rank, k, x0, y0, r, at, name, wide or also, got)
            got |= {t & 0xff00 for t in types}
            if types and more:
                named.add(more['bay'])
                if far is not None and any(t & far for t in types):
                    named_wide.add(more['bay'])
            # each band of a bay's one name looks for its own place: the wide band's letters are twice as wide
            if got and not (more and areas.fmt == QY8 and areas.bays == 'all' and level in BAY_ALL and more['bay'] not in named_wide
                            or not got - {far}):
                break
    return out


def note_shore(areas, plain, level, lon0, lat0, w, h):
    """Keep what a bay's name needs of a record: its land as a sea name sees it (all but the
    sea polygons), its land as a fjord's name sees it (all but those and the BAY_SHAPE
    shapes), and the BAY_SHAPE shapes; in parcel units counted from mesh 0."""
    import shapely
    from shapely.affinity import translate
    from shapely.geometry import Polygon, box
    try:
        rec, _fix = parse_whole(split_extra(plain)[0])
    except AssertionError:
        return
    def union(layer, cls=None):
        ps = [Polygon(sh['pts']) for g in subs_of(rec['layers'].get(layer)) if 'raw' not in g for sh in g['shapes']
              if len(sh['pts']) >= 4 and (cls is None or (g['kind'] == POLY and sh['type'] & 0xff == cls))]
        return shapely.union_all([p if p.is_valid else p.buffer(0) for p in ps])
    sea, fjord = union(1), union(*BAY_SHAPE)
    _, col, row = parcel_key(level, lon0, lat0)
    rect = box(0, 0, UNITS - 1, UNITS - 1)
    # the buffer closes the hairlines between a record's polygons
    areas.shore[level, col, row] = tuple(translate(g, col * UNITS, row * UNITS) for g in (
        rect.difference(sea.buffer(1.5)), rect.difference(shapely.union_all([sea, fjord]).buffer(1.5)), fjord.buffer(2)))


def bay_km(g, km):
    """How big a bay is: a way's whole length, the longer side of an area's box, 0 for a node."""
    import math
    if km is not None:
        return km
    if g.geom_type == 'Point':
        return 0.0
    x0, y0, x1, y1 = g.bounds
    return 111.2 * max(y1 - y0, (x1 - x0) * math.cos(math.radians((y0 + y1) / 2)))


def bay_points(level, g, grid) -> tuple[list[tuple[float, float, bool]], bool]:
    """([(lon, lat, on the wide band too)], repeat) where a bay could carry its name on a level.
    repeat: the name goes on every point, an area's on the sea name's points (grid,
    bg_encode.SEA_GRID). Else it goes on the first point with room: the node, the middle of the
    way, the spot of the area furthest from its edge and then the sea name's points in it."""
    import bg_encode
    import shapely
    if g.geom_type == 'Point':
        return [(g.x, g.y, False)], False
    if g.geom_type in ('LineString', 'MultiLineString'):
        p = g.interpolate(0.5, normalized=True)
        return [(p.x, p.y, False)], False
    w, h = PARCEL[level]
    sx, sy = bg_encode.SEA_GRID[level][0] * w, bg_encode.SEA_GRID[level][1] * h
    x0, y0, x1, y1 = g.bounds
    cand = bg_encode.grid_points(x0, y0, x1 - x0, y1 - y0, sx, sy)
    pts: list[tuple[float, float, bool]] = []
    if cand:
        hit = shapely.contains_xy(g, [p[0] for p in cand], [p[1] for p in cand])
        pts = [(x, y, round(x / sx) % 2 == 0 and round(y / sy) % 2 == 0) for (x, y), ok in zip(cand, hit) if ok]
    if grid and pts:
        return pts, True
    big = max(polygons(valid(g)), key=lambda p: p.area, default=None)
    if big is None:
        return [], False
    p = shapely.get_point(shapely.maximum_inscribed_circle(big), 0)
    return [(p.x, p.y, False)] + [(x, y, False) for x, y, _ in pts], False


BAY_NUDGE = (0, 45, 90, 135)        # parcel units a one-point name may move off its point to keep clear of land


def bay_areas(items):
    """name -> the bays of that name that are ways or areas, of [(shape, name, ...)]."""
    out = {}
    for g, name, *_ in items:
        if g.geom_type != 'Point':
            out.setdefault(name, []).append(g)
    return out


def bay_twice(g, name, areas_of):
    """Whether a bay's node stands for a bay OSM also has as a way or an area (bay_areas)."""
    return g.geom_type == 'Point' and any(o.distance(g) < 0.02 for o in areas_of.get(name, ()))


def bay_spots(px, py, nudge):
    """The places tried for a name at a point, the point first; nudge: those around it too."""
    import math
    return [(px + d * math.cos(a * math.pi / 4), py + d * math.sin(a * math.pi / 4))
            for d in (BAY_NUDGE if nudge else (0,)) for a in range(8 if d else 1)]


BAY_CLEAR, BAY_CLEAR_WIDE = 45, 90  # bg_encode.SEA_CLEAR: units off land on the near band and on the wide one
BAY_SPOTS = 24                      # the places a one-name bay may try


def bay_candidates(areas, level):
    """The bay names of one level, each a candidate(): on water the records draw (note_shore),
    as far from land as stock's nearest (bg_encode.SEA_CLEAR), under BAY_LABEL on a fjord's own
    shape and under the sea's code on the sea polygon. Where names repeat, a point inside two
    bays is the smaller one's and the smallest bay comes first, so a cove keeps its name inside
    a fjord; where a bay has one name the biggest comes first. A candidate has a tenth entry for
    place_labels: the bay, its other places, whether it is spare (only for a bay that got no
    name from its repeated ones), and whether its place is roomy (spot)."""
    import math
    import bg_encode
    from shapely.geometry import Point
    row = label_row('bay', level)
    items = areas.named.get('bay', ((), None))[0]
    if row is None or not items or not any(k[0] == level for k in areas.shore):
        return []
    w, h = PARCEL[level]
    every = areas.bays == 'all' and level in BAY_ALL
    grid = areas.fmt == QY8 and level in BAY_ALL
    clear, clear_wide = BAY_CLEAR, BAY_CLEAR_WIDE
    rows = {BAY_LABEL: row, SEA_LABEL: (*row[:1], SEA_LABEL, *row[2:])}
    whole = bay_areas(items)

    def room(px, py):
        """(units to the nearest land, the code) at a point, or None off the records read."""
        col, r = math.floor(px / UNITS), math.floor(py / UNITS)
        own = areas.shore.get((level, col, r))
        if own is None:
            return None
        p = Point(px, py)
        i, code = (1, BAY_LABEL) if own[2].contains(p) else (0, SEA_LABEL)
        around = [areas.shore.get((level, col + a, r + b)) for a in (-1, 0, 1) for b in (-1, 0, 1)]
        return min(s[i].distance(p) for s in around if s is not None and not s[i].is_empty) if any(
            s is not None and not s[i].is_empty for s in around) else float('inf'), code

    out, seen, owner = [], set(), {}
    spot_of = lambda lon, lat: ((lon + 924) / w * UNITS, lat / h * UNITS)
    owed = [it for it in items if every or bay_km(it[0], it[2]) >= BAY_KM[level]]
    points = {id(g): bay_points(level, g, grid) for g, _name, _km in owed}
    for g, _name, _km in sorted(owed, key=lambda it: it[0].area):
        for lon, lat, _wide in points[id(g)][0] if points[id(g)][1] else ():
            owner.setdefault(tuple(map(round, spot_of(lon, lat))), id(g))

    def spot(qx, qy, got):
        """(parcel_key, lon0, lat0, row, point, roomy) of a place in units from mesh 0. roomy:
        with every bay named, the place is far enough off land for the wide band too."""
        pt = Point(qx / UNITS * w - 924, qy / UNITS * h)
        key = parcel_key(level, pt.x, pt.y)
        return key, key[1] * w - 924, key[2] * h, rows[got[1]], pt, every and got[0] >= clear_wide

    for g, name, km in sorted(owed, key=lambda it: (-bay_km(it[0], it[2]), it[1])):
        size = bay_km(g, km)
        if bay_twice(g, name, whole):
            continue
        pts, repeat = points[id(g)]
        order = size if grid else -size
        for lon, lat, wide in pts if repeat else ():
            px, py = spot_of(lon, lat)
            got = room(px, py)
            at = (name, round(px), round(py))
            if owner.get(at[1:], id(g)) != id(g) or got is None or got[0] < clear or at in seen:
                continue
            seen.add(at)
            both = areas.fmt != QY8 or (wide and got[0] >= clear_wide)      # QY7 has one entry for both bands
            key, lon0, lat0, row, pt, roomy = spot(px, py, got)
            # the names of the wide band's own spacing first
            out.append((*candidate(row, (order,) if both else (order, 0), key, lon0, lat0, pt, name, both),
                        dict(bay=id(g), spare=False, others=(), roomy=roomy)))
        # one name: the first place with room, and the others for when a town or a smaller bay
        # has that one. An area whose repeated names all lost their place gets one too
        spots = []
        for i, (lon, lat, _wide) in enumerate(pts if not repeat else bay_points(level, g, False)[0]):
            for qx, qy in bay_spots(*spot_of(lon, lat), True):
                got = room(qx, qy)
                if got is not None and got[0] >= clear:
                    spots.append(spot(qx, qy, got))
                    if i:       # a point of the grid: one place is enough
                        break
            if len(spots) >= BAY_SPOTS:
                break
        if spots:
            key, lon0, lat0, row, pt, roomy = spots[0]
            out.append((*candidate(row, (order, 1), key, lon0, lat0, pt, name, areas.fmt != QY8),
                        dict(bay=id(g), spare=repeat, others=spots[1:BAY_SPOTS], roomy=roomy)))
    return out


def plan_labels(areas):
    """Decide every level's labels in one pass over all its parcels, so that what a place
    gets does not hang on which record is redrawn first. The places come from the whole
    extract, whatever files were given: two runs on two cells agree on them at the cells' edge."""
    areas.plan = {}
    # a level may have water off the boundary and no record inside it
    for level in sorted(set(areas.cands) | {k[0] for k in areas.shore}):
        w, h = PARCEL[level]
        cands = list(areas.cands.get(level, ()))
        for kind in PLACE_KINDS:
            row = label_row(kind, level)
            for pt, name, _km in areas.named.get(kind, ((), None))[0] if row else ():
                size = areas.sizes.get(id(pt), {})
                if owed(level, kind, size) and areas.inside.contains(pt):
                    key = parcel_key(level, pt.x, pt.y)
                    cands.append(candidate(row, place_order(kind, name, size), key, key[1] * w - 924, key[2] * h, pt, name,
                                           wide_place(level, kind, size)))
        cands += bay_candidates(areas, level)
        areas.plan.update(place_labels(areas, level, cands))


def new_labels(areas, level, rect, land, lon0, lat0, w, h, have, lakes=(), taken=()):
    """(labels, icons) of the OSM names one record lacks, decided for this parcel alone:
    [(type, flags, x, y, text bytes, offset word)] and [(icon type, x, y)]. have: the texts
    the record carries, lakes: lake_key of its lake labels, taken: label_box of the labels it
    has, each with its code_rank after it or else taken for a place's."""
    key = parcel_key(level, lon0, lat0)
    boxes = [(lon0 + b[0] / UNITS * w, lat0 + b[1] / UNITS * h, lon0 + b[2] / UNITS * w, lat0 + b[3] / UNITS * h,
              None, b[4] if len(b) > 4 else 0) for b in taken]
    cands = parcel_candidates(areas, level, rect, land, lon0, lat0, w, h)
    got = place_labels(areas, level, cands, {key: (set(have), set(lakes), boxes)}).get(key, [])
    return [label for label, _ in got if label is not None], [icon for _, icon in got if icon is not None]


def record_labels(plain):
    """[(type, flags, x, y, offset word or None, text)] of the labels a background record carries, its
    road labels left out; [] where the record or its names section is not in a form this reads."""
    try:
        rec, _fix = parse_whole(split_extra(plain)[0])
    except AssertionError:
        return []
    sec = rec['sections'].get('names')
    got = read_names(sec) if sec is not None else None
    if got is None:
        return []
    return [(*e[:5], e[5].rstrip(b'\0')) for e in got[0] if e[0] != ROAD_LABEL]


def record_icons(plain):
    """[(type, x, y)] of the icon points a background record carries; [] where it is not in a form this reads."""
    try:
        rec, _fix = parse_whole(split_extra(plain)[0])
    except AssertionError:
        return []
    return [(sh['type'], *sh['pts'][0]) for g in subs_of(rec['layers'].get(ICON_LAYER)) if 'raw' not in g for sh in g['shapes']]


def record_sea(plain):
    """The sea polygons of a background record as lists of points, None where it has none, [] where it is not in a form this reads."""
    try:
        rec, _fix = parse_whole(split_extra(plain)[0])
    except AssertionError:
        return []
    g = rec['layers'].get(1)
    if g is None:
        return None
    return [sh['pts'] for sub in subs_of(g) if 'raw' not in sub for sh in sub['shapes']]


def note_labels(areas, plain, level, lon0, lat0, w, h, gone=None):
    """Tell areas the labels this record carries, so that a name given to a parcel beside it
    keeps clear of them whichever of the two is redrawn first. gone(x, y): the labels redraw
    will take out of this record (tombstone_labels), which are left out here too."""
    boxes, texts, lakes = [], set(), set()
    for typ, _flags, x, y, off, text in record_labels(plain):
        if gone is not None and gone(x & X_BITS, y):
            continue
        band = typ & 0xff00 if areas.fmt == QY8 else None
        b = label_box(x, y, text, off, areas.unicode, band_scale(level, band) if band else 1.0, lat0)
        boxes.append((lon0 + b[0] / UNITS * w, lat0 + b[1] / UNITS * h, lon0 + b[2] / UNITS * w,
                      lat0 + b[3] / UNITS * h, text, code_rank(typ & 0xff), band))
        if typ & 0xff == SEA_LABEL:
            areas.seas.setdefault(parcel_key(level, lon0, lat0), []).append((typ, x & X_BITS, y, boxes[-1]))
        texts.add(text)
        if typ & 0xff == LAKE_LABEL:
            lakes.add(lake_key(text))
    key = parcel_key(level, lon0, lat0)
    if boxes:
        areas.had[key] = boxes
    areas.texts[key] = (texts, lakes)


COUNTRY = 0x07                          # layer 11 line class of a country border
# How far the card's country border may lie from OSM's, in metres. Measured on the 2011 card
# along Poland's outline (distances in metres, longitude scaled by the cosine of latitude). Of
# the card's border points within 20 km of OSM's outline (level 1: 47,068, 2: 24,517, 3: 11,970,
# 4: 4,911, 5: 1,724), 95.4, 95.5 and 95.1% lie within 100 m on levels 1 to 3, 94.7% within
# 250 m on level 4 and 95.1% within 500 m on level 5; the share then grows by under 1% up to
# 5 km (the rest are other countries' borders nearby, and Poland's own where the card's line
# is older than OSM's). The tolerance is twice that.
BORDER_TOL = {1: 200, 2: 200, 3: 200, 4: 500, 5: 1000}
M_PER_DEG = 111320                     # metres in a degree of latitude


def buffer_m(g, metres, lat):
    """g (lon/lat) buffered by `metres` the same in every direction at latitude lat: a degree
    of longitude is cos(lat) of a degree of latitude."""
    import math
    from shapely import affinity
    k = math.cos(math.radians(lat))
    return affinity.scale(affinity.scale(g, k, 1, origin=(0, 0)).buffer(metres / M_PER_DEG, 2), 1 / k, 1, origin=(0, 0))


def country_border(layer, outline, rect, lon0, lat0, w, h):
    """Layer 11 with the card's country border replaced by the area's OSM outline, where the
    card draws one: OSM's outline is taken only near the card's border lines (so a maritime
    boundary at sea is not drawn) and the card's lines near OSM's go. (layer, shapes in, out),
    or None where the parcel has no country border or the layer is not in a form this reads."""
    import shapely
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    groups = subs_of(layer)
    if not groups or any('raw' in g for g in groups):
        return None
    card = [sh for g in groups if g['kind'] == LINE for sh in g['shapes'] if sh['type'] & 0xff == COUNTRY]
    if not card:
        return None
    level = next((lv for lv, (pw, ph) in PARCEL.items() if abs(pw - w) < 1e-9 and abs(ph - h) < 1e-9), None)
    if level not in BORDER_TOL:
        return None
    tol, lat = BORDER_TOL[level], lat0 + h / 2
    ours = shapely.clip_by_rect(outline, *rect.bounds)
    if ours.is_empty:
        return None
    if level >= 3:
        ours = ours.simplify(w / UNITS * 0.4)      # as the other shapes of the coarse levels (Areas.tree)
    near_ours = buffer_m(ours, tol, lat)
    card = [sh for sh in card if len(sh['pts']) > 1]
    geo = [LineString(unit_coords(sh['pts'], lon0, lat0, w, h)) for sh in card]
    if not geo:
        return None
    near_card = buffer_m(unary_union(geo), tol, lat)
    new = []
    for sh, g in zip(card, geo):
        if not g.intersects(near_ours):
            new.append(sh); continue        # away from OSM's outline: the card's line as it is
        new += line_shapes(overlay('difference', g, near_ours), sh['type'], lon0, lat0, w, h, 2)
    drawn = line_shapes(overlay('intersection', ours, near_card), card[0]['type'], lon0, lat0, w, h, 2)
    if not drawn:
        return None
    new += drawn
    kinds = {}
    for g in groups:
        kinds.setdefault(g['kind'], []).extend(sh for sh in g['shapes'] if not (g['kind'] == LINE and sh['type'] & 0xff == COUNTRY))
    kinds.setdefault(LINE, []).extend(new)
    subs = [Sub(kind=k, shapes=kinds[k]) for k in sorted(kinds) if kinds[k]]
    if len(subs) > 1:
        subs[0]['more'] = subs[1:]
    return subs[0], len(card), len(drawn)


def tombstone_labels(sec, gone, pick=None):
    """The names section with the card's place, water and POI labels for which gone(x, y)
    holds (or pick(type, x, y), when given) turned into road labels nobody points at, entry for entry and byte for byte the
    same length: the road labels after them are addressed by offset, so nothing may move.
    (section, how many) or (None, 0) when the section is not in a form this reads."""
    got = read_names(sec)
    if got is None:
        return None, 0
    ents = got[0]
    road_flags = next((e[1] for e in ents if e[0] == ROAD_LABEL), 0x2000) & ~0x4000
    out = bytearray(sec)
    p, n = 24, 0
    for typ, flags, x, y, off, text in ents:
        size = 10 + (2 if flags & 0x4000 else 0) + len(text)
        if typ != ROAD_LABEL and (pick(typ, x & X_BITS, y) if pick else gone(x & X_BITS, y)):
            out[p:p + size] = struct.pack('>HHHHH', ROAD_LABEL, road_flags, 0, 0, size - 10) + bytes(size - 10)
            n += 1
        p += size
    return bytes(out), n


def with_icons(layer, icons, level, drop, inside):
    """Layer 25 with icon points [(type, x, y)] added, after the card's own of ICONS are
    dropped where drop is set and inside(x, y) holds. None when the layer is not in a form
    this reads. The plain points stay sorted by class, ahead of the indexed ones."""
    groups = subs_of(layer)
    if any('raw' in g or g['kind'] != 0 for g in groups):
        return None
    shapes = [sh for g in groups for sh in g['shapes']]
    plain = [sh for sh in shapes if 'idx' not in sh
             and not (drop and sh['type'] & 0xff in ICONS and inside(*sh['pts'][0]))]
    plain += [Shape(type=typ, ref=0xffff, pts=[(x, y)]) for typ, x, y in icons]
    plain.sort(key=lambda sh: (sh['type'] & 0xff, sh['pts']))
    shapes = plain + [sh for sh in shapes if 'idx' in sh]
    return Sub(kind=0, shapes=shapes)


SECTIONS = dict(names=(11, 12), s13=(13, 14), points=(15, 16), s17=(17, 18))


def parse_whole(plain) -> tuple[Record, tuple[int, int] | None]:
    """clarion_bg.parse_record, with the record's last side section running to the record's
    end. A section longer than 0xffff units keeps only the low 16 bits of its length in the
    header (19 coarse records of the 2011 card: a name section of 80 KiB reads 0x0f0b); the
    stored word is returned to be written back."""
    import clarion_bg
    rec = clarion_bg.parse_record(plain)
    w = rec['hdr']
    last = max(((w[oi], name) for name, (oi, li) in SECTIONS.items() if name in rec['sections']), default=None)
    fix = None
    if last and 4 * last[0] + len(rec['sections'][last[1]]) < len(plain):
        rec['sections'][last[1]] = plain[4 * last[0]:]
        fix = (SECTIONS[last[1]][1], w[SECTIONS[last[1]][1]])
    return rec, fix


def build_whole(rec: Record, fix) -> bytes:
    import clarion_bg
    if fix is None:
        return clarion_bg.build_record(rec)
    li, word = fix
    name = next(n for n, (_, l) in SECTIONS.items() if l == li)
    short = rec.copy()
    short['sections'] = dict(rec['sections'], **{name: b''})
    b = bytearray(clarion_bg.build_record(short))
    # build_record wrote the section as empty at the record's end; put its bytes and stored length back
    oi = SECTIONS[name][0]
    struct.pack_into('>HH', b, 2 * oi, len(b) // 4, word)
    b += rec['sections'][name]
    return bytes(b)


def redraw(areas, plain, level, lon0, lat0, w, h, st, drawn=None, draw_only=False):
    """A background record with the themes' classes redrawn, or None to leave it as it is.
    draw_only: return what the record's shapes come to at full detail, (layers, shapes in,
    shapes out, overlays failed, the country border), or None where the record stays; it is the
    costly part, reads nothing an earlier record left, and can be given back as `drawn`
    (apply_file works it out for many records at once)."""
    import clarion_bg
    import shapely
    from shapely.geometry import box, Polygon, LineString
    from shapely.ops import unary_union
    if areas.levels and level not in areas.levels:
        return None
    specs = [s for s in areas.specs if level in s[5]]
    if not specs and 'names' not in areas.themes:
        return None
    rect = box(lon0, lat0, lon0 + w, lat0 + h)
    key = parcel_key(level, lon0, lat0)
    # a bay's name may lie off the boundary: such a record gets its names and nothing else
    names_only = 'names' in areas.themes and areas.plan is not None and bool(areas.plan.get(key) or areas.stone.get(key))
    offshore = False
    if areas.inside.contains(rect):
        land, whole = rect, True
    else:
        land, whole = (areas.land(rect) if areas.inside.intersects(rect) else Polygon()), False
        if land.is_empty or land.area < 1e-4 * rect.area:
            if not names_only:
                st['outside'] += 1
                return None
            land, offshore, specs = Polygon(), True, []
    whole_plain = plain
    plain, extra = split_extra(plain)
    try:
        rec, fix = parse_whole(plain)
        if build_whole(rec, fix) != plain:
            raise AssertionError('the record does not rebuild byte for byte')
    except AssertionError:
        st['kept_odd'] += 1
        return None
    if 0 < rec['nlayers'] <= max([s[1] for s in specs] + [0]):
        st['kept_odd'] += 1
        return None
    by_layer = {}
    for s in specs:
        by_layer.setdefault(s[1], []).append(s)
    if any('raw' in rec['layers'][li] for li in by_layer if li in rec['layers']):
        st['kept_odd'] += 1
        return None
    def draw(scales):
        """The layers with each theme's smallest shapes left out by its factor in scales."""
        layers = dict(rec['layers'])
        nin = nout = 0
        by_theme = {}
        for li, lspecs in by_layer.items():
            old = rec['layers'].get(li)
            groups = {POLY: [], LINE: []}
            for g in subs_of(old):
                if g['kind'] not in groups:
                    groups[g['kind']] = []
                groups[g['kind']] += g['shapes']
            ours = {(s[2], s[3]) for s in lspecs}
            for kind in (POLY, LINE):
                kept = []
                for sh in groups[kind]:
                    if (kind, sh['type'] & 0xff) not in ours:
                        kept.append(sh); continue
                    nin += 1
                    if whole:
                        continue
                    # the boundary crosses this parcel: the card's shape stays outside it
                    co = unit_coords(sh['pts'], lon0, lat0, w, h)
                    if level == 6 and len(co) > 1 and not land.intersects(valid(Polygon(co)) if kind == POLY and len(co) >= 4 else LineString(co)):
                        # the one record of all Europe: a shape clear of the boundary stays as it is
                        kept.append(sh); continue
                    if kind == POLY:
                        if len(co) < 4:
                            continue
                        rest = overlay('difference', valid(Polygon(co)), land)
                        kept += poly_shapes(rest, sh['type'], lon0, lat0, w, h, 4)
                    else:
                        rest = overlay('difference', LineString(co), land)
                        kept += line_shapes(rest, sh['type'], lon0, lat0, w, h, 2)
                groups[kind] = kept
            taken = None
            for n, (theme, _, kind, cls, kinds, _) in enumerate(lspecs):
                typ = areas.prefix[level] | cls
                scale = 1.0 if theme == 'sites' and areas.sites_stay else scales.get(theme, 1.0)
                if kind == POLY:
                    near = [p for k in kinds for p in areas.near(k, level, rect)]
                    if not near:
                        continue
                    g = covered(areas, near)
                    if kinds[0] in CLOSE_UNITS and (level >= 3 or kinds[0] in CLOSE_DEG):
                        dist = max(CLOSE_UNITS[kinds[0]] * w / UNITS, CLOSE_DEG.get(kinds[0], 0))
                        g = g.buffer(dist, 2).buffer(-dist, 2)
                    g = only_polygons(overlay('intersection', g, land))
                    if taken is not None:
                        g = only_polygons(overlay('difference', g, taken))   # an overlap is drawn once, as the first class
                    if any(s[2] == POLY for s in lspecs[n + 1:]):       # a slow union on coarse parcels, only if read
                        taken = g if taken is None else unary_union([taken, g])
                    floor = areas.min_area[level] * AREA_FACTOR.get(kinds[0], 1) * scale
                    new = poly_shapes(g, typ, lon0, lat0, w, h, floor, 2 * floor)
                else:
                    near = [p for k in kinds if level in LINE_LEVELS.get(k, (1, 2, 3, 4, 5, 6))
                            for p in areas.near(k, level, rect)]
                    if not near:
                        continue
                    g = overlay('intersection', unary_union(near), land)
                    if areas.border and kinds[0] in ADMIN_KINDS:
                        # a region's outer edge is the country's own outline, at sea too (territorial
                        # waters): the card draws that as its country border, or not at all
                        g = overlay('difference', g, shapely.clip_by_rect(areas.outline, *rect.bounds).buffer(2 * w / UNITS, 2))
                    if level >= 4:
                        # OSM cuts a river or a border into many ways; joined, a piece is long
                        # enough to stay where it is drawn at all on a coarse parcel
                        from shapely.ops import linemerge
                        parts = list(lines(g))
                        if len(parts) > 1:
                            g = linemerge(cast(Any, parts))
                    new = line_shapes(g, typ, lon0, lat0, w, h, MIN_LINE * scale)
                new.sort(key=lambda s: s['pts'])
                groups[kind] += new
                nout += len(new)
                by_theme[theme] = by_theme.get(theme, 0) + len(new)
            subs = [Sub(kind=k, shapes=groups[k]) for k in sorted(groups) if groups[k]]   # lines, then polygons
            if not subs:
                layers.pop(li, None)
            else:
                if len(subs) > 1:
                    subs[0]['more'] = subs[1:]
                layers[li] = subs[0]
        return layers, nin, nout, by_theme

    def border_of(layers):
        if areas.border and 'borders' in areas.themes and 11 in layers and not offshore:
            return country_border(layers[11], areas.outline, rect, lon0, lat0, w, h)
        return None

    if draw_only:
        before = Failures.count
        layers, nin, nout, by_theme = draw({})
        got11 = border_of(layers)       # no label placed before changes it
        return layers, nin, nout, Failures.count - before, got11, by_theme
    stoned = 0
    if 'names' in areas.themes and fix is None and level >= 3 and rec['sections'].get('names'):
        # the card's own names on the coarse levels go inside the boundary; OSM's take their place.
        # The coarse step leaves them out of the records it gives roads (lev_add_roads.py
        # --drop-names); what is left here (a record with a road label or sub-table and no road of
        # ours) is turned into road labels nobody points at, so no offset moves
        from shapely.geometry import Point
        sec2, stoned = tombstone_labels(rec['sections']['names'], lambda x, y: whole or land.contains(
            Point(lon0 + x / UNITS * w, lat0 + y / UNITS * h)))
        if stoned and sec2 is not None:
            rec = rec.copy()
            rec['sections'] = {**rec['sections'], 'names': sec2}
    sea_gone = areas.stone.get(key)
    if sea_gone and 'names' in areas.themes and fix is None and rec['sections'].get('names'):
        # the sea's name gives its place to a bay's
        sec2, n = tombstone_labels(rec['sections']['names'], None, lambda typ, x, y: (typ, x, y) in sea_gone)
        if n and sec2 is not None:
            rec = rec.copy()
            rec['sections'] = {**rec['sections'], 'names': sec2}
            stoned += n
    scales, names = {}, None
    placed, nplaced = None, 0
    while True:
        names_added = icons_added = 0
        if drawn is not None and not scales:
            layers, nin, nout, failed, got11, by_theme = drawn
            Failures.count += failed
        else:
            layers, nin, nout, by_theme = draw(scales)
            got11 = border_of(layers)
        new_rec = rec.copy()
        new_rec['layers'] = layers
        bordered = False
        if got11 is not None:
            layers = dict(layers)
            layers[11] = got11[0]
            new_rec['layers'] = layers
            nin += got11[1]; nout += got11[2]; bordered = True
        if 'names' in areas.themes and fix is None:
            sec = rec['sections'].get('names')
            got = read_names(sec) if sec is not None else ([], 0, None)
            if got is None:
                st['names_odd'] += not scales
            else:
                if names is None:
                    # decided once: a thinning retry redraws the shapes and keeps the names
                    if areas.plan is not None:
                        planned = areas.plan.get(key, ())
                        names = [l for l, _ in planned if l is not None], [i for _, i in planned if i is not None]
                    else:
                        have = {e[5].rstrip(b'\0') for e in got[0] if e[0] != ROAD_LABEL}
                        lakes = {lake_key(e[5].rstrip(b'\0')) for e in got[0] if e[0] != ROAD_LABEL and e[0] & 0xff == LAKE_LABEL}
                        taken = [(*label_box(e[2], e[3], e[5].rstrip(b'\0'), e[4], areas.unicode), code_rank(e[0] & 0xff))
                                 for e in got[0] if e[0] != ROAD_LABEL]
                        placed = areas.placed.setdefault(key, [])
                        nplaced = len(placed)
                        names = new_labels(areas, level, rect, land, lon0, lat0, w, h, have, lakes, taken)
                labels, icons = names
                added = add_names(sec, labels) if labels else None
                if added is not None:
                    new_rec['sections'] = {**rec['sections'], 'names': added}
                    names_added = len(labels)
                # the card's own icons inside the boundary go with its labels: the roads step (levels
                # 1 and 2, rd_build.py --drop-names) and the coarse step (3 to 5, lev_add_roads.py
                # --drop-names) left those labels out, or they were stoned. An icon at a label the
                # record still has stays: the card's beside a label outside the area, or one an
                # earlier pass gave an OSM name, so a second pass changes nothing
                drop = not offshore
                named = {(e[2] & X_BITS, e[3]) for e in got[0] if e[0] != ROAD_LABEL}
                if icons or (drop and ICON_LAYER in layers):
                    from shapely.geometry import Point
                    got25 = with_icons(layers.get(ICON_LAYER), icons, level, drop, lambda x, y: (x, y) not in named and (
                        whole or land.contains(Point(lon0 + x / UNITS * w, lat0 + y / UNITS * h))))
                    if got25 is None or 0 < rec['nlayers'] <= ICON_LAYER:
                        st['icons_odd'] += not scales
                    else:
                        layers = dict(layers)
                        if got25['shapes']:
                            layers[ICON_LAYER] = got25
                        else:
                            layers.pop(ICON_LAYER, None)
                        new_rec['layers'] = layers
                        icons_added = len(icons)
        if not new_rec['nlayers'] and layers:
            new_rec['nlayers'] = NLAYERS       # a parcel of bare land: the record had no layer table
        new = build_whole(new_rec, fix)
        # a record the card already has above the limit may stay as large as it was
        if len(new) <= max(areas.max_plain.get(level, MAX_PLAIN), len(plain)):
            break
        # the country border is not thinned, nor a site kind where the format keeps them
        theme = next((t for t in THIN_ORDER if by_theme.get(t) and scales.get(t, 1.0) <= 1e6
                      and not (t == 'sites' and areas.sites_stay)), None)
        if theme is None:
            # nothing of ours is left to thin and what must stay is still too much: the card's
            # record stays, its country border included, and the names meant for it are free again
            if placed is not None:
                del placed[nplaced:]
            st['kept_big'] += 1
            return None
        scales[theme] = scales.get(theme, 1.0) * 2; st['thinned'] += 1
    st['border'] += bordered               # once a record, not once a thinning retry
    st['names_added'] += names_added
    st['names_dropped'] += stoned
    st['icons_added'] += icons_added
    st['redrawn' if whole else 'offshore' if offshore else 'mixed'] += 1
    st['shapes_in'] += nin; st['shapes_out'] += nout
    new = join_extra(new, extra)
    return None if new == whole_plain else new


def new_stats():
    return dict(records=0, redrawn=0, mixed=0, offshore=0, outside=0, kept_odd=0, kept_big=0, thinned=0, shapes_in=0, shapes_out=0,
                names_added=0, names_odd=0, icons_added=0, icons_odd=0, names_dropped=0, border=0)


def tile_parcels(t, fmt):
    """(level, parcel_geo, plain record, store) of every level-1 and level-2 background record
    of a tile read by clarion_tile.read_tile; store(new plain) puts another in its place."""
    import clarion_bg
    for L in t['sections'][0]['levels']:
        level = L['level']
        if level not in (1, 2):
            continue
        for D in L['dirs']:
            for row, s in D['slots'].items():
                per = 4 if s.get('ext') else 2
                body = bytearray(s['body'])
                for r in s['recs']:
                    if r.get('sub') or r['k'] % per != per - 1 or not fmt.is_zlib(r['raw']):
                        continue
                    plain = fmt.inflate(r['raw'])
                    if struct.unpack_from('>H', plain, 4)[0] not in BG_W2:
                        continue

                    def store(new, r=r, body=body):
                        r['raw'] = fmt.deflate(new); r['words'] = len(new) // 2
                        struct.pack_into('>II', body, 8 * r['k'], len(r['raw']) // 2, r['words'])
                    yield level, clarion_bg.parcel_geo(level, D['y'], (D['x'] + fmt.x_base) & 0xffff, row, r['k'] // per), plain, store
                s['body'] = bytes(body)


def lev_parcels(lev, fmt, level6=False):
    """The same of levels 3, 4 and 5 of LEV3456R.DAT read by lev_file.read. Levels 3 and 4 pair
    a road record with a background record per parcel; a level-5 directory has one record per
    parcel (pairs == cols), 8 degrees wide, read as a background record like the others (2011
    card: layers 0 built-up land, 1, 7 lakes, 8 rivers, 9 canals, 11 borders, 25 town points).
    The format says, per level, what a directory's x is stored less and which third word a
    background record has. level6: the one raw record of level 6 too, its parcel the
    directory's box."""
    import clarion_bg
    import lev_file
    for sec in lev['sections']:
        if sec['id'] != 1:
            continue
        for L in sec['levels']:
            level = L['level']
            if level not in (3, 4, 5) and not (level == 6 and level6):
                continue
            words, base = fmt.coarse_bg[level], fmt.coarse_x_base[level]
            for D in L['dirs']:
                step = D['pairs'] // D['cols']
                assert (level, step) in ((3, 2), (4, 2), (5, 1), (6, 1)), 'level %d directory with %d records a parcel' % (level, step)
                for row, recs in enumerate(D['rows']):
                    for k, r in enumerate(recs or []):
                        if r is None or k % step != step - 1:
                            continue
                        if level == 6:
                            y1, y0, x0, x1 = D['box']
                            geo = (clarion_bg.mesh_to_lon((x0 + base) & 0xffff), clarion_bg.mesh_to_lat(y0),
                                   float((x1 - x0) & 0xffff), (y1 - y0) / 1.5)
                            plain, make = b''.join(r.get('raw', ())), lev_file.rawrec
                        else:
                            geo = clarion_bg.parcel_geo(level, D['y'], (D['x'] + base) & 0xffff, row, k // step)
                            plain, make = r.get('plain', b''), lev_file.zrec
                        if len(plain) < 44 or struct.unpack_from('>H', plain, 4)[0] not in words:
                            continue

                        def store(new, recs=recs, k=k, make=make):
                            recs[k] = make(new + b'\0' * (len(new) % 2))
                        yield level, geo, plain, store


def read_file(d, lev, fmt, level6=False):
    """(its background records, what writes the file with what they stored)."""
    if lev:
        import lev_file
        coarse = lev_file.read(d)
        return lev_parcels(coarse, fmt, level6), lambda: lev_file.write(coarse)
    import clarion_tile
    tile = clarion_tile.read_tile(d)
    return tile_parcels(tile, fmt), lambda: clarion_tile.write_tile(tile)


def note_file(areas, d, fmt, lev=False):
    """note_labels of every background record of a tile or of LEV3456R.DAT, and for plan_labels
    the names each record inside the boundary could carry."""
    from shapely.geometry import box, Point
    parcels, _write = read_file(d, lev, fmt)
    for level, geo, plain, _store in parcels:
        lon0, lat0, w, h = geo
        rect = box(lon0, lat0, lon0 + w, lat0 + h)
        land = None
        if not (areas.levels and level not in areas.levels):
            if areas.inside.contains(rect):
                land = rect
            elif areas.inside.intersects(rect):
                land = areas.land(rect)
                if land.is_empty or land.area < 1e-4 * rect.area:      # redraw leaves such a record as it is
                    land = None
        gone = None
        if land is not None and level >= 3:
            # redraw takes the card's own names inside the boundary out of a coarse record
            gone = lambda x, y, land=land: land is rect or land.contains(Point(lon0 + x / UNITS * w, lat0 + y / UNITS * h))
        note_labels(areas, plain, level, *geo, gone)
        if 'bay' in areas.named and label_row('bay', level) and not (areas.levels and level not in areas.levels) and areas.named_near(
                'bay', rect.buffer(0.15 * w)):       # further than a name moves and keeps off land
            note_shore(areas, plain, level, *geo)
        if land is not None:
            areas.cands.setdefault(level, []).extend(parcel_candidates(areas, level, rect, land, *geo, places=False))


_AHEAD = None     # (areas, parcels) of the file in hand, for the processes drawn_ahead forks


def _draw(i):
    assert _AHEAD is not None
    areas, parcels = _AHEAD
    level, (lon0, lat0, w, h), plain = parcels[i]
    return redraw(areas, plain, level, lon0, lat0, w, h, new_stats(), draw_only=True)


def drawn_ahead(areas, parcels, jobs):
    """redraw's draw_only result of each record, in order. The shapes of a record depend on no
    other record, so `jobs` processes work them out side by side; the names, which keep clear
    of the ones placed before, stay with the caller, in order."""
    import sys
    if len(parcels) < 2 or sys.platform == 'win32':
        return (None for _ in parcels)
    import concurrent.futures
    import gc
    import multiprocessing
    global _AHEAD
    _AHEAD = (areas, parcels)
    gc.freeze()          # a collection in a forked process would copy every page the shapes' lists are on
    # an executor, not multiprocessing.Pool: when a process dies (killed for the memory it took)
    # the next result raises BrokenProcessPool and the step stops; a Pool would wait for ever
    pool = concurrent.futures.ProcessPoolExecutor(jobs, mp_context=multiprocessing.get_context('fork'))
    def results():
        global _AHEAD
        try:
            # a tile's records are many and quick; a few coarse ones take a minute each, so they go singly
            yield from pool.map(_draw, range(len(parcels)), chunksize=1 if getattr(areas, 'coarse_only', False) else 16)
        finally:
            pool.shutdown(wait=False, cancel_futures=True); _AHEAD = None
            gc.unfreeze()
    return results()


def apply_file(areas, d, fmt, lev=False, jobs=1):
    """(the file's bytes with its background records redrawn, the stats). A file none of whose
    records changes comes back as the same bytes. st['levels'] counts the records read per level."""
    level6 = lev and areas.level6 and (areas.levels is None or 6 in areas.levels)
    parcels, write = read_file(d, lev, fmt, level6)
    # the records read once more for the processes that draw ahead: `parcels` writes back as it goes
    ahead = [rec[:3] for rec in read_file(d, lev, fmt, level6)[0]] if jobs > 1 else []
    if ahead:
        areas.coarsen({rec[0] for rec in ahead})
    st, changed, seen = new_stats(), 0, {}
    for (level, geo, plain, store), drawn in zip(parcels, drawn_ahead(areas, ahead, jobs) if ahead else iter(lambda: None, 0)):
        st['records'] += 1
        seen[level] = seen.get(level, 0) + 1
        if level == 6 and (abs(geo[2] - PARCEL[6][0]) > 1e-9 or abs(geo[3] - PARCEL[6][1]) > 1e-9):
            raise SystemExit('level 6 is %g by %g degrees, not the %g by %g its floors are set for (L6_AREA, L6_RIVER); '
                             'leave --level6 out' % (*geo[2:], *PARCEL[6]))
        new = redraw(areas, plain, level, *geo, st, drawn)
        if new is not None:
            store(new)
            changed += 1
    if lev:
        check_levels(areas, seen, level6)
    return (write() if changed else d), st


def check_levels(areas, seen, level6):
    """Stop when a coarse level that was asked for gave no background record: its directory
    or its records are in a form this does not read, and the level would stay as it was."""
    want = {3, 4, 5} | ({6} if level6 else set())
    if areas.levels:
        want &= set(areas.levels)
    missing = sorted(want - set(seen))
    if missing:
        raise SystemExit('no background record read on level %s of the coarse file (read: %s); nothing is written'
                         % (', '.join(map(str, missing)), ', '.join('level %d %d' % kv for kv in sorted(seen.items())) or 'none'))


def apply_tile(areas, d, fmt):
    return apply_file(areas, d, fmt)


def apply_lev(areas, d, fmt, jobs=1):
    return apply_file(areas, d, fmt, True, jobs)


def main(argv):
    if argv[:1] == ['extract']:
        return extract(argv[1:])
    if argv[:1] == ['merge']:
        return merge(argv[1:])
    if argv[:1] != ['apply']:
        sys.exit(__doc__)
    import clarion_profile
    argv = argv[1:]
    P = clarion_profile.take_arg(argv)
    themes = THEMES
    jobs = os.cpu_count() or 1
    if '--jobs' in argv:
        i = argv.index('--jobs'); jobs = int(argv[i + 1]); del argv[i:i + 2]
    levels = None
    if '--themes' in argv:
        i = argv.index('--themes'); themes = tuple(argv[i + 1].split(',')); del argv[i:i + 2]
    if '--levels' in argv:
        i = argv.index('--levels'); levels = {int(v) for v in argv[i + 1].split(',')}; del argv[i:i + 2]
    level6 = '--level6' in argv
    if level6: argv.remove('--level6')
    detail = 'full'
    if '--coarse-detail' in argv:
        i = argv.index('--coarse-detail'); detail = ''.join(argv[i + 1:i + 2]); del argv[i:i + 2]
        if detail not in ('full', 'light'):
            raise SystemExit('--coarse-detail is full or light, not %r' % detail)
    no_woods = []
    while '--no-woods' in argv:
        i = argv.index('--no-woods'); no_woods.append(argv[i + 1]); del argv[i:i + 2]
    if no_woods and detail != 'light':
        raise SystemExit('--no-woods goes with --coarse-detail light')
    border = '--border' in argv
    if border: argv.remove('--border')
    bays = None
    if '--bays' in argv:
        i = argv.index('--bays'); bays = argv[i + 1]; del argv[i:i + 2]
        if bays != 'all':
            raise SystemExit('--bays takes all: every named bay on levels 1 and 2')
    if set(themes) - set(THEMES):
        raise SystemExit('themes are %s' % ', '.join(THEMES))
    if len(argv) < 3 or len(argv) % 2 != 1:
        sys.exit(__doc__)
    is_lev = lambda path: os.path.basename(path).upper().startswith('LEV')
    drawn = set()
    for src in argv[1::2]:
        drawn |= ({3, 4, 5} | ({6} if level6 else set())) if is_lev(src) else {1, 2}
    areas = Areas(argv[0], themes, drawn if levels is None else drawn & levels)
    areas.levels = levels
    areas.level6 = level6
    areas.light = detail == 'light'
    if 'all' in no_woods:
        areas.no_woods = True
    elif no_woods:
        from shapely import wkb
        from shapely.ops import unary_union
        shapes = []
        for name in no_woods:
            with open(name, 'rb') as f:
                shapes.append(wkb.loads(f.read()))
        areas.no_woods = unary_union(shapes)
    areas.coarse_only = all(map(is_lev, argv[1::2]))
    areas.border = border
    areas.bays = bays
    areas.prefix = {**PREFIX, **FORMAT_PREFIX.get(P.fmt.name, {})}
    areas.min_area = {**MIN_AREA, **FORMAT_MIN_AREA.get(P.fmt.name, {})}
    areas.specs = format_specs(areas.specs, P.fmt.name)
    areas.max_plain = FORMAT_MAX_PLAIN.get(P.fmt.name, {})
    areas.sites_stay = P.fmt.name in FORMAT_SITES_STAY
    areas.unicode = P.fmt.codec == 'utf-8'
    areas.fmt = P.fmt.name
    if 'names' in areas.themes:
        # every file's own labels and candidates first: a level's names are decided together,
        # across parcel and file edges, before any record is redrawn
        for src in argv[1::2]:
            with open(src, 'rb') as f:
                note_file(areas, f.read(), P.fmt, is_lev(src))
        plan_labels(areas)
        areas.forget_names()
    for src, dest in zip(argv[1::2], argv[2::2]):
        Failures.count = 0
        with open(src, 'rb') as f:
            d = f.read()
        b, st = apply_lev(areas, d, P.fmt, jobs) if is_lev(src) else apply_file(areas, d, P.fmt, False, jobs)
        with open(dest + '.tmp', 'wb') as f:
            f.write(b)
        os.replace(dest + '.tmp', dest)
        st['overlay_failed'] = Failures.count
        print('%s: %s, %d -> %d bytes' % (os.path.basename(src), ', '.join('%s %d' % kv for kv in st.items()),
                                          len(d), len(b)), flush=True)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
