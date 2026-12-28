# Tile geometry

No documentation of this format exists. Everything here was measured, first on the four
smallest tiles of a European card (`B30R060R`, `B30R038R`, `B58R070R`, `B28R070R`) and then
checked against the OSM coastline for the same ground. Dates in parentheses are when a thing
was established. For the card around the tiles, see [FORMAT.md](FORMAT.md).

The payload is not a varint stream, which an earlier reading of it assumed. It is a directory
tree of zlib records.

## Measured against OSM

| check | result |
|---|---|
| Decoded coastline against OSM, level 2 (7.5′ x 5′ parcels) | 1,806 vertices, median 6 m, max 29 m |
| Decoded coastline against OSM, level 1 (1.875′ x 1.25′ parcels) | 1,827 vertices, median 2-5 m, max 52 m |
| Same decode with the parcel shifted one column | median 8.7 km |
| Rebuild every zlib record from its parsed form | byte-exact, 4 tiles, 6,630 records |
| Rebuild the whole tile from its parsed form | byte-identical, all 4 tiles |
| Encode the OSM GeoJSON -> tile -> decode -> compare | level 2 max 5.0 m, level 1 max 1.3 m, both directions |

The clipping check holds: every decoded parcel stops at 12.0°E.

## What the tile is

The format is a KIWI descendant (the Japanese car-navigation map standard Zenrin co-wrote):
first-level meshes of 1° x 40′, 2048-byte sectors, parcels with normalised coordinates.

Mesh coordinates: `y = lat_deg * 1.5`, `x = lon_deg + 924`. A tile `BbbRrrr` is the 8x8 mesh
block with `y0 = bb_hex`, `x0 = 1024 - rrr_hex`. That is the same grid `tile_grid.py` checks,
restated in mesh units.

```
0x000   header strings, 0x184 db bounds, 0x1ac level table, 0x2ac bbox table (FORMAT.md)
0x4ee   0001 0110 0000 0120     constant in all 52 tiles
0x5cc   8000 0000 lat_min lon_min 0b0b    db bounds again
0x800   section table: entries of u32 address + u16 size, terminated by ffffffff
0x1000  section 1 table, then directories and record blocks, all 256-byte aligned
```

Addresses are u32: `(offset // 2048) << 8 | (offset % 2048) // 256`. The u16 after each
address in the section table is the section table's own size in 256-byte units.

### Section tables

Section 1 is the map surface (background polygons, coastlines, names); section 2 is the road
network (undecoded, see below). Large tiles carry a section 4 (level type 0x93), also
undecoded. The level table at `0x1ac` lists, per section, `level, type, count`; the count is
the number of directories at that level.

Each section table:

```
u16 nwords
u16 x nlevels   word offset of that level's group, ffff if none (same order as the level table)
per group:  u16 len (= 2 + 6*count), u16 count, then count x {ymax ymin xmin xmax  u32 address}
```

Box values are mesh coordinates. Level 2 directories cover a 4x4-mesh quadrant, level 1
directories a single mesh.

### Directories

```
u16 0x2046 (section 1) or 0x1046 (section 2)   u16 0x20  u16 0x20  u16 y  u16 x  u16 type
32 slots of: u32 address + body (512 bytes for 0x2046, 256 for 0x1046)
```

A slot is a parcel row. The body is an array of u32 pairs `(compressed words,
inflated words)`; the pair index is `2*col + 1` for the background record of parcel `col`
in section 1 (index `2*col` is a second record kind, present only where ferry routes cross),
and `col` in section 2. Absent pairs are `ffffffff ffffffff`, except even pairs in level-1
section-1 directories which are `7fffffff 7fffffff`. Empty slots have address `ffffffff` and
the same fill.

The address points at the parcel row's block: the records of that row, concatenated in
pair order, zero-padded to 256 bytes. So one block holds every record of one parcel row.

Parcel grid: 32 rows x 32 columns per directory, row 0 at the south, column 0 at the west.

| level | directory covers | parcel size | 2048 units = |
|---|---|---|---|
| 2 | 4x4 meshes | 7.5′ x 5′ | 16,384 x 24,576 units per degree |
| 1 | 1 mesh | 1.875′ x 1.25′ | 65,536 x 98,304 units per degree |

### Records

Every record in these tiles starts with `58 85`: a zlib stream (window 8 KiB, level 6;
`zlib.compressobj(6, DEFLATED, 13)` reproduces the shipped bytes). Odd-length streams get
one zero byte. The inflated size is the second number of the slot pair, in words. Section 2
level 2 records are the exception: stored raw, two parts of `a` and `b` words.

Inflated background record, all big-endian, "unit" = 4 bytes:

```
w0 w1      parcel code, see below
w2         0x0019 = background record (0x00fa = the ferry-route record kind)
w3 w4      ffff ffff at level 2, 347a 2aef at level 1 (constant across tiles, meaning unknown)
w5 w6      0
w7..w20    seven (offset, length) pairs in units from the record start:
           (w9,w10) geometry, (w11,w12) names, (w15,w16) point index; unused = ffff 0000;
           (w19,w20) is 0000 ffff
w21        0
```

Parcel code, with `row`/`col` absolute in that level's parcel units (level 2:
`row = y_mesh*8 + slot`, `col = x_mesh*8 + col`; level 1: *32):

```
level 2:  w0 = 0x8000 | (row>>4)<<8 | (row&15)<<4 | 0xf      w1 = ((col>>4)&0xff)<<8 | (col&15)<<4 | 2
level 1:  w0 = 0x8000 | (row>>6)<<8 | (row&63)>>2<<4 | 0xc | (row&3)
          w1 = ((col>>6)&0xff)<<8 | (col&63)>>2<<4 | 0xc | (col&3)
```

(`tools/clarion_bg.py: parcel_code`, verified on 5,403 records in four tiles.)

Geometry section (at unit 11): a layer table of `(offset, length)` unit pairs relative to
the section start, `ffff 0000` when empty; the table's own length equals the first offset
(26 entries in every record seen). Then the groups:

```
group:  0001 0003, u16 kind | shape count (kind in the top two bits: 0x8000 polygon,
        0x4000 polyline, 0 point; a level-2 point group counts past 255), shapes,
        zero-padded to 4 bytes
shape:  u16 vertex count, u16 type, u16 ffff, u16 x0, u16 y0, (count-1) x (int8 dx, int8 dy)
point:  u16 type, u16 ffff, u16 x, u16 y
        u16 type, u16 ffff, u16 x, u16 0x8000 | y, u16 idx   when bit 15 of y is set
```

`idx` is a halfword offset into the record's point side section (w15, w16): 12-byte entries
`0000 0000 ffff 0000 (0x2000 | code) 0000`, so idx runs 0, 6, 12. Type `0x00ff` with such
an entry is a facility icon; `code` is the facility's detailed code (hotel chain 3500-3686,
cuisine 901-938, petrol brand 400-488, hospital 2000, rest area 3272), the same point at
level 1 and level 2 (`clarion_bg.icon_layer`, `icon_side`).

A layer can hold several groups under one header: `nsub, 2*nsub+1`, then per subgroup the
kind and count word and, for all but the last, the word offset where it ends. Shipped records
never split a subgroup by count. One polygon subgroup holds up to 676 shapes (QY7 `B48R060R`
parcel `a75f d062`, layer 9; 581 in the same parcel on QY8) and a point subgroup 4,095.
The QY7 database keeps one subgroup per kind and mixes types in it. The QY8 ones open a
subgroup per type on polygon and line layers, in rising type order except layer 7 (lakes
0x15, then bays 0x14) and 0x25 last on layer 5; no subgroup there holds two types. Layer 3
has two or more types in 27,032 level-1 and 7,984 level-2 records of the 2017 European card
and layer 7 in 1,041 and 1,228, always in that order. `clarion_bg.typed_group` writes this
when the format has `bg_by_type`, and rebuilds every one-kind group of layers 0 to 11 on the
2014, 2016 and 2017 European cards from its shapes (9,801,592 groups, 52 tiles a card).
Three cases are measured and not written: layers 8 and 9 hold one type as polygons and
lines, polygons first on QY8 and lines first on QY7 (82,021 groups); layer 11 puts 0xcb
after 0x07 and before 0x09 and 0x0a, with 0xca last (920 groups); and the point layer 25 is
one subgroup with its types mixed in both databases. The largest level-2 record is 208,744 bytes
plain (QY7 `B48R068R` parcel `a4af cf22`) and 144,936 on QY8 (`B48R060R` parcel `a62f d022`).

Polygons repeat the first vertex last. Long straight edges are walked in +/-127 steps. A
parcel that is all sea holds one rectangle `(0,0)->(0,2047)->(2047,2047)->(2047,0)`. A parcel
that is all land has no layer 1 at all.

Layers and types seen (level 2 uses `0x50xx`, level 1 the same low byte with `0xc0xx`):

| layer | kind | type | what |
|---|---|---|---|
| 0 | polygon | 0x502b | built-up area |
| 1 | polygon | 0x5012 | **sea**, clipped to the parcel |
| 4, 5, 7, 9 | polygon | 0x5026 0x5074 0x5015 0x5011 | other land cover, plus one group format (`0002 0005`) not parsed |
| 11 | polyline | 0x5007 | **coastline**; 0x500a/0x500b other lines |
| 25 | point | 0x100c 0x400c ... | place markers; 0x00ff with a side index: facility icons |

Names section: `u16 6, u16 count` then five `ffff 0000` pairs, then entries
`u16 type, u16 flags, u16 x, u16 y, u16 len, text` (0x4089/0x8089 area labels such as
MAR MEDITERRANEO; 0x00ff 0x2000 entries are road and ferry names, `1=name;2=ref` style).
Level-1 records with roads carry further sub-blocks here that are not decoded.

The flags' top three bits give the entry's form. 0x2000 is the plain form above, drawn
centred on x, y. 0x4000 has one more word before the length: two signed bytes, the text's x
and y offset from the point. Place and landmark labels use it. On the 2017 QY8 card a letter
is 26.3 of its x units wide and a line 79 of its y units high, and negative y is south. A name
with an icon has 0x34d9 (the text beside the icon; 0x33da on levels 4 and 5), or 0xe68a (under
it) or 0xe627 (over it) where beside is taken; the two bands of a level choose apart. A name
without an icon has its text centred: minus 13.15 a letter and -39. Bits 12 to 14 of the x word
hold k, and both bytes are the offset divided by k + 1: a centred name of ten letters or more
does not fit a signed byte otherwise. 0x6000 has two more words, the second an angle.
`len` is even and counts the padding byte.

The type's low byte is the label code and its high byte a set of band bits. The unit draws
an entry only while the map scale's band is among them, and each level is shown at two
scales or more, so a name is written once per band:

| level | scales | band |
|---|---|---|
| 1 | 50 m, 100 m | 0x8000 |
| 1 | 200 m | 0x4000 |
| 2 | 500 m | 0x4000 |
| 2 | 1 km | 0x1000 |
| 3 | 2 km | 0x8000 |
| 3 | 4 km | 0x2000 |
| 4 | 10 km, 16 km | 0x8000 |
| 5 | 64 km | 0x8000 |
| 6 | 160 km and wider | 0x8000 |

Measured on the shipped QY8 tiles: level 1 carries water and place names as 0x80cc and
0x40cc, level 2 as 0x40cc and 0x10cc, level 3 as 0x80cc and 0x20cc, levels 4 and 5 as
0x80cc alone. Sea, bay and lake names repeat on a grid inside their own polygon at levels 1
to 3. The step in parcel units is 0.74 east-west and 0.64 north-south on the closer band of
levels 1 and 2, 1.0 and 0.68 on level 3, and every other point both ways on the wider band.
No sea name is nearer to land than 42 units on the closer band and 88 on the wider, and a
parcel with a strip of sea has none. Levels 4 and 5 have no grid: level 4 names the sea in 131
of its 528 parcels with water, 817 units off a coast at the median, the next name of the same
sea 1.3 to 1.6 parcels away, and open sea far from land is mostly unnamed. A lake or bay too
small to hold a grid point gets one entry at a single point of its polygon, the same point at
every level and band where it is big enough. On the Leeds tile the North Sea has 1,101 level-2 entries on 0x4089 in 524
parcels and 217 on 0x1089, so most level-2 parcels carry no sea name on the 1 km band. Codes
0x82 to 0x89 (river, canal, island, bay, lake, sea) and 0x68, 0x69, 0xc8 to 0xd2 (places
and landmarks) draw. Codes 0x8c to 0x95 (forest, park, reserve, golf, airport) are on the
tiles but the unit never draws them.

The 2017 QY8 card draws no glaciers. At the middle of Jostedalsbreen, Folgefonna,
Hardangerjøkulen and Svartisen, and of the Aletsch, Gorner and Mont Blanc ice, no shape of any
layer holds the point on levels 1 to 5 (levels 1 and 2 read on the south Norway tile), and the
parcels on the ice are the empty 168 to 220 bytes. No label names a glacier either: the one
BREEN on the Norway tile is JOSTEDALSBREEN NASJONALPARK, a park. `bg_osm.py` has no rule for
`natural=glacier` for that reason.

### Section 2

Road data, decoded 24 Sep 2026 on a 43-record control tile: all records parse to their own
counts and every link is seen from both ends. `tools/clarion_rd.py` reads it and
`tools/rd_encode.py` writes it.

Directory: kind `0x1046`, `ab` (32, 32), `y`, `x` mesh, type `0x90` at level 1 and `0x81` at
level 2, 32 slots of parcel rows, 256-byte bodies of one `(compressed words, inflated words)`
pair per column; level-1 records are zlib, level-2 records raw in two parts. The section
table lists levels 5, 4, 2, 1; the level table at 0x1ac and the box table at 0x2ac carry a
section-2 group (box in arc-minutes of the data extent).

Record: words 0-1 parcel code (same as the background record), two zero dwords, five
`(u32 offset, u32 length)` unit pairs in 16-bit words from the record start, then from word
26 the ISO 3166 numeric country code of every country in the parcel, one word each (578
Norway; `0242 02f0` where the Norway-Sweden border crosses), up to where unit 0 starts:
word 27 for one country, 28 for two. The codes rise (12,390 of 12,390 border records on the 45
tiles of the 2014 QY7 card, 99 of them with three), and they are the parcel's countries, not
only those with a road in it. The road-shape record of the parcel has the first two at words
20 and 21 (956,198 of 956,198); a third and fourth follow at words 22 and 23 and its unit
then starts at dword 12. Each shape's names item carries its own road's country.
A bridge or a ferry is cut where two countries meet, a node there and each side its own
country and area codes (Øresund bridge, both carriageways; the Helsingør and Dragør ferries).
`rd_build.py` takes a way's `country` where `roads.json` has one (`osm_roads.py --country
--cut-at-border`, joined by `roads_join.py`) and the profile's otherwise. For such a joined
set a parcel's list is the source tile's own, from its background record, and any country
with a road there; the shape index then names each shape's country. A ferry's stretch
through waters of no built country (`osm_roads.py --ferry-water`) stays when both its ends
meet a built country's road, under the country of the nearer end. It goes when it runs through
a cell the card is not built in (`roads_join.py --cells`), with what that leaves of the ferry
at sea. A ferry that calls at a quay and leaves within a map unit of its way in is cut at the
quay (`ferry_calls.py`): whole, its two legs share a node off the quay and the level-1 shapes
no longer follow its level-2 links. A section 4 record names
one country, in a border parcel the first of the road record's list (46 of 46 on B60R050R,
B50R050R and B50R060R; `sec4_write.py --parcel-countries`). Unit 0 is the graph: `u32 nodes, u32 link ends`, then
eleven `(u16 nodes, u16 link ends)` pairs at u4..u25, then the nodes from u26. A node counts
in the pair of its own class: classes 0-2 at u6, 3-7 at u8, 8 at u10, 9 at u12, 10 and up
(ferries) at u24; u4 and u14..u23 stay zero. Its link ends are its entries less any
parcel-edge entry, and the totals are the sums, so edge entries are never counted.
Measured 18 Oct 2026 by `tools/rd_check.py` on 183,567 records of 14 tiles from three cards
(214-062, 214-066, 218-120), both levels, with no exception; 115 records in the two
densest tiles did not parse under the narrower extra-word masks used then. Unit 2, in about 4% of records, is `0102 9800 ff00 0018 d801 ff00 0018`.

Node, in ascending x: `u16 x` with the entry count in the top nibble and the parcel
coordinate in the low 11 bits, `u16 y` with the node's class in the top nibble (the lowest
link class among its entries) and the coordinate in the low 11 bits, a flag word (0x2000 on a
level-1 node that also exists at level 2: 4,822 of 4,822 flagged nodes in three tiles have a
level-2 twin, 98 of 44,662 unflagged ones do),
then per entry `other node index, w4, w5, link id, class, a, b` and
`((w5 >> 6) & 0xff) + (w5 & 0x3f) + (w4 & 1) + (id >> 14)` extra words, the regulation words
(the first count) first. This is the size the unit's own walk gives a link. Every record of a
QY8 and a QY7 B48R060R frames with it, 135,174 in all; the last two terms are 0 on both. The class word is the far node's class in the
high byte and the link's class word in the low byte (`0x0598` is a class-8 link reaching a
class-5 node). The link id restarts at 1 per class, numbered in the order the parcel's
section-1 shapes list the links, so (class, id) names a link in both sections; it carries
`0x2000` on the entry at the link's drawn last point (B48R068R-214-066: 6,683 of 6,683
level-1 class groups, 174,656 of 174,656 links; the larger y, read as the rule until 20 Oct
2026, is the drawn end only 89% of the time). `a` is the travel
time and `b` the length (`rd_encode.cost_words`). Extra words look like turn or lane lists
(`1001 2001 2002 0001`, `f001`); w4 is the same at both ends of a link (0, 0x80, 0x2, 0x140
...), and w5's top bits `0x8000`/`0x4000` at opposite ends of 5% of level-2 links look like
one-way marks. A node on a parcel edge has a last entry whose class word is the side in the
top bits (0x8 top, 0xa right, 0xc bottom, 0xe left), the node's own class, then the low byte
of its link's class word, and whose "other node" is
an index in the neighbouring parcel. Curvature is shape nodes of degree 2; there is no
separate geometry, and the background records carry no road lines.

Drawn road geometry is a separate record: the even pair of a level-1 background
directory (`2*col`, kind `0x00fa`, earlier mistaken for ferry routes) exists for exactly the
parcels that have a road graph (37 of 37 on Pantelleria, 42,077 of 45,154 in the Paris tile).
`tools/fa_encode.py` writes it. Header: parcel code, `0x00fa`, `347a 2aef`, 0, 0, then
`(w7, w8)` = geometry unit at dword 11 (length in dwords), `(w17, w18)` = the tail table:
`0004 N ffff 0000 x3` then N run items, each `(count << 8) | 1` with count at most 127
(shapes + links chunked at 127, factory's own rule), padded to a dword - a 5-dword tail
while shapes + links stays at or under 254, longer above that. w19 is the time zone (below), w20 the
country. The geometry unit: u16 (unknown count), twelve `(offset in dwords from the unit start, shape
count)` layer pairs, a pad word, the shapes. Layer 5 holds roads, layer 0 ferries. A shape
is a chain of consecutive link ids along one way: `u16 length in words (itself included)`,
`0x8000 | points` (sometimes with 0x4000), `0x8000`, `0004 000c 8004` (or `0144 ffff 8004`),
`0`, the start node `(0x0800 | x, 0x2800 | y)`, then per link `style, value, link id` (style
0x1031 roads, 0x001e ferry; value unknown; from the second link only `value, id` unless the
style changes, see below; a QY7 tile repeats the style on every link, and without it an early
Finland card's house-number screen for KAUPPAKATU stopped at the first row on such a link), the link's
points `(0x1000 | x, y)` with the first point of a link flagged 0x7000 (style word before it) or 0x5000 (see the x word below),
the link's end node with `0x0800 | y` unless it ends the shape, and one trailer word. Points
are absolute parcel coordinates. Curves are the shape points; the graph only has the ends.
On a unit (24 Sep 2026): one street drew from 200 m to 50 m with one shape per link in the
single-link form (start node, `1031 0100 id`, end point flagged 0x7000, trailer 0). A chained
form that put first-point and link-end flags on the same point drew lines off the parcel.

The time zone (QY8, measured 28 Dec 2026 on the 52 tiles of a stock European card, level 1). The low
byte of w19, and of the `80xx` word in each shape's header, is the offset from UTC in quarter
hours: `8100` in the UK, `8104` in Norway, `8108` in Finland, `810c` in Belarus. A country with
daylight saving has 0x0004 in the word before the name offset and 0x80 in the class word of its
graph links; Belarus has neither. Each of the 41 countries has one value on all 1,153,141 records of
its own, apart from the Canary Islands (Spain, 0) and six records of the UK code at +1. Turkey
is +2 on the card and today's +3 in the table. In a
border record w19 is the westernmost zone, whichever country comes first, and each shape has
its own country's. `clarion_format.ZONES` is the table; `[roads] utc_offset` and
`daylight_saving` in a profile override it. A QY7 card has 0 in these words everywhere. What the
unit does with the zone has not been tested.

The style word is the posted speed limit (18 Oct 2026, factory B58R060R Norway and B50R068R
northern England, 0x2046 directories only). Bit 5 set means a limit, `((w & 0x1f) + 1) * 5` in
the country's unit; low bits `0x1e` with bit 5 clear mean none. Bit 12 is set on most words and
clear on most ferries and one-way links (20 Oct 2026, B58R060R and B50R060R: clear on 34,118 of
43,845 one-way links and 6,330 of 1,521,536 two-way ones); bit 6 is unknown and toggles on its
own along a chain. The shape's point order says nothing about the direction: 22,495 one-way
links are drawn with the traffic and 21,350 against it. The direction lives in section 2: w5 bit
0x4000 on the entry at the end traffic leaves, 0x8000 where it arrives (`rd_encode.oneway_bits`),
and the regulation words say the same again: the arriving entry carries `f0ff` (no entry from
anyone) and every other link entry at a node with a leaving one-way entry carries `(j << 12) | 0xff`
for each leaving entry j, itself included (B48R068R-214-066 level 1: 564,232 of 592,734 arriving
ends, 564,128 of 592,733 leaving entries, 348,552 of 351,247 two-way ones). A regulation list runs
through the from-entries cyclically from k + 1, so the entry's own word comes last (114,393 of
114,393 level-2 lists; `rd_encode.oneway_regulations`, `regulation_order`). A y with `0x2000`
is followed by a style word, so a chain whose limit changes sets `0x2800` on the y of the link
end before the change and opens the next link with `style, value, id`. Norway has 28,643 such
restyles and northern England 6,868; every one differs from the word before it, and 20,169 and
3,302 of them change the limit, so a limit change needs no new shape.

The x word carries a count and two flags:

| bits | meaning |
|---|---|
| `0xe000` | on the first point of a link: the words of the node record before it past its x and y (`[style] key [G] id`), 0 elsewhere |
| `0x1000` | the link goes on past this point |
| `0x0800` | this point does not end a link |

The count reads as the old flags `0x4000` (key, id) and `0x6000` (style, key, id) until a G word
joins the record: then it is `0x6000` or `0x8000`. The unit walks a string backwards with it,
`(x >> 13) + 2` words per point, and stops at a point whose x has `0x1800 == 0x0800` (Navi.exe
`0x4fa680`, the ring walk that starts guidance). A count one short sends that walk into the
string before, and the ring around the junction never closes: the route computes, but guidance
gives one prompt and goes silent and the turn list stays empty (osm2clarion issue 25). Factory
`B48R058R`: all 557 node records with style and G carry 4, all 342,473 with style and no G 3.

A link end inside the chain clears `0x1000` and carries `0x0800` on its y instead; the
shape's last point keeps `0x1000` and a plain y. The y flags announce the node record that
follows a start point or a link end: `0x2000` a style word, `0x1000` a guidance word G after
the key, `0x0800` the record itself (`[style] key [G] id`). The last point's node record is
the trailer: its key, then G when its y carries `0x1000`. G is the link-word index of the
node's sub-record in the parcel's section-4 record; `rd_build.py --signposts` writes it and
`sec4_check.py` walks both ways.

A signpost is an entry in that sub-record, which hangs on the node record of the link the
sign points into. The unit finds it from the route's in and out link at a junction (Navi.exe
`0x53a484`, ported as `sec4_check.read_sign`). A group header's high byte holds the side the
out link leaves on, 1 toward later points of its string and 2 toward earlier ones, and its
compass heading in sixteenths, 0 east and counter-clockwise. An entry's `dir` word holds in
bits 15-12 the steps along the identical-node keys from the sub-record's node record to the
in link's record of the same junction, and in bits 11-10 the side the in link's far node
lies on. On `B48R060R.DAT` of the 2014 QY8 card the steps and the in side hold on 96,617 of
96,617 entries, the out side on 76,554 of 76,554 groups whose node ends its string, and the
heading is within one step on 76,129 of 77,440. The unit reads three entries of a group and
127 bytes of a text, and returns the first entry that fits. The text is
`0=PLACE;2=ROAD NUMBER;4=EXIT`. QY8 separates the names of a field with `0x1f` and keeps
its texts in order of first use; QY7 separates them with a colon, sorts the texts, pads the
record to four bytes and lists no approach for a sign reached over one link. A road number
gets a plate on the junction view only when a letter leads it (`E75`); the factory writes
Finnish national roads bare and first (`2=4:E75`), and so do we.

The approach `rd_build.find_signposts` writes is the link the ramp turns least from, among
the links traffic can arrive on, with no limit on the angle, and any other such link that
turns 110 degrees or less. Measured on every one-way slip exit (link code 3) of the 2014,
2016 and 2017 European QY8 cards, parcel-edge nodes left out, angles on the ground:

- Off a road, with no ramp arriving, the straightest arm is signed on 23,972 of 25,078 signed exits (95.6%)
  with two or more arms. 1,238 of the 87,767 signed arms on the 2014 card turn more than 100
  degrees. A ramp's only arm is signed as often at 100 to 130 degrees (54 of 70) as at 60 to
  100 (1,589 of 1,998).
- A second arm is signed too on 3,293 of 4,815 two-arm exits where it turns under 110
  degrees, on 220 of 727 at 110 to 120, and on 259 of 18,445 past 120 (2014 card). Three in
  four such pairs carry one text. With the second arm the rule fits 80,771 of 84,238, 84,364
  of 87,880 and 86,442 of 90,031 signed exits (95.9%, 96.0%, 96.0%); the straightest arm
  alone fits 94.8%.
- At a fork, one ramp in and two out, the sign comes from the ramp: 11,871 of 11,909,
  12,479 of 12,510 and 12,971 of 13,007 signed exits.
- Where a ramp only goes on and a side road joins, the factory signs from the side road, not
  the ramp (10,888 of 14,110 signed exits fit the rule on the arms that are not the ramp). It
  repeats the sign the ramp got where it started on 983 of 87,453 such nodes, and on 164 of
  11,725 forks, so a ramp that runs on from one with the same sign gets no second one. That
  holds only when the ramp before it is the straightest arm: OSM signs are often a bare road
  number, and two ramps that meet a road at one node can carry the same one.

All told the rule gives the factory's set of approaches on 103,530 of 110,257, 107,773 of
114,548 and 110,639 of 117,570 signed slip exits (93.9%, 94.1%, 94.1%). The rule it
replaces, the straightest road within 100 degrees and never a ramp, fits 79%. Over every sign
of the cards, slip or not, 9% of approaches turn more than 100 degrees and the count thins
out evenly to 160.

A sign also points into an ordinary road: on tile `B50R058R.DAT` of the ZE1's factory QY8 card the
out link is a plain road on 12,060 of 18,307 sign entries, a carriageway on 2,328 and a slip
on 3,700. `rd_build.py` signs a road that carries OSM destination tags at the node its way
starts from, for the travel the tags name: the plain tags on a one-way road, `:forward` and
`:backward` on a two-way one. Where only two links meet at that node the sign goes to the
first junction on along the tags, and is left out when the tags end before one: the factory has
57 of 18,307 entries at a node of two link ends, and the unit has no turn to show one at.
`sec4_check.py` fails such a sign on our own tiles. `destination:lanes` is not read. The approaches follow the
ramp rule, and a ramp that arrives counts. What the factory does there is less regular than
at a slip. Of 8,222 signed plain out links the straightest arm is signed on 5,874 (71%), and
the rule gives the factory's set on 3,489 (42%); every arm that can arrive is signed on
3,339 and the straightest alone on 4,009. By arm, a plain road that arrives is signed on
4,204 of 6,517 where it is the straightest and 3,983 of 7,216 where it is not, a slip that
turns onto the road on 683 of 725. So the factory signs some approaches of a junction and
not others, by a rule the geometry does not show, and ours signs more of them.

An entry's `(flag, ref)` pairs are its in-link list: the links walked back from the junction,
each ref the node record at a link's far end. Flag `0x0040` marks a node record and `0x0100`
the last pair. Bits 10-9 say where the next ref lies in this ref's string, `0x0200` later and
`0x0400` earlier; with neither, the walk changes string and the next pair names the same node
on the new one. The unit keeps the list with the crossing and hands the sign back to the
crossing at the list's far end (Navi.exe `0x54cd64`, `0x55afe4`, read in the code and not yet
seen on a screen), so a list of one link carries a sign one node back.

A road that leaves a roundabout is signed from the last ring link, on 1,852 of 1,852 such
exits of `B50R058R.DAT`. The lists there run back round the ring and up a road that enters it,
a median of 129 m past the ring: 1,540 of 1,824 signed exits have such a list (809 of 892 on
`B58R058R.DAT`, 4,463 of 5,618 on `B48R058R.DAT`), 1.9 entries an exit. The first list that is
longer than one link runs from a road of the highest class on 530 of 598 exits whose roads
differ in class, and never from the other carriageway of the signed road (0 of 160).
`rd_build.ring_lists` writes one entry per road in that order, three at most, each 130 m up
its road. All have one `dir`, so the reader returns the first; the others are written as the
factory writes them. `sec4_check.py` counts the exits with a list from a road and fails a tile
under the factory's lowest share, 79%.

Lanes hang on the in link's node record instead. Its sub-record has `0x4000` in word 12
and, after the key, the offset E of an extended record. Two zero words sit between the
last sub-record and the first extended record. At E come five (offset, count) pairs, of
which the fifth is the lane list, then `ffff 0000`. A lane entry is ten words: the offset
of the next entry from E or `ffff`, the end code in bits 15-14 (1 when the in node is the
last point of its string, 2 when the first), the lane count in bits 15-12 of the third,
five zeros, a distance word (0 on QY8, `7f00` on QY7) and the exit count. Each exit is
four words: `0x1000`, the ring steps from the in node record to the out link's in bits 8-5
and the out link's side in bits 4-3; the lane mask, bit 15 the leftmost lane; `00ff`; and
`8000` (QY7 `bfe0`). One zero word ends every entry and QY7 adds a second after the last.
The unit reads this at Navi.exe `0x53b81c` and `0x53b440`, ported as
`sec4_check.read_lanes`, and works the arrows out from the road shapes. On `B48R060R.DAT`
the end code fits 12,762 of 12,762 entries on a string end, every one of 31,365 exits stays
on the ring with a link on its side, and the masks cover every lane on 13,031 of 13,031
entries. An exit can carry more word pairs, counted in the high byte of its third word:
the rest of its path, one `(node record, side << 14)` per further link. The unit steps
over them. `sec4_write.lane_words` rebuilds 9,210 of 9,210 factory lists that have no other
list and the `8000` tail, paths included. `rd_build.py` writes no paths yet.

The reader runs only for a route that arrives on a link of class 0, 1 or 2 (`0x555adc`), at
a crossing whose kind is 5 to 17 or 23 (`0x5555c4`), and the unit keeps the lanes only at a
fork it recognises (`0x538ca0`): two exits kept for patterns 2 to 7, three for 8, 11 and 14.
It fills straight, half-left and half-right arrows and no others. `sec4_check.py` ports the
kind for a class 0-2 arrival (`0x5e75c8`, `0x5ec80c`), the fork pattern (`0x5ea908`,
`0x5ed5bc`, `0x5ee068`, `0x554a2c`) and the filter, as `crossing_kind`, `fork_pattern` and
`lanes_shown`, and prints how many entries of a tile would be drawn for some route. On
`B48R060R.DAT` that is 2,734 of 14,320: 11,546 sit on class 3 to 9 and are never read, and
2,734 of the 2,763 with lanes on class 1 or 2 pass. The left and right the port works out
agree with the factory masks on 4,769 of 4,807 two-way routes. Headings grow leftwards. A
route that stays on a carriageway past a slip road is kind `0x16` and gets no lanes.

`rd_build.py --signposts` takes the lanes from `turn:lanes` (`:forward` and `:backward`
on a two-way road) at the node where the OSM way ends, when two or more links leave it.
Each lane's values pick exits by their turn. An entry is written only when every lane
finds an exit at that node, so a left-turn lane whose turn comes one node later, across
the far carriageway of a divided road, is left out for now.

Counted over every level-1 shape of the
Tromso tile `B68R058R.DAT`, 7,520 shapes, `0x0800` is set on 7,520 start, 7,373 first-of-link
and 15,797 inner points, and clear on 5,818 link ends and 7,520 last points, with no
exceptions. The German tile `B48R060R.DAT`, 1,344,744 shapes, agrees to within 0.1%, and
every exception is in a shape with extra header words that the walker does not fully decode.

`0x0800` is easy to miss. The other three flags are the top nibble, `x >> 12`, and a census
taken at that shift never sees bit 11. The firmware reads a clear bit as "this link ends
here", not as "the link continues", so a build that left it clear on inner and first-of-link
points ended every link at its first point and had the two words after it read as a link
header. That card drew a fan of crossing lines below 500 m and the matcher stopped finding
the road. `0x0c00` on a link end's y was an earlier reading of the same mark; bit 10 belongs
to the coordinate, so that form moved the point 1,024 units and drew off the parcel.
Two-point single-link shapes carry neither bit, which is why one shape per link always drew.

Level 2, read off a dense city tile: graph records ship raw in two parts with
class `0x0797` and header tail `0x00fa`; part b is a connection table `nodes, 0xa100`, per
node `2000 k 0 k` then per entry `(other, side flags, other)` (0x00c0 left, 0xc000 bottom
seen), then the parcel code and 0. The level-2 shape record has no count word: eleven
layer pairs from word 22, roads in layer 6, data at dword 11 from the unit start (word 44),
header words 3/4 `ffff ffff`, w20 `0x00fa`, no tail unit; shapes are `len, 0x8000|points,
0x7000, 0, name offset, 0, 0, start (x | 0x0800), 0x101e, id, points` with no value word
and no trailer; unnamed shapes (0xffff) are allowed. Level-2 names items are `8000 0009
80xx 0006 0bc0 00fa 0001 k name-offset` with k 1 for a named shape (0 unnamed), one per
shape. A build with the pairs one word late hung the unit at 2 km. `rd_build.py` writes
both levels; which OSM classes reach level 2 is a profile setting, and
[ROAD-CLASSES.md](ROAD-CLASSES.md) has the measurements behind the default. Level-2 roads
with names drew from 1 km down, and did not hang.

Coarse roads live in `LEV3456R.DAT`: section 2 has a level-5 directory (11x11, one pair per
column, 42 raw two-part records, classes 0x393/0x515/0x696...) and a level-4 one (44x44,
one pair per column, 513 records); the level-4 background directory's even pairs hold 513
shape records (kind 0x00fa, level-2 layout with eleven pairs, header word 20 = a per-parcel
token that the graph record's header tail repeats, shapes `len, 0x8000|points, 0xa000, 0,
name, 0, 0, start (0x0800|x, 0x0800|y), id, points` with the end point flagged 0x3000, no
style word). Level 5 has no shape pairs. `lev_roads.py` moves both road directories west
with the grid and writes level-4 shape records for the main roads, with no graph records.
Level 5 is in [LEVEL5.md](LEVEL5.md).

Level 3 (2 and 4 km): the 52 shipped level-3 cells hold 6522 shape records in their
even pairs, level-2 layout (eleven pairs, roads in layer 6, header word 20 a per-cell
token), shapes `len, 0x4000|points, class<<12, 0, name, 0, 0, points` with no link id and
the start x flagged 0x0800. `lev_roads.py` writes them for the cells being built (motorway to
tertiary, classes 3 to 7) as one polyline per way run; two-point shapes drew as dashes with
gaps. `lev_compact.py` rewrites the coarse file keeping only referenced pieces.

Road class: word 2 of a shape carries the class in its top nibble: 8 local streets
(every level-1 shape), 7 collectors (every level-2 shape), 6 down to 2 for the main road
classes at level 4, 0xa ferries. The graph records use the same digit in their class word
(`0x898`, `0x797`, `0x696`/`0x686`, `0x595`, `0x393`, `0xa8a`). The unit chooses classes per
zoom: level-4 shapes written as class 0xa drew blue (border style) at 16 and 10 km and not
at 4 and 2 km; level-2 class-7 shapes draw from 1 km down only. Unnamed level-4 shapes have
word 3 `0x3000` and 0x4000 on their y words; named ones word 3 `0` and 0x0800/0.
The street name shows in the status bar once the name entry has its 10-byte header and the
shapes point at it. `rd_build.py` builds a whole cell with graphs, shapes and names. A point
becomes a graph node only where ways meet or end; the bends between nodes ride inside the
link, and a chain runs along a way and across OSM way boundaries wherever class, name and ref
agree, as the factory's chains do. `--no-chain` goes back to a node at every point and two
points per shape, which gives the matcher one disconnected fragment per bend. Measured against
the position a car reports in its own probe data, that form held a median +0.25 m from the
road centreline over 2,817 samples where chained shapes held +0.08 m over 209. House numbers
and address search are still open.

Road names sit in the background record's names section as `00ff 2000 0000 0000 len
"1=NAME;2=REF"` entries (10-byte header, no id word; the text is padded to an even length
and the length includes the pad). A shape's header word 4 is the word offset of its name
entry from the start of the names section (12 for an entry right after the header), 0xffff
for no name; word 3 is 0x0004 or 0x0144. The second sub-table (pair 2 of the names header,
`0008 count ffff 0000 x3`) has one item per shape in shape order, `8000 0009 80xx 0006 0bc0
017c 000e 0008 000d` with `80xx = 0x8000 | 2*(points - 2)`.

#### Graph rules measured in November 2026

Counted on the stock 2014 QY7 card (tiles B60R050R, B50R068R, B58R050R and its LEV3456R.DAT)
and a stock 2017 QY8 card (B50R068R, B58R060R, B68R050R and its LEV3456R.DAT). `card_check.py`
holds a rule for each unless noted.

- Link code. The top nibble of shape word 3 and of graph w4 is one code per link: 0 plain,
  1 carriageway, 2 motorway connector, 3 slip road, 6 loop off a motorway and back (a lay-by
  or a service area), 7 roundabout ring, with 5, 8 and 9 seen and not named. At
  levels 1 and 2 every link of a shape carries the shape's code in the graph (3,812,205 of
  3,812,205 level-1 links, 187,373 of 187,373 at level 2) and no shape has links of two
  codes. At levels 4 and 5 the same holds (699,090 of 699,120 on QY8, 499,073 of 499,085 on
  QY7), and a level-4 link has the code of its level-2 links (24,373 of 24,373). The writer
  sets 7 from `junction=roundabout|circular`, and 3 on both formats for a `motorway_link` or a
  one-way `*_link` on a connector of 120 m or more. That last rule matches the factory on 87.1% of a
  UK sample and 88.2% of a Finnish QY7 one. A slip is class 6 or 7, never its road's class, and
  codes 2 and 6 go on the `motorway_link` ways that touch motorways only (ROAD-CLASSES.md).
  A ring is class 6, 7 or 9 by the levels that carry it, one class for the whole ring
  (ROAD-CLASSES.md).
  Code 1 is one carriageway of a divided road, one-way on all 2,608 class 1-2 links that have
  it on QY7 B58R050R; classes 1 and 2 never have code 0 there or on QY8 B48R060R (0 of 80,634).
  The writer sets it on every `motorway` way. On classes 3 to 7 it marks the divided roads
  only (3,231 of 30,635 class-3 links in Finland). The writer sets it on a one-way `trunk` or
  `primary` way that has, for half its length or more, a one-way way of the same name or number
  running the other way within 40 m (`rd_build.carriageways`). Factory one-way class 3-4 links
  with such a twin in their parcel have code 1 on 27,240 of 29,401 (QY8 B50R068R, B58R060R), and
  two-way ones on 18 of 102,295. Without code 1 the unit reads a slip joining a carriageway as a
  junction and says "turn" where the road goes on. Classes 5 to 9 stay at 0 (class 5 with a
  twin: 4,013 of 5,604).
- Junction field. Bits 11-9 of shape word 3 and of graph w4 say what a link is inside a
  junction: 0 on 98.3% of links, 1 on a link inside a junction (1.1% on QY8 B48R060R, median
  18 units, 97% under 60), 2 on a turning link (0.6%, three in four one-way), 3 rare. Shape and
  graph agree at both levels (660,878 of 660,878 level-1 link ends on B30R070R) and a
  level-2 link has the field of every level-1 link under it (35,804 of 35,804). The unit
  joins the guide points along marked links into one manoeuvre. The writer sets 1 on the one
  shape it can name: a link of up to 34 m, class 8 or better, that joins the two carriageways
  of one road (`rd_build.inside_links`). Factory links of that shape carry 1, 2 or 3 on 20,962
  of 21,129 in Germany, 3,046 of 3,078 in the UK and 1,628 of 1,652 on QY7 Finland; that is a
  quarter of the factory's marks, the rest sit at turning lanes and islands and follow no
  rule found yet. `card_check.py` has both rules as `junction_marks`.
- Level-2 part B, link triples. The third word names the level-1 node next along the
  link from the node's level-1 twin: the far end of the twin's level-1 link under that
  level-2 link (344,147 of 344,147 link ends with such a link). No level-2 link walks down
  into a dead end (0 of 372,268). On QY7, where the twin is a level-1 edge node and the link
  runs on across the line, the triple names the node at the same point in the next parcel,
  with that parcel's cell word: 2,348 of 34,976 triples on B60R050R and 2,191 of 182,194 on
  B50R068R, every triple whose cell word is not the node's own. QY8 has none (0 of 54,440 on
  B58R060R). The writer does the same on QY7 where a level-2 node lands on a level-1 line
  (`Format.next_across`), and `l2_triple_w4` accepts that form on QY7 only.
- Level-2 part B, edge triples. An edge triple carries the far node's own block: its
  cell word and level-1 child (31,826 of 31,826 on four QY7 tiles, 5,324 of 5,324 on four
  QY8 tiles).
- Level-2 part B, block order. By cell, then child node, in both formats (QY7 2,948 of
  2,948 records, QY8 2,005 of 2,005). Coarse part B goes by upper node on QY8 (556 of 556)
  and by child node on QY7 (419 of 419).
- Node order. Every record lists its nodes by class (level 1 and 2: all of 105,488
  records; level 4: 509 of 513 and 380 of 385). QY8 orders a class by x (level 1: 47,192 of
  47,192 with y after it; level 2: 1,689 of 1,689; level 4: 509 of 513), and from level 2 up
  y is not ordered. QY7 does not order a class by x (2,996 of 38,987 level-1 records). The
  writer orders by class, x, y on both.
- QY7 graph words. A link class word has bit 7 clear, a ferry keeps 0x10 (10,920 of
  10,930). A prohibition word is 0x3ff under the entry nibble where QY8 has 0x0ff. The
  arriving end of a one-way link has no word (402,607 of 402,608) and a leaving end none
  from itself.
- Coarse direction. A level-4 link and its end level-2 links are all one-way or all
  two-way (24,373 of 24,373). A level-3 shape is drawn one-way where the level-4 link at the
  same place is (QY8 30,685 of 31,114, QY7 27,538 of 27,583), with 0x4000 for traffic along
  the drawn points.
- Level-2 nodes. A level-2 link is about three level-1 links long (classes 3, 4, 5 and 7;
  class 6 less than two), because a place where only two level-2 links meet is rarely a
  node: 19.8% of such places on four QY8 tiles and 10.0% on three QY7 tiles. It is always one
  where class, link code, the levels above, name or route number differs across it (100% of
  each), and where the one-way sense does (95%). A change of speed, a turn ban or a side
  street of a lower class does not make one. The writer joins the ways of a road at level 2
  on those terms, with the speed held to as well so a link has one travel time
  (`rd_build.join_ways`); level 1 keeps a node at every way boundary. About a fifth of the
  factory's two-link nodes have no reason found. No card rule.
- Level-2 link length. No QY7 link is over 3,500 m (2 of 831,832 on five tiles). The extra
  nodes sit on the level-1 parcel lines inside the level-2 parcel (512, 1024 and 1536 in
  level-2 units). QY8 has 0.1% over 3,500 m and no node on those lines; its extra nodes sit
  on that grid moved back a quarter parcel, x or y 1536 at level 1 and 384 past each 512 at
  level 2, at both levels. Level 1 is built on the level 2 of before the join and is not
  changed by it, so the writer cuts a longer link only where level 1 has a node already: on
  QY7 at a level-1 parcel line, else at a node the join took away or where a level-1 shape
  ends; on QY8, which names no node across a level-1 line, at the last two only
  (`rd_build.cap_cuts`). A link with no such point in reach stays long. Of the two level-1
  nodes on the line one is the level-2 node's twin and carries 0x2000 (factory B58R050R: the
  other is clear on 6,267 of 6,267). No card rule.
- One link per pair of nodes. No two links join the same two nodes of a record, at any
  level: 0 pairs in 2,303,228 level-1 and 100,658 level-2 link ends of QY8 B50R068R, 0 in
  the 1,398,594 level-4 and 194,588 level-5 ones of its LEV3456R.DAT. The unit names a link by
  its node and far node and takes the first entry that leads there (Navi.exe `0x339af4`), so
  of two links between one pair it reads the first one's one-way bits, turn bans and cost
  for both. The two sides of a split road between two junctions are such a pair once the
  coarse levels drop the nodes between: a card with 20 at level 4 routed 27 km round the
  two in Borgarnes. Level 1 cuts one of the two at a middle point (`rd_build.py`), a
  level-2 shape ends in the middle of the second run (`rd_build.coarse_runs`) and
  `lev_graph.collapse` joins nothing into a second link. Rule `link_pairs`.
- Names items. On QY8 the last three words of a level-1 item vary by area, as on QY7:
  B58R060R has 514,772 items and no value on more than 0.7% of them. The writer's fixed
  `000e 0008 000d` is one such value, not a constant of the format. No card rule.

### LEV3456R.DAT

Same container. Section 1 holds levels 6, 5 and 4 as one directory each covering the whole
database extent (y 32-120, x 904-992), and level 3 as 52 directories, one per tile cell. A
region drawn at the coarse zooms needs entries there too, and the shipped extent stops at
-20°. Reaching past it means moving the whole grid west by whole 8-mesh blocks, because a
widened directory is refused: the unit assumes 44 level-4 and 11 level-5 columns and never
reads the count. The Azores and Svalbard need the same move as Iceland. See
[BUILD-LOG.md](BUILD-LOG.md) for what the unit accepts and what it refuses.

## Tools

All in `tools/`, Python 3. `shapely` is needed wherever geometry is built, `osmium` by every
tool that reads the OSM extract (`osm_roads`, `osm_turns`, `extract_coast`, `extract_landuse`,
`extract_pois`, `extract_cameras`, `gen_roads_path`). `uv run` installs both at the versions in
`uv.lock`. The table lists the format tools; the build chain that calls them is in
[BUILD-STEPS.md](BUILD-STEPS.md).

| tool | what it does |
|---|---|
| `clarion_tile.py` | read a tile into objects and write it back. Run on a tile it checks a byte-identical rebuild |
| `clarion_bg.py` | parse and build inflated background records. Run on `*.bin` it checks byte-exact rebuilds. A road-shape record shares the kind word but not the layout, and is refused |
| `clarion_rd.py` | read a section-2 road record: node lists with per-node link entries |
| `clarion_profile.py` | read a build profile; run it on a profile name to dump what the tools will see |
| `inflate_tile.py` | every zlib record of a tile as a file, one per record |
| `tile_scan.py` | walk a tile through mmap, one record at a time, for counting and searching a factory tile too large to load |
| `tile_grid.py` | check the name-to-grid formula over a directory of tiles |
| `bg_decode.py` | a tile's background geometry back to longitude and latitude, as GeoJSON |
| `bg_encode.py` | land polygons and coastline ways into background records and a tile |
| `bg_tiles.py` | background tiles for a profile's cells |
| `fa_encode.py` | the road-shape record that the renderer draws |
| `rd_encode.py` | a section-2 road record and directory from a node/link graph |
| `rd_build.py` | levels 1 and 2 of a whole cell from OSM ways: graphs, shapes and names |

A tile template only lends its 0x1000 header; every table is regenerated. Sea polygons with
holes (islets inside a parcel's sea) lose the holes. Either emit the islets as their own
land parcels at the finer level, or accept the gap.

## Still unknown

- Section 2: which link a road name belongs to (the second names sub-table), the meaning of
  w4/w5 and the extra words, and node flag 0x2000.
- Section 4: the extended records other than lanes, and who reads the heading in a group
  header.
- Header words w3/w4 (`347a 2aef`) and the layer-4 group format `0002 0005`.
- The order the original writer lays out directories and blocks. The reader records the
  original order so that real tiles rebuild byte-identically; new tiles get table,
  directories, blocks per level. The unit follows addresses, so this should not matter.
