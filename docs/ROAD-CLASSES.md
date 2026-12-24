# Road classes and widths

The renderer takes a road's drawn width, colour and casing from one number: the class, in the
top nibble of shape word 2. The layer of the geometry unit and the style word follow from it
too. Get it wrong and every road draws as a 1 px line. Measured on factory tiles of the 2014
and 2017 databases, which differ in six header-string bytes, so one holds for both.

## Where the class sits

A level-1 road shape, inside record kind 0x00fa, the even pair of a level-1 background
directory:

| word | contents |
|---|---|
| 0 | length in words, itself included |
| 1 | `0x8000 \| point count` |
| 2 | `class << 12`, low 12 bits zero |
| 3, 5, 6 | `0x0004`, `0x8004`, `0x0000` at level 1; all three zero at level 2 |
| 4 | name entry offset in words, `0xffff` for none |
| 7, 8 | chain start point, `x` and `0x2800 \| y` |
| 9, 10, 11 | style word `0x101e`, `0x0100`, link id |
| 12, 13 | first point of the first link |

Words 9 to 11 repeat per link of the chain. Coordinates live in words 7, 8, 12, 13 and up,
nowhere near word 2, and that independence is measured: a rebuild changing only class, layer
and style compared all 209,295 level-1 shapes of four tiles point by point, maximum delta 0.

## Which layer a class belongs to

Shapes are grouped by layer in the geometry unit and each layer gets one (offset, count) pair,
the offset in dwords from the unit start. Level 1 has a count word, twelve pairs and a pad
word, so shapes start at dword 13; levels 2, 3 and 4 have eleven pairs and no count word, so
dword 11. A group of an odd word count is followed by a pad word: over one 2014 tile's
multi-layer level-1 records, 1,158 odd groups are and 993 even ones are not.

Layer and class pairs read off that tile, 9,000 level-1 records and all 2,127 level-2 records:

```
level 1   layer 0 class c     764    ferries
          layer 4 class 9    2835
          layer 5 class 8  129388
          layer 6 class 3       2
          layer 6 class 4      77    all 77 carry a route number
          layer 6 class 5    1982    all 1982 carry a route number
level 2   layer 0 class a       1
          layer 6 class 3     269
          layer 6 class 4    4290
          layer 6 class 5    6511
          layer 6 class 7    7541    the largest group; names, mostly no route number
          layer 7 class 1      16
          layer 7 class 2       4
```

Layer 7 takes classes 1-2, layer 6 takes 3-7, layer 5 class 8, layer 4 class 9, layer 0 ferries.

## The highway mapping

`tools/fa_encode.py` `CLASSES`. A road has one class on levels 2 to 5; `lev_roads.road_class`
reads the level-2 column for level 3:

| OSM `highway` | L1 layer | L1 class | class on levels 2 to 5 |
|---|---|---|---|
| `motorway`, `motorway_link` | 7 | 1 | 1 |
| `trunk`, `trunk_link` | 6 | 3 | 3 |
| `primary`, `primary_link` | 6 | 4 | 4 |
| `secondary`, `secondary_link` | 6 | 5 | 5 |
| `secondary`, `secondary_link` with no `ref` | 6 | 6 | 6 |
| `tertiary`, `tertiary_link` | 6 | 7 | 7, levels 2 and 3 only |
| `unclassified`, `residential`, `living_street` | 5 | 8 | 7, level 2 only |
| `service`, `track` | 4 | 9 | 7, never used |
| `ferry` | 0 | 10 | 10 |
| anything else | 5 | 8 | 7 |

Level 3 had its own numbers once, one higher for trunk and primary roads. The factory has
none: of the level-4 shapes of the QY8 coarse file whose middle point lies on a level-3 shape
between 55 and 58 N, 9 and 16 E, class 3 is class 3 there on 798 of 1,131 and class 4 on 9,
class 4 is 4 on 1,363 of 2,109 and 5 on 54, class 6 is 6 on 5,101 of 6,077, and a ferry is
class 10 on 230 of 230. The rest are mostly classes 6 and 7, the nearest point of a crossing
road. Level 3 holds 18,348 ferry shapes in layer 0 and classes 0 to 2 in layer 7.

A ramp does not keep the class in this table. The factory has link code 3, the slip road, on
classes 6 to 9 only: 0 of 49,962 class 0-2 links carry it on QY7 B58R050R and QY8 B48R060R.
`rd_build.ramp_kinds` sorts the `*_link` ways, and `fa_encode.RAMPS` gives each kind its class:

| kind | what it is | class | code | levels |
|---|---|---|---|---|
| slip on level 4 | a `motorway_link`, or a one-way `*_link` on a connector of 120 m or more, that level 4 carries | 6 | 3 | as its road |
| slip below it | the same, where level 4 leaves it out | 7 | 3 | 1 and 2 |
| connector | a `motorway_link` whose connector touches motorways only, of more than one `ref` | 2 | 2 | as its road |
| loop | the same with one `ref`: off the motorway and back on, a lay-by or a service area | 2 | 6 | 1 only |

A factory class-6 slip is on level 4 (937 of 937 on QY7, 21,367 of 21,412 on QY8) and a class-7 slip
never is (35,011 of 35,011). Found by shape, a one-way arm at a node where a motorway goes through
that ends on a lower road, the factory's slips are class 6 or 7 with code 3 on 582 of 603 (QY7
Finland), 9,328 of 9,588 (QY7 Germany) and 9,327 of 9,552 (QY8 Germany). Code 6 has no upper
link (202 of 202, 11,206 of 11,209). A short or two-way `trunk_link` and the like keeps its
road's class with code 0.

A one-way local street does not keep class 8. No class-8 link of the factory cards is one-way:
0 of 4,991,469 point-to-point steps on QY8 B50R058R, where 55,335 of 306,627 class-9 steps are,
and 0 of 10.5 million link ends on the Nordic QY7 tiles. In Helsinki the factory has 49 of 69
one-way OSM streets as class 9, and 36 of 305 two-way ones. `rd_build.street_kinds` gives a
one-way `unclassified`, `residential` or `living_street` way the kind `oneway9`, class 9 in
layer 4 on level 1, unless level 2 carries it. Its speed stays the street's.

A roundabout does not keep its road's class either. The factory has link code 7 on classes 6, 7
and 9: 0 of 4,485 ring links on QY7 B58R050R and 0 of 148,880 on QY8 B40R060R are class 3, 4, 5
or 8. `rd_build.ring_kinds` gives every ring one kind, from the levels that carry it:

| kind | where the ring is | level-1 class | level-2 class | level-4 and 5 class |
|---|---|---|---|---|
| `ring6` | on level 4 | 6 | 6 | 6 |
| `ring7` | on level 2, not on level 4 | 7 | 7 | n/a |
| `ring9` | on level 1 only | 9 | n/a | n/a |

Measured on rings joined from their code-7 links, five QY7 tiles (B58R050R, B58R058R, B60R050R,
B58R048R, B48R060R) and four QY8 tiles of the 2017 card (B58R050R, B48R060R, B40R060R, B50R068R),
82,244 rings off the tile edges. All the links of a ring have one class on 82,244 of 82,244. The
class is the level's on every tile at 99.65% or better: 874 of 874 on QY7 B58R050R, 21,645 of
21,721 on QY8 B48R060R, where 76 class-6 rings are on level 2 only. The other misses are 22
class-2 and 5 class-12 rings in Germany and Finland on QY7. The two formats have the same rule.
Levels 4 and 5 of the whole coarse file agree: every ring link is class 6 on QY8 (102,167 at
level 4, 9,255 at level 5) and 84,413 of 84,555 on QY7.

Which levels carry a ring follows from its roads. A ring is on level 4 where a level-4 road comes
in at two or more of its nodes, and the same at level 2: 99.9% or better on every tile at both
levels, so a ring is never the end of a level's road and never a gap in one. A ring with
residential streets (class 8) on every side is class 9, level 1 only. The writer keeps the levels
a ring had and reads the kind off them, with two additions from that count: a ring of minor ways
goes on level 2 when level-2 roads come in at two of its nodes, and a ring whose ways disagree
about level 4 or 5 goes on the level whole or not at all (`fa_encode.RING_LEVELS`). No factory
ring is half on a level.

Against the 2014 map the class is the factory's on 651 of 836 Finnish roundabouts that both maps
have (77.9%; 22.2% with the road's class). Every miss is a ring the two maps put on different
levels, mostly an OSM `tertiary` the factory has as a class-8 street (77) and an OSM `primary`
the factory keeps off level 4 (74).

A road that reaches level 2 has the same class at level 1: on the factory tile B30R070R each of the
36,326 level-2 links steps onto a level-1 link of its own class, the level-1 shape of a link has the
graph's class (ids pair per class), and classes 8 and 9 hold level-1-only roads. The level-2 layer is 7 for classes 1 and 2, otherwise 6, and levels 3 to 5 follow it.
Only motorway, trunk and primary reach level 4 by default, and `tertiary` is the lowest value
that reaches level 3 at all: `lev_roads.py` drops unclassified and below whatever class
the table gives them. `service` is excluded from level 2 by `clarion_profile.L2CLASSES_WIDE`, so its 7
there never fires. Class follows the road's standard, not its route prefix, since in the 2014
data every layer-6 class-4 and class-5 level-1 shape carries a route number and nothing
numbered sits below class 5. The third column of `fa_encode.CLASSES` holds the old level-3
numbers; nothing reads it.

## Numbered and unnumbered

Classes 3 to 5 are numbered roads. Every level-4 link of them carries a route number on the
factory cards, 260,899 of 260,899 on QY8 and 210,300 of 210,300 on QY7, while class 6 is mostly
unnumbered: 89,495 of 306,581 on QY8. In Jyväskylä the factory has 79 class-4 and 226 class-3
level-4 links, all numbered, no class 5, and 90 class-6 links of which 10 are numbered. So a
`secondary` way with no `ref`, a town's main streets, is class 6 at every level
(`fa_encode.road_kind`).

## Which classes reach level 2

`rd_build.py --l2-classes` picks the set. Narrow is motorway, trunk and primary with their
links; wide, the default, adds secondary and tertiary. Record counts cannot decide between
them. Shipped level-2 to level-1 road-record ratios run from 5.9% (B60R060R, 1368 and 81) to
26.1% (B58R070R, 23 and 6), with 7.8% on the big Norway tile (27362 and 2127); over the four
Iceland cells wide gives 10.7-15.9% and narrow 6.4-8.4%, both inside that range.

The class mix decides instead. Class 7, the ordinary-street class, is the largest level-2
group in shipped data, 7,541 of that tile's 18,632 level-2 shapes. No road in the narrow set
maps to class 7, so narrow gives a level 2 with no streets in it, and streets are most of what
the 500 m to 1 km view of a town is made of. Hence wide. One four-tile build of Iceland:

```
level 1   before   209295 shapes   layer 5 class 8  209295              style 0x1031
          after    209295 shapes   layer 5 class 8  130252              style 0x101e
                                   layer 6 class 4   11940  trunk
                                   layer 6 class 5   67103  primary, secondary
level 2   before    35180 shapes   layer 6 class 7   35180              style 0x101e
          after    115480 shapes   layer 6 class 3   11095  trunk
                                   layer 6 class 4   24085  primary
                                   layer 6 class 5   39188  secondary
                                   layer 6 class 7   41112  tertiary
```

The before column is the defect in one line: every level-2 shape was class 7, the minor-street
class, and they were all trunk and primary roads.

## service and track

`service` belongs at level 1 and nowhere else. Layer and class tally over 52 factory tiles of
the 2014 card, 713,293 level-1 and 76,992 level-2 road-shape records, 12.4 M level-1 and
2.36 M level-2 shapes:

```
level 1   layer 4 class 9   1,971,729 shapes   18,377,952 pts   16.8% of all level-1 shapes
          layer 5 class 8   9,792,514 shapes   80,913,727 pts
          layer 6 class 7     219,760 shapes
level 2   layer 4            0 shapes in any class
          class 9            1 shape, in layer 6, out of 2,357,489
```

Class 9 is level-1 only in shipped data and layer 4 is empty at level 2 in all 52 tiles, hence
the exclusion from `L2CLASSES_WIDE`. At level 1 `service` costs about 8% of tile size. Over
Iceland, whose four tiles cover the whole country, `service` is 34,104 of 62,439 ways, 4,979.9
of 22,734.4 km and 241,699 of 690,696 raw points. The four tiles grow by 128,768, 459,776,
1,025,792 and 1,899,008 B, 43,896,320 to 47,409,664 B in all: +3,513,344 B, +8.0%, or 3,538,944
B rounded up to the 64 KiB FAT32 cluster. Level-1 parcels with a road record go from 7,929 to
8,448 and level-1 shapes from 209,295 to 327,368; level 2 does not change.

`track` stays out, and `tools/osm_roads.py` `KEEP` keeps it out of the extract, so the `track`
row in `CLASSES` has never fired. Counted from an Iceland PBF: 13,534 track ways, 14,008.8 km,
402,601 raw points, 1.66x the geometry of `service` and +93% points on a database holding
690,696. Only 121 of them are tracktype grade1; the rest are gravel, ground, grass, dirt or
untagged, since `track` in Iceland is the F-road and farm-track tag, and class 9 would draw an
unpaved mountain track in the same thin line as a car-park aisle. Adding them later is two
edits: `track` into `KEEP`, then re-run `osm_roads.py`.

## Level-4 shapes go in layer 6

No factory level-4 record puts road shapes in layer 5. Over the 359 level-4 road-block records
of a 2014 factory file, layer 0 holds 2,385 shapes, layer 6 holds 236,517 and layer 7 holds
31,864, while layer 5 is empty. The layer-6 classes are 3 (320), 4 (7,742), 5 (5,855) and 6
(13,456); layer 7 is class 1 (145) and class 2 (250).

An early build wrote the pair at table index 10/11, which is layer 5, and put 4,434 level-4
shapes there, 1,831 class 4 and 2,603 class 5, over 17 records. `tools/lev4_layer.py` moves
the pair in a built `LEV3456R.DAT` without a rebuild. Four words of the layer table change,
six bytes differ, and the record's plain length holds:

```
before  ffff 0000 ... ffff 0000 000b 0001 ffff 0000 ...
after   ffff 0000 ... ffff 0000 ffff 0000 000b 0001 ...
```

Compared record by record over the whole file, 18,427 to 18,758 records depending on the
database, the key sets match and exactly 17 records differ, all section-1 level 4; layer 6 rises
by 4,434 and layer 5 drops to 0.

## Style word, names and the graph class word

`0x101e` is the common level-1 style: over the 2014 sample, `0x101e` 79,182, `0x105e` 38,752,
`0x102d` 9,655, `0x005e` 464. At level 2, `0x101e` 4,052 and `0x001e` 3,397. `0x1031`, which an
early build wrote everywhere, appears twice in 378,762 shipped shapes.

Service roads carry names in shipped data, so naming them is not clutter we invented. Of
factory layer-4 class-9 shapes, 3,877 of 7,371 are named in a Norway tile (52.6%) and 493 of
1,089 in a Greek one (45.3%), with style words mixed across `0x101e`, `0x105e`, `0x005e` and
`0x001e`. Label text is one string, parts joined by `;`: `1=LYSEFJORDBRAU;2=13`, or `2=912`
alone when a road has a number but no name.

Section-2 node entries carry a class word of their own, `cls << 8 | 0x90 | cls`, and the
shipped distribution follows that rule: 0x898 102,045, 0x595 23,070, 0x999 16,512, 0x494 9,194,
0x393 3,254, 0x797 768. It is routing data the renderer never reads, so it changes no width.

## Node degree stops at 15

`rd_encode` packs a node's entry count into the top nibble of the word whose low bits hold x,
so a 16th entry silently corrupts the x coordinate. Both record builders assert
`len(ents) <= 15`, which changes no output. Degree histograms over the four Iceland cells:

```
skip service   max 6    1:19,739  2:197,480  3:8,278   4:928   5:18  6:5
service in     max 15   1:64,021  2:279,769  3:18,591  4:1,750 5:38  6:7  12:1  15:2
```

Adding `service` takes the worst node from degree 6 to 15, exactly what the nibble holds and no
margin at all. The three worst nodes are service-only and sit in one car-park and farmyard
cluster. A refresh that adds one more way there now fails instead of misplacing a road.

## Two deliberate omissions

`rd_build.py --no-l2-graph` is what the builds measured here used. Level-2 shapes draw without
the section-2 level-2 directories, the graph is routing data, no router runs at level 2, and
adding four directories would change the section-2 layout. Shapes first, graph later. The graph
has since gone in: `[roads] l2_graph` in the profile turns it on, both profiles set it, and it
is on when a profile leaves the key out. `rd_build.py --l2-graph` and `--no-l2-graph` override it.

`trunk` is level-1 class 4 and level-2 class 3, the heaviest numbered style. That suits a dual
carriageway; on a single-carriageway national route it can look overdone. The change is one
line in `fa_encode.CLASSES`: give `trunk` and `trunk_link` the same entry as `primary`,
`((6, 5), 4, 5)`, and they draw like everything else numbered.
