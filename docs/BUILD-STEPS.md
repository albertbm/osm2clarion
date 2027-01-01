<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# Build steps

What `build.py` runs, step by step, and the options of the tools behind each step. Every
step prints its command, so any of them can be run again by hand.

## Coarse detail

The coarse file, levels 3 and 4, is drawn near the factory card's. `[build] coarse_detail` is
`"light"` when not set: lakes under 4096 square parcel units (level 3) or 8192 (level 4) and canals
on level 3 are left out, and so are woods in Finland, Norway and Sweden (`NO_WOODS` in `build.py`).
The factory card draws practically no woods in Finland and Norway. In Sweden it paints about 3 % of
the ground, some of it near the Norwegian border, so leaving them out there is a choice. Other
countries keep their woods. `coarse_detail = "full"` draws everything OSM has. Levels 1, 2 and 5 are
the same either way.

It works in both modes and only with `[build] background`; without one the default does nothing and a
written `"light"` stops the build. After a change the work folder has to run again from the
`background` step, and a folder from before this setting counts as `"full"`. A card of several
countries has one value, the first country's profile (or its local file); the woods rule still goes
country by country, except with `--join`, where woods stay when only some of the countries are on the
list.

## Generate mode (Iceland)

| step | what it does |
|---|---|
| `prep` | writes the JSON config the tools read (`--work`/config/NAME.json) from the profile and the local file |
| `cards` | `build_gen_lev.py`: every map file, then a copy of the base card with them written on |
| `poi` | `poi_apply.py`: the speed cameras the `cards` step extracted, the dealer icon, the building-scale icon and the dealer's POINT record |
| `icons` | `build_poicap.py`: POINT search records from the OSM extract, an icon at levels 1 and 2 for each restaurant, hotel, hospital, rest area and petrol station (the stock tiles have none of the other kinds), and the genre list's marks of which kinds and brands the country has (the unit's brand lists show every row, marked or not). `[build.fuel_brands]`, a table of chain name and code, replaces the petrol station chains of the base card's genre list in every language and files each station under its chain by `brand`, name or operator; the rest go under OTHERS. Pick codes `BICON001.DAT` has no picture for, since the code goes on the map icon too. `[build] poi_genres = "eu2011"` adds petrol stations, shops, banks, pharmacies and the like to the four base kinds, as in area mode. A place's OSM phone number goes on the card as the stock card writes it, `+(354)-4443001`; `[poicap] calling_code` is for the numbers OSM has without a country code |
| `addr` | `build_poicap.py --house-ranges ALL --all-streets`: the address database with house-number ranges |
| `background` | with `[build] background` (the themes, as in area mode) and the options `background_border`, `background_level6`, `background_admin`, `background_seats`, `background_bays`: `bg_osm.py` extracts the shapes of every relation of the profile's areas and redraws the four road tiles and the coarse file from them, then they are written back onto the card. The cards step then draws no land use of its own (`--no-landuse-draw`; `landuse` still gives the box of the building-scale map), so nothing is drawn twice. Without `background` this step does nothing and `landuse` draws as before. The tiles are read off the card once, as the `addr` step left them, and kept in the work folder (`bg/in`); every later run draws from those, never from its own earlier output, and a run with `background` taken out puts them back. The `cards` step empties `bg/in`. `--from poi` is refused on a card that has its background: the POI steps would add to the drawn tiles. Not run for `--restamp-from` or `--map-from`: they copy the map, background included |
| `consent` | the unit's `consent_cmd` from the local file, if it has one; a unit with `consent = "required"` in the profile fails without one |
| `cws` | writes `cws_url` (and `cws_apn`) from the local file into profile 1 of `PRIVATE/CWS/AP/CWS_SYS` on the card; skipped when neither is set |
| `label` | with `[build] version_label = true`: writes the build's label (`IS-150-` for `IS-150-ZE1-slug.img`) into the map file headers, as in area mode (see the `card` option below). An `--out` that gives no label (not `XX-NNN-...`) stops the build before its first step. It runs after the background, which clears the label, and before `check`; also for `--restamp-from` and `--map-from`. The getMapVersion patch is a one-time step on the base card; `lz4` is only needed for that patch (`uv run --with lz4 tools/navgeneral_patch.py patch BASE.img`) |
| `check` | needs every step of the chain in the manifest (`poi`, `icons`, `addr`, and each of `background`, `consent`, `cws` and `label` that the profile and the unit turn on) and the card to be the image the last one wrote, then runs `card_check.py` (road graph, coarse file, every road drawn whole at each level against the work dir's `roads.json`, and each level's net in one piece: the km outside its largest connected part within the profile's `[roads] cut_off_km`, or the stock card's share when the profile has none), `drive_check.py` (300 long routes, every link looked up the way the unit does; fails when fewer routes are driven than asked for, or when more ends go unreached than on a stock tile; an end on a part of the net that the OSM extract gives no way in to, by the road step's `cut_off.json`, is left to the `parts` rule and printed), `poi_check.py` (every place is found by each word of its name, by kind and by brand, and nearby; each kind the profile asks for has at least 90% of the places OSM names; the genre list agrees; with `[build.fuel_brands]` the petrol list is those chains and OTHERS and no station has another code; every icon has its place), with background names `label_check.py` (each label reads as its OSM name, every city and town is named on each level that names it, each label is in a form the stock card has) and `card_verify.py` (DATA VERSION, index, CMP.LST, MMAIN, towns, inventory); renames the card on a pass and prints the cameras, dealer and consent the manifest records |

With `--map-from` or `--restamp-from` the chain is `prep`, `map` or `restamp`, `consent`,
`cws`, `check`.

The `cws` step sets the CARWINGS server URL the unit calls. Put `cws_url = "http://..."` in the local
file, above its first table for every unit or inside `[units.NAME]` for one (a unit's own value wins);
`cws_apn` sets the APN the same way. `tools/cws_sys.py` finds the card's second partition (exFAT on a
ZE1, FAT32 on a ZE0 or ME0, extended or not), overwrites the 0x84-byte URL field and the 0x34-byte APN
field of profile 1 in place, and prints old and new. It fails if `CWS_SYS` is missing or is not 16352
bytes, or if a value is longer than its field less the NUL (131 characters for the URL, 51 for the APN).
The URL is not written to the manifest, which records only `cws_sys url`.

`--units ZE1,ZE0,ME0` runs this chain once per unit as separate `build.py` processes: the first
in full, each later one with `--restamp-from` the first card and its own `[units.NAME] base`
from the local file. It adds no step; every card gets its own work dir, manifest and check.

Known limit: the check proves a card's structure, not where each file came from. A well-formed
tile or ADDRE of another build of the same unit, written after the `cards` step, would pass;
today only the emptied stage dirs keep one out.

## Area mode (Finland)

| step | what it does |
|---|---|
| `factory` | copies the base card's map files into `--work`, clearing those of an earlier base |
| `osm` | turn restrictions and the area's roads from the OSM extract |
| `strip` | `road_strip.py`: removes the roads from the area's tiles and from the coarse parcels over them; every other tile is copied as it is |
| `roads` | `rd_build.py`: the area's roads into each of its cells, from one `roads.json` so roads meet at cell edges. `rd_build.py --split` first works out once what needs every way (the level-5 routes, the links that end a carriageway) and writes each cell the ways in it or within half a degree; the cells are then built side by side, as many at once as `[build] jobs` says, or as the cores and the free memory allow (a dense cell takes 6 GB) |
| `coarse` | `lev_add_roads.py`: coarse roads, and the level-2 graph when `coarse_graph` is set. A parcel with more roads than its record holds stops the build; `[roads] coarse_straight_lines = true` draws that parcel's roads as straight lines and warns |
| `sec4` | `sec4_write.py` when `[build] sec4` is set: a section-4 record for each parcel with a direction sign or a lane list the `roads` step found (`[build] signposts`), as the factory writes them, then `sec4_check.py`; records `strip` kept stay, and without `sec4` the tile is copied as is |
| `background` | with `[build] background = "green,water,built,rail,sites,borders,names"`: `bg_osm.py` reads those themes from OSM (woods, heath, parks; lakes, rivers, canals; built-up land; railways; airports and runways, cemeteries, golf courses, retail, sports, industrial land, universities, hospitals; region, county and municipality borders, at the `admin_level`s of `[build] background_admin`, default `4,6,8`; names of lakes, waterways, parks, places, suburbs and sites such as castles, museums and stadiums, each with its map icon) and swaps them into the background records of the tiles (levels 1, 2) and `LEV3456R.DAT` (levels 3 to 5; on levels 4 and 5 only rivers of `RIVER_KM` whole length; of places level 4 names cities, towns of 20,000 people and the seat of a region whatever its size (OSM `capital=2` to `4`, or a town listed in `[build] background_seats`), level 5 places of 200,000, both a national capital, `PLACE_FLOOR`) inside the area's boundary. A parcel the boundary crosses keeps the card's shapes outside it. Names are only added, after the entries a record has. A level's names are decided in one pass over all its parcels before any record is redrawn: places first (the capital, then by population), then lakes, rivers, parks and sites, each kept clear of the names given before it; a place gives way only to a bigger place, never to a lower kind or to the sea's name. A waterway is named on level 2 from 15 km and on level 3 from 100 km of its whole length. With `keep_names = false` the tiles carry none of the card's own place and site labels, and its icons of those kinds go as well. Other classes and (without `background_border`) the country border stay the card's, and so do the roads a level-5 record carries. Level 6 stays the card's too, unless `[build] background_level6 = true`: then that level, one record for the whole card (the Europe view), gets the area's lakes and rivers (`L6_AREA`, `L6_RIVER`, measured on the 2011 card) inside the boundary, the card's shapes clear of it staying as they are, and the `check` step does not hold that level to the base card (`card_check.py --redrawn 6`). With `[build] background_border = true` (`bg_osm.py extract --border` and `apply --border`) the card's country border near OSM's outline is drawn along OSM's on levels 1 to 5 (within `BORDER_TOL` metres, measured on the 2011 card; at sea, where the card draws none, nothing is added; on levels 3 to 5 simplified as the other shapes), and a region line does not run along the area's own outline or a coast where the regions end at the shore (an edge no unit of the level shares that lies on the highest units' outer edge); a unit alone in its parent keeps its outline. A record over its level's size limit (`FORMAT_MAX_PLAIN`, the stock cards' largest) is thinned, wood first, then water, then built-up land; its names stay. A record that cannot be thinned below the limit with the border drawn keeps the card's. The step starts from the files the `coarse` and `sec4` steps wrote (kept in the work folder), never from its own earlier output, so a resumed build with other themes, or with `background` taken out, carries nothing over. Every boundary relation of the area must assemble from the extract, or the step stops. The shapes read from the extract are kept beside a stamp (`bg.pickle.stamp`: the extract's size and time, what was asked of it, the tool) and read again only when one of those changes; the records' shapes are drawn in as many processes as `[build] jobs` says, or as the cores and the free memory allow (each holds the area's shapes, 3 GB for Poland), and the file written is the same as with one. With the `names` theme the card's own place, water and site labels inside the boundary give way to OSM's on every level: the `roads` step (levels 1 and 2) and the `coarse` step (levels 3 to 5) leave them out before the road labels are numbered (`--drop-names`, the boundary of the extract in `bg-inside.wkb`), and where a coarse record without roads of ours still holds one, this step turns it into an unreferenced road label of the same length, so no offset moves. The card's icons at those labels go with them. The two steps record what they did (`names-dropped.json`); this step stops when the setting changed since, so a resumed build has neither both sets of names nor none. The tiles go to `bg/<cell>.DAT` in the work folder; the `cameras` step makes the finished tiles of them. |
| `cameras` | writes the area's tiles (`cam/<cell>.DAT` in the work folder, of which the `icons` step makes the finished ones) from the `background` step's (`bg/<cell>.DAT`, which it only reads), every time: a run again, or one with the option turned off, carries nothing of an earlier run. With `[build] cameras`: `extract_cameras.py` reads the speed and red-light cameras inside the area's boundary relations (beyond the border the tiles keep the card's own), a camera without `maxspeed` takes its road's speed, and `camera_write.py --format x08-02` writes each as a layer-25 `0x0050` point with its 10-word record into the level-1 and level-2 background records of the area's tiles, in the type order the factory keeps. The EU 2011 card carries its own cameras the same way (none in Poland). Without the option the tiles are the `background` step's as they are, so other area builds stay as they were |
| `icons` | writes the area's finished tiles from the `cameras` step's (`cam/<cell>.DAT`, which it only reads), every time: a run again, or one with the option turned off, carries nothing of an earlier run. With `[build] map_icons`: `map_icons.py extract` reads restaurants, cafes, hotels, hospitals and motorway rest areas inside the area's boundary relations (`[icons] plain` chooses the kinds), and `map_icons.py write` puts each on the level-1 background record of its parcel, and all but ordinary restaurants on level 2 as well as a layer-25 `0x00ff` point whose side entry carries the kind's icon code, as the factory does. The card's own icons of those kinds inside the same boundary go first; beyond it, and for every other kind (petrol stations and the emblems in their code range, unless `fuel` is drawn), the card's icons stay. A record takes as many icons as the fullest record of the 2011 EU card has on its level (1,553 on level 1, 4,054 on level 2). An outlet of a chain in `[icons] chains` takes that entry's code instead, which draws once the card's `BICON001.DAT` holds a picture under it. The unit draws only the kinds its Landmark Icons setting has on. Without the option the tiles are the `cameras` step's as they are |
| `icode` | with an `[addr.tree]` table: the country's area tree (the regions, counties, municipalities and settlements Destination > Address offers) written anew from OSM. `addr/tree_osm.py` reads the boundary relations of each tier's `admin_level` that carry the `code` tag (a unit sits under the one whose code starts with the first `prefix` characters of its own) and the `place` nodes of the listed kinds inside each lowest unit (places of one name in a unit are one row, as the 2011 card has them, which keeps every namesake's position so an address still goes to the nearest of them; `merge_km` keeps namesakes farther apart than that as rows of their own), and writes them as a spec in the card's spelling; `languages` and `translate` take a city's `name:xx` for the card's other language frames. `addr/icode_rebuild.py` writes the spec into every language frame of `ICODE001.DAT` and `ICADMnnn.DAT` (`addr/icode_tree.py` keeps the frame in the factory's depth-first order; other countries stay byte for byte) and leaves `moves.json`: every row with its position, and for each row of the card's tree the new row that stands for it. The card's postcode file (`ZCODEnnn.DAT`) is written with its records' rows sent the same way (unsupported 8-byte UK/NL postcode files are left as they are on the card). The `addr` step then places addresses in the new tree's settlements, `point` writes its settlement records and city-keyboard names from it, and `inter`, `point`, `ev` and `frway` take a point's row from the addresses the `addr` step placed (`street_ladders.json`) instead of the card's nearest record. The table needs a country address build (not one municipality) and `[build] inter`, `point`, `ev` and `frway` on, since a file the card keeps would name the old tree's rows; the build stops otherwise. Without the table the card keeps its tree and nothing changes. With `[build] list_letters` the rows carry their own letters (ŁÓDŹ, from OSM's name where it folds letter for letter to the row's name) in the slots of `map_letters` |
| `addr` | with an `[addr]` table: checks the shape index against the finished tile, then `addr/build_addr_country.py` writes the country's street search from the addresses inside the area, or inside `--addr-area` when that names a smaller one |
| `inter` | with `[build] inter`: `addr/build_inter.py` writes the country's intersection search from the rebuilt roads |
| `point` | with `[build] point`: `extract_pois.py` reads the OSM facilities, then `addr/build_point.py` writes the country's POI search on the rebuilt tiles on QY7 (`X08-02`) cards, or `poi_point.py rebuild` on QY8 (`X08-03`) cards |
| `ev` | with `[build] ev`: `extract_ev.py` reads the OSM charging stations a car with the `ev_plugs` sockets can use (default: a 2011 Leaf's), then `addr/build_ev.py` writes the country's `REFER002/POINT<nnn>.DAT` and its entry in `REFER002/COORD001.DAT`; a country the card had no stations for gets a new file and index row. Only stations inside the area's relations and within 300 m of a rebuilt road are written; the card's own stations of that country outside the rebuilt cells are kept as they are. On a QY7 card from 2014 or later a new station takes the place of the nearest card station in the rebuilt cells and goes into that one's file, which can be a neighbour's near a border. In the rebuilt cells, stations of other countries go too, because their roads are gone. Such a card gets no file for a country it has none for, and the step stops if it has no station in the rebuilt cells. A node and the area drawn around it within 25 m are one station |
| `frway` | with `[build] frway`: `extract_frway.py` reads the ramps of the motorways and expressways whose ref or int_ref matches `frway_refs` (default `A` or `S` and a number), then `addr/build_frway.py` writes the country's `REFER001/FRWAY<nnn>.DAT`, the list behind Destination > M-way Entrance/Exit: one entry per exit and entrance ramp, named after its junction (with `frway_names = "road"` after the road at its other end, an exit by its number first, as the 2014 Nordic files do), referenced to the link the `roads` step drew from the ramp's own OSM way (a ramp whose way is not on the card is left out). The card's own entries outside the rebuilt cells stay as they are |
| `zcode` | with `[build] zcode = true`: `addr/build_zcode.py` merges OSM `addr:postcode` / `postal_code` tags into `REFER001/ZCODE<nnn>.DAT` in the stock file's key format, keeping every stock postcode and ladder record intact (16-byte format only; 8-byte UK/NL files are refused) |
| `house` | with `[build] house = true` (QY8 `X08-03` only): `extract_landuse.py` and `house_encode.py` rebuild `HOUSE001` files for populated cells, extending the extraction box to whole `HOUSE001` cells so edge files replace stock completely. With `[build] house_heights = true` (off by default, keeping uniform `--floors`), each building's floor count is taken from OSM `building:levels` / `height` tags. Area mode runs without `--coast`, so coastal `HOUSE001` cells can lose sea water polygons compared to stock |
| `master` | `make_mmain.py`: MMAIN001.DAT from the tile headers |
| `card` | a copy of the base card with the tiles, the coarse file, MMAIN and the street, intersection and POI search files written on |
| `font` | with `[build] map_letters = "pl"` (a QY7 card only, and with `upper_names`: a slot holds the capital letter only, so the profile is refused without it): the roads and background steps spell a language's letters that Latin-1 lacks (Ł Ą Ć Ś Ę Ń Ź Ż) with the bytes of Latin-1 symbols no name uses, and here `map_font.py` copies those letters' glyphs, which the unit's map font has, into the symbols' places in both copies of the font on the card and fixes the two ROM sums. No glyph moves; a glyph that does not fit its symbol's room stops the build before the card is touched. Every run first puts each symbol's room back as the base card has it, so a resumed build with another set, or with the option taken out, keeps nothing of an earlier run; a card whose font is laid out unlike the base's is refused. The symbols are ones the unit's own screens do not show: the 2011 card's interface strings in its seven languages use none of them (the degree sign of "N°" is used, so no set takes 0xB0). The readers that hold a label against `text()` names (address and crossing matching, `card_check`) read a slot back as its letter (`clarion_format.unslot`). Sets (`clarion_format.MAP_SLOTS`), one a card: `pl`, `cs`, `sk`, `hu`, `hr` (also Slovenian, Bosnian), `ro`, `lv`, `lt`, `et`, `mt`, `se` (Northern Sami). A language written within Latin-1 (Icelandic, the Nordic ones, German, French, Spanish) needs none. The font has no ẞ, Ș or Ț: ẞ stays SS, and Ș Ț are drawn with Ş Ţ. The symbols given up (some of ¢ £ ¤ ¥ § © ® ± ³ µ ¸ ¹ ¼ ½) are drawn as letters everywhere the unit uses this font. With `[build] list_letters = true` as well, the names of the address, crossing and POI lists (ADDRE, INTER, POINT, ICODE/ICADM, EV, FRWAY) take the same slots, since the unit draws those lists with the same font; their search keys stay ASCII (`addre_io.fold_key` reads a slot back as its plain letter, `clarion_format.unslot_key`), so the keyboard types ŁÓDŹ as LODZ as before. Signposts keep plain letters (not yet seen drawn with slots). Without `list_letters` the lists, their keys and the work files are as before, `map_letters` or not. The profile is refused with `list_letters` and no `map_letters`. Off unless the profile sets it |
| `card` (option) | with `[build] version_label = true` (off by default) and an `--out` named `XX-NNN-...`: `version_label.py` writes the build's label (`IS-148-` for `IS-148-ZE0-slug.img`) into the 8 characters after "DATA VERSION" in the header of every map file on the card. With another name the build stops before its first step. The Navigation Version screen then shows it after the DATA VERSION range (`IS-148-YEAR`), but only on a base card that carries the one-time getMapVersion patch: run `uv run --with lz4 tools/navgeneral_patch.py patch BASE.img` once by hand (`status` shows whether it is there). Without the patch the label is harmless and the screen shows the year range; the build prints a warning and does not patch. Card only: DATA VERSION is not touched |
| `cws` | writes `cws_url` (and `cws_apn`) from the profile or its local file into `CWS_SYS` on the card, as in generate mode; skipped when neither is set |
| `check` | reads every written file back off the image, runs `card_check.py` on the rebuilt cells, the coarse file and the area's `roads.json` (never on a factory tile; its `parts` rule holds the km outside each level's largest connected part to the profile's `[roads] cut_off_km`, or to the stock card's share; its `road labels` rule fails on a road number the stock card does not write, such as `E 20` or `E 6;E 75` for `E20` and `E6:E75`, and on a `?` in a label; its `class directions` rule fails on a motorway link that runs both ways and on a one-way class-8 street; its `coarse countries` rule fails on a coarse record that lists other countries than its parcel's background record), `card_check.py --base` (the coarse selectors equal the base card's, no tile or coarse parcel outside the cells differs from it, and level 5 runs across every border of a built country the base card's level 5 crosses), `drive_check.py` on the same files, `label_check.py` on the labels the background step drew (each reads as its OSM name, letter for letter, every city and town has its label on each level that names it, each label's type, flags and offset word are ones the stock card has on that level, every airport with an IATA code has its name and icon, and the sea's name keeps as far off land and comes as seldom as on the stock card), `addr_resolve.py` on the rewritten street-search file (every record must land on a point of its own road), `inter_resolve.py` on the intersection file (every crossing on a node both streets share), `point_resolve.py` on the POI file (every place on a link of the rebuilt roads) and `frway_resolve.py` on the motorway list (every entrance and exit in the rebuilt cells is one link of those roads), then `card_verify.py`'s version, index and MMAIN checks; renames the card on a pass. The checks before `card_verify.py` read the finished files and nothing of each other: they run side by side, as many as `[build] jobs` and the free memory allow, each one's output printed whole and in this order, and one that fails stops the build only after all have ended |

## Speeds without maxspeed

A road with no `maxspeed` is timed at an assumed speed. A profile sets its country's in
`[roads.assumed_speeds]`, in km/h, and the road steps (`osm_roads.py --profile`) write it on
each such way. In a build of several countries each takes its own. The sign on the map still
comes from `maxspeed` alone. A profile without the table uses `rd_encode.SPEED_KMH`, the
medians of Iceland's posted roads, for every class.

The table needs `town`, `paved` and `unpaved`. It covers trunk, primary, secondary, tertiary
and unclassified; `class` overrides a class's speeds or adds a class, and links, residential,
`road`, service and track keep their class speeds otherwise. A road is in town where OSM's
zone tag says so (`maxspeed:type`, `source:maxspeed` or `zone:maxspeed`, such as `IS:urban`
and `IS:rural`). Without one it is in town with four or more residential or living streets
within 250 m of its middle, or its middle inside a residential, commercial, industrial or
retail landuse area. A way is judged whole. `untagged_unpaved` lists the classes where a road
with no `surface` tag counts as gravel.

## Roads for 4x4s

With `[roads] avoid_4wd_roads = true` a way tagged `4wd_only=yes` or `recommended` is timed at
30 km/h at most (`rd_encode.AVOID_KMH`), also where a speed is posted, so a route takes it only
where there is no reasonable way round. It stays on the map and stays routable. The sign on the
map and a camera's limit keep the posted speed. It is off unless a profile turns it on, works
with or without `[roads.assumed_speeds]`, and each country of a build follows its own profile.
The local file does not override it: change the profile, or build from a copy of it.

## build_gen_lev.py

```
build_gen_lev.py --config PATH --unit NAME --slug NAME BUILD_DIR [--base IMG] [--what TEXT]
                 [--coast PATH] [--reuse] [--number N] [--partial]
                 [--map-from CARD | --restamp-from CARD]
                 [--roads [--also NAME,NAME] [--to NAME,NAME [--by time]] | --area NAME[,NAME...] [--coarse-graph]]
                 [--write lev|tiles,addr] [--addr-only NAME,NAME]
                 [--landuse lon0,lat0,lon1,lat1 [--landuse-kinds forest,water,...] [--buildings LAYER:CLASS]
                  [--house]]
```

It builds the generated map files into BUILD_DIR, puts them on a fresh copy of the unit's base
card and writes the card's manifest. The card then gets the generated LEV3456R.DAT (old
clusters zeroed), its DRSTR size, MMAIN's level counts summed from every MAPAL001 header, and a
CMP.LST made from the card's own .cmp files.

The manifest covers every file in MAPAL001, REFER001, REFER002, HOUSE001 and the root index
files. Each is one of:

| status | meaning |
|---|---|
| generated | byte-identical to a step's output; the step's command and inputs are listed |
| edited | the base card's file with named fields rewritten by this build |
| leftover | no step produced it |

`--config` names the build's config file (unit table, areas, cells, data paths, card naming),
which build.py writes from the profile. `--unit` picks the DATA VERSION every generated file
carries (config `units.*.version`; the firmware checks it against the one in its own memory)
and the card `build_icode_clean.py` reads its two ICODE001.DAT files from (config
`units.*.icode`). The card is written under CARDS/builds following
`card_naming.build_pattern`, with its manifest beside it, under the number `--number` gives.
A row goes to the top of the cards log (config `cards_log`), status untested; `--what` is its
"what changed" text (default: the slug). `--reuse` skips steps whose inputs, tools and
library versions are unchanged. `--partial` writes the card and its manifest with a .partial
suffix and leaves out the log row; build.py renames them once its check step passes.

`--map-from CARD` writes the map, address and POI files of a finished card onto this unit's
base as they are: nothing is generated, restamped or recompressed, so the source must carry
this unit's DATA VERSION. The ICODE files that number its towns go with them. The target keeps
its own software and settings and gets a refreshed index.

`--restamp-from CARD` does the same with this unit's DATA VERSION: every stamp in those files is
rewritten (packed files are unpacked, stamped and repacked) and the icode step runs on this
unit's ICODE input. That is all that differs between the units' full builds, so one full build
gives the other units' cards.

`--area` builds named areas: every drivable public road in their relations (config `areas`)
into the areas' road cells, with section 4 where they have signposts; coarse roads at levels 3 to 5 in
LEV3456R.DAT; and every address of those municipalities out of the address CSV (config
`data.addresses` and `data.postcodes`, `addr_csv.py`). `--addr-only NAME,NAME` keeps only those
streets in ADDRE; towns and postcodes stay whole.

Before the map steps, the turn restrictions, the coastline and the speed cameras are read off
the OSM extract into BUILD_DIR/osm, each a stamped step written under a temp name and then
moved, so a newer extract reruns them and the same one reuses them. The cameras step runs
`extract_cameras.py` with the boxes of the areas `--area` names (all areas without it):
`highway=speed_camera` nodes and `enforcement` relations. Each device node is a camera, and a
device on an average-speed section gets one camera per direction of travel. No map
step reads the cameras, so a rerun of that step reruns nothing else. `poi_apply.py` writes
them onto the road tiles; a camera with no `maxspeed` takes the speed of the built road
nearest it, its `maxspeed` or else the assumed or class default speed the road links carry
(see Speeds without maxspeed above), and the step records which each camera got. `[build] cameras = false` in the profile
or the local file leaves the step out and the card without cameras.

`--roads` is the older path mode: `gen_roads_path.py` picks the ways between the profile's
`[roads_poc]` streets (`--also` adds whole streets, `--to` a route to each named street, `--by`
how that route is weighed). build.py does not use it.

`--write` names what the assemble step puts on the card (default `lev`); the rest is only
checked against the card.

`--landuse` adds a step that cuts OSM land use (forest, park, lakes; `extract_landuse.py`) to
the box, and the tiles step draws it under the roads. `--landuse capital` names that area's box;
`--landuse area` uses the union of the areas `--area` selects. `--landuse-kinds` narrows the
kinds. `--buildings LAYER:CLASS` adds OSM building footprints in that section-1 layer and class;
it is a trial, since no class for buildings is known on European cards.

`--house` writes the landuse box as HOUSE001 files, the map the unit draws at its building-scale
zoom: merged building blocks, green areas, water and the sea, and buffered road polygons
(`house_encode.py`). Per-file counts land in house/stats.json. Only cells inside a populated
area are written: a place node buffered `--house-city-buffer` metres (default 400), or a
residential, commercial, industrial or retail landuse polygon buffered `--house-landuse-buffer`
metres (default 100).
A layer's shapes of one class are one sub-group whatever their number, as on shipped cards,
where one sub-group holds up to 3,858 buildings; the count is the low bits of a word, not a byte.
With `--house-heights` (`[build] house_heights = true`), each building's floor count is taken
from OSM `building:levels` / `height` tags instead of the uniform `--floors` value.
