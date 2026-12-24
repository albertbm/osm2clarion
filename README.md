# osm2clarion

Builds map cards for Clarion QY7 and QY8 navigation units from OpenStreetMap, from 640 km
down to building scale (25 m). Nissan no longer ships map updates for these units.

Tested on QY8 units in the Nissan Leaf 2016-2019 (QY8202NA, QY8602NB, QY8600NE) and the
Nissan e-NV200 (QY8202PB), European and US market. QY7 cards (QY7221NL) have run in an
emulator and on one unit. The format is undocumented; [docs/](docs/) was measured off 2014
and 2017 European cards. No card data ships here.

Japanese units are not supported, QY7 or QY8. Their cards hold the map as one large file
instead of tiles.

## Status

| Feature | State |
|---|---|
| Coast, land, roads, road names | Works |
| Route guidance | Works; long routes are tested in the emulator, not yet in a car |
| Roundabouts | Works |
| Speed-limit signs | Works |
| Speed cameras | Works |
| Address search and house numbers | Works |
| House numbers drawn along streets | Works |
| POI icons and search | Works with bugs: in a municipality with no town of its own, a POI can show a nearby town |
| Names on unnamed ramps | Works |
| Link code 3 on slip roads (connector rule) | Works |
| Slip-road guidance calls on a city expressway | Works |
| Junction pictures on unmarked roads | Works; the unit's own angle rule picks them, as on factory cards |
| Level-2 edge triples at tile edges, and the next level-1 node along a link | Built and checked, not yet driven |
| Both sides of a short split road | Built and checked, not yet driven |
| Link codes kept apart in shapes and the coarse graph | Built and checked, not yet driven |
| POI search keys: Greek and Cyrillic (QY8), the factory's spelling of non-Latin-1 letters (QY7) | Built and checked, not yet driven |
| House numbers on same-name streets and on links shared by two municipalities | Built and checked, not yet driven |
| Signposts | Built and checked, not yet driven |
| Lake, fjord and river names | Not built |
| The card's own map version on screen | Not working |

Checking tools: `tools/card_check.py` holds its limits to what the factory cards measure.
`tools/drive_check.py` routes only where one-way bits and turn bans allow. `tools/diag/junction_view.py`
lists a card's junctions by arm type, and `tools/diag/crossing_type.py` is a hand port of the
unit's crossing classifier.

Addresses come from a national register's CSV or from the OSM extract's `addr:*` tags. There
are readers for Iceland's register (Staðfangaskrá) and Finland's (Ryhti); another register
needs its own reader in `tools/addr/addr_sources.py`. See
[ADDRESS-IMPORT.md](docs/ADDRESS-IMPORT.md).

Iceland is a country added to a card that lacked it. Finland replaces the roads of one town,
or of the whole country, on a card that already has it. Updating a whole country is untested.
Poland is the third example. An area build can also replace the card's old woods, water, towns
and labels with ones drawn from OSM.

## Install

- [uv](https://docs.astral.sh/uv/). `uv run build.py` makes a `.venv` with Python 3.12 and
  the shapely and osmium versions in `uv.lock`, and every step runs under it. Another shapely
  can move a point and change the card's bytes, so use the locked versions.
- macOS or Linux. On APFS (macOS), btrfs or XFS a card copy shares blocks with its base and
  costs almost nothing; elsewhere each copy is a full 16 GB.
- Disk: an Iceland build needs about 1 GB in `--work` plus the card (16 GB), and up to three
  card copies at once where copies cannot share blocks. Finland needs 4.6 GiB in `--work`
  and 7.4 GiB for the card.

```
git clone https://github.com/albertbm/osm2clarion
cd osm2clarion
uv run python -m unittest discover -s tests
```

## Check your setup

Run this before a first build. It reads your files and runs nothing else:

```
uv run build.py doctor --profile iceland --base BASE-CARD.img --out cards/builds/IS-001-ZE1-iceland.img
```

Each check prints one line: OK, WARN or FAIL. A WARN is a build that runs but loses
something. A FAIL is a build that stops, or makes a card the unit refuses. Every WARN and FAIL
comes with a line saying what to do, and the exit code is 1 when anything fails. It checks:

- the tools: Python, the pinned libraries, `uv`, and the consent tool a unit's local file names;
- free space in the work and output directories, against the card size and the profile's work
  files;
- the base card: it is a whole-card copy, from the right series (QY7 or QY8), the right
  generation of unit, and carries the map version the profile builds for;
- the OSM extract: it is a readable `.osm.pbf`, how many days old it is, and whether its
  bounding box covers the profile's areas;
- the address, postcode, coastline and turns files, and whether `cws_url` is set. Without
  `cws_url` the card's CARWINGS and charging-station update still points at Nissan's server,
  which is gone. Both build modes write it to the card in their `cws` step, so with `cws_url`
  set the base card must hold `CWS_SYS`; a build stops at its start when it does not.

It takes the flags a build takes, with the same profile and local file: `--profile`, `--base`,
`--out`, `--work`, `--osm`, `--area` and `--local`. `--unit ZE1` names the unit when `--out` does
not (`--unit ZE1,ZE0` checks each unit's base from the local file). `--max-age DAYS` sets when an
extract counts as old (90 by default). A profile can set `[build] work_gb` for what its work
directory needs, and `app = "G214ELNI.062"` under a `[units.NAME]` table to check the base
card's app version too.

To see what one card image is, without a profile:

```
uv run tools/cardinfo.py BASE-CARD.img
```

It prints the series, the generation (G214 for ZE0, AZE0 and e-NV200, G218 for ZE1), the
app version the unit prints on a mismatch, the market, the map database and DATA VERSION,
whether it is a stock-size card and how much room is free on it. Add `--profile NAME` to see
which of the profile's units the card can be the base of. Japanese cards are named as such
and are not supported.

## The base card

Every build starts from a full image of a card that runs in your unit. The build reads it and
never writes it. The image holds the unit's software and the factory map database, which is
licensed data: keep it to yourself.

To make one, take the SD card out of the unit, put it in a reader and copy the whole device,
not a partition. Find the device with `diskutil list` (macOS) or `lsblk` (Linux), then:

```
sudo dd if=/dev/rdisk4 of=IS-000-ZE1-base.img bs=4m      # macOS, rdiskN for disk4
sudo dd if=/dev/sdb of=IS-000-ZE1-base.img bs=4M         # Linux
```

Keep the image read-only (`chmod a-w`) and keep the card itself as it was.

The unit checks every map file's DATA VERSION against the one stored in its own memory, and
refuses a card that does not match. A build stamps the version that the profile's
`[units.UNIT]` table gives, so the base card must come from a unit of that type with that
version. The Iceland profile knows `14/11/17/01` (ZE0, 2014 database) and `17/09/01/01`
(ZE1 and ME0, 2017 database). To see what a base carries:

```
uv run tools/card_verify.py --card IS-000-ZE1-base.img --version 17/09/01/01
```

Only the `version` line matters for a base card; it passes when every stamp matches.

## Quickstart: update a country

You need a dump of your unit's card (see [The base card](#the-base-card) for `dd if=`, and
keep the image read-only), a QY7 card ideally, and a country that has its own Geofabrik
extract.

1. Dump the card to an image: `sudo dd if=/dev/rdisk4 of=my-card.img bs=4m` (macOS) or
   `sudo dd if=/dev/sdb of=my-card.img bs=4M` (Linux).
2. `uv run build.py init`. It reads the image, asks for the country, offers to download
   the extract, lists the cells it will rebuild and writes `local/COUNTRY.profile.toml` and
   `local/COUNTRY.toml`. Every question has a flag; `--yes` takes the defaults.
3. `uv run build.py doctor --profile local/COUNTRY.profile.toml --base my-card.img --out
   out/COUNTRY.img --local local/COUNTRY.toml --osm EXTRACT`. `init` runs these checks once
   at its end, and every build runs the quick ones at its start; `--no-doctor` skips both.
4. Run the build command `init` prints. It takes hours for a country the size of Finland.
5. Write the finished image to an SD card with a card tool such as the
   LeafSDTools companion. osm2clarion does not
   write cards.

Everything `init` writes goes in `local/`, which git ignores. `profiles/` holds only profiles
that were driven. To use an extract you have, pass `--osm FILE`; to see what `init` would do
without a download, pass `--index` with a saved Geofabrik `index-v1.json`.

Limits, as they stand:

- A rebuilt cell loses every road in it, the neighbour's too. When a country shares cells
  with another, `init` refuses and names the neighbours. `--allow-neighbour CODE` goes on
  anyway, and the neighbour's land in those cells has no roads until extract merging exists.
  The check compares areas, not roads, so a sea overlap counts too.
- Only QY7 updates have been driven, and only Finland. A QY8 update is marked untested and the
  build says so.
- Addresses come from the extract's `addr:*` tags. `init` prints how many buildings have
  one. Only Iceland and Finland have a register reader, and `init` does not use it yet.
- An e-NV200 (ME0) card also needs the consent tool of
  [nissan-nav-tools](https://github.com/albertbm/nissan-nav-tools). `init` asks for its path
  on such a card and prints the command to run on the finished image.

Iceland and Finland below are the two worked examples: Iceland adds a country to a card that
lacked it, with hand-made profiles and registers; Finland replaces the roads of a country the
card already has.

## Build a card

One command builds every card. The profile in `profiles/NAME.toml` holds everything that
differs between regions: the areas, the cells, the units and their DATA VERSION, what gets
written, and where the data files are. `[build] mode` picks the chain.

```
uv run build.py --profile NAME --base BASE-CARD.img --out OUT.img [options]
```

| Option | What |
|---|---|
| `--work DIR` | where generated files go (default `build/` and the name of `--out`); a rerun reuses the steps whose inputs did not change |
| `--osm FILE` | the OSM extract, instead of the profile's `pbf` |
| `--area A,B` | build only these `[areas.NAME]` tables; area mode takes exactly one |
| `--local FILE` | Iceland: the local file (see below) |
| `--list` | print the steps |
| `--only STEP` | run one step |
| `--from STEP` | run from one step to the end |
| `--what TEXT` | Iceland: the description for the card's row in the cards log |
| `--prev IMG` | Iceland: an earlier card the check step compares against |
| `--stage DIR` | Iceland: where the POI steps keep their in-between images (default `WORK/stage`) |
| `--write GROUPS` | Iceland: what the cards step writes onto the card, overriding the profile's `[build] write` |
| `--map-from CARD` | Iceland: copy the map of a finished card with the same DATA VERSION onto this unit's base |
| `--restamp-from CARD` | Iceland: the same for a card with another DATA VERSION; every stamp is rewritten |
| `--units A,B,C` | Iceland: one card per unit in one command; the first in full, the rest restamped from it (below) |
| `--addr-area NAME` | Finland: write street search for this smaller area only, inside the roads of `--area` |
| `--addresses CSV` | Finland: the register CSV, instead of the profile's `[data] addresses` |

Each step prints the command it runs, so a step can be repeated by hand. The card is written
as `OUT.img.partial` and renamed to `OUT.img` only after the check step passes. A failed card
stays at `.partial`.

Paths and values that belong to one machine go in a local file, merged over the profile table
by table. The profile's `[build] local` names it (`local/NAME.toml`, ignored by git), and
`--local FILE` overrides that. Relative data paths are read from the repository root. Generate
mode reads its data, unit, area, dealer, POI and address tables; area mode reads `[build]`,
`cws_url` and `cws_apn`. The build prints a note for anything in the file it does not read.

### Iceland (QY8, generate mode)

The card is built from scratch on the unit's base card: background, land use, roads with turn
restrictions, the coarse file with its graph, the building-scale map, addresses and POI icons
for every `[areas.NAME]` table.

1. Download `iceland-latest.osm.pbf` from download.geofabrik.de (Europe, Iceland).
2. Download the address register, `Stadfangaskra.csv`, from HMS (fasteignaskra.is, open
   data), and the postcode list from Pósturinn (postur.is) saved as `;`-separated CSV with
   the postcode in the first column and the town in the second.
3. Copy [examples/iceland.local.toml](examples/iceland.local.toml) to `local/iceland.toml`,
   or anywhere and pass `--local`, and fill in the three paths in `[data]`.
4. Build. `--out` must be `CARDS/builds/IS-NNN-UNIT-SLUG.img`: the unit (`ZE0`, `ZE1` or
   `ME0`) and the slug come from the name, `CARDS` is two directories up (made when missing),
   and the cards log there (`CARDS/CARDS.md`) gets a row once the card passes its check.

```
uv run build.py --profile iceland --base IS-000-ZE1-base.img \
    --out cards/builds/IS-001-ZE1-iceland.img --work work/ZE1
```

A full build takes 10 to 40 minutes; most of it is the building-scale map.

The three units share the map. Once one card is built, the other units' cards take a minute:

```
uv run build.py --profile iceland --base IS-000-ZE0-base.img \
    --out cards/builds/IS-001-ZE0-iceland.img --work work/ZE0 \
    --restamp-from cards/builds/IS-001-ZE1-iceland.img
```

`--units` runs that chain for you. The first unit is built in full, from `--base` or its
`[units.NAME] base` in the local file; every later unit is restamped from that card on its own
`[units.NAME] base`. `--out` takes `{unit}` (or any name with the unit between hyphens), so the
cards share their number and slug:

```
uv run build.py --profile iceland --local local/iceland.toml --base IS-000-ZE1-base.img \
    --units ZE1,ZE0,ME0 --out cards/builds/IS-001-{unit}-iceland.img --work work
```

`--work` is then the parent of one directory per card (default `build/` and each card's name).
Each card is a separate `build.py` run with its own check and manifest, and the run stops at the
first failure. `--map-from`, `--restamp-from`, `--from`, `--only`, `--stage`, `--prev` and `--list`
are for one card and are refused with `--units`.

`--restamp-from` rewrites the DATA VERSION, so it serves a unit on another database (ZE1 to
ZE0). `--map-from` copies the files as they are and refuses a source with another version
(ZE1 to ME0). Both keep the target's own software and settings.

The unit must also accept a car position west of 20 W first; see the shipment bound below.

### Finland (QY7, area mode)

The base card keeps its own map. The roads are stripped from the area's tiles and the coarse parcels over them, and the
roads of one town, or of all Finland, are rebuilt from OSM. Every other tile, and the coarse
parcels outside the area, stay as the card shipped them. For a stock European Clarion QY7221NL card
(2014 database), Geofabrik's `finland-latest.osm.pbf` and a Ryhti address CSV at
`build/ryhti-finland.csv`, made with `tools/addr/pull_ryhti.py` (see
[ADDRESS-IMPORT.md](docs/ADDRESS-IMPORT.md)). `profiles/finland.toml` has two areas:
`jyvaskyla` (one town) and `finland` (the whole country).

```
uv run build.py --profile finland --base STOCK-CARD.img \
    --osm finland-latest.osm.pbf --out NEW-CARD.img --work work/finland --area finland
```

`--area NAME` is required because the profile lists two. A further area is one more
`[areas.NAME]` table: its OSM relations, the tile cells it sits in, and a bbox. The `[grid]`
cells are left out of the profile: build.py takes every tile on the base card that the
`[grid]` boxes touch.

Limits of the Finland card:

- Roads exist only inside the built area: one town, or Finland. Elsewhere in Europe the card
  draws the map but no roads, and cannot route.
- Street search works for the built area only: Finland's street file is rewritten from the
  Ryhti addresses inside it. Each address goes under the kunta and settlement where the
  card's factory street file has that street (`tools/addr/settle.py`); an area that sets
  `[areas.NAME] municipality` puts every address under that row instead. Not yet confirmed
  on a unit.
- Finland's intersection and POI search are rewritten from the rebuilt roads.
- Postcode search, and every other country's address search, still read the factory data,
  which points at roads that are now gone. They are likely to crash.
- Routes and guidance have been tried on a QY7 unit.
- Setting a destination near Oulu crashes the unit. Not fixed.

## Try a card before the car

A card image can be booted in a QEMU-based emulator of the Clarion unit before it goes into a
car, with the unit's own NAND dump. That is the cheap way to see whether the unit accepts the
card and draws the map. Address search and the car position need a real GPS feed or a drive,
so the final test is on the unit.

## The 20 W shipment bound

The unit's firmware drops any GPS position outside its shipment area. On European units that
is longitude -20 to 68. Outside it, the map draws but the car never appears, and Adjust
Current Location fails too. Iceland lies west of -20, so an Iceland card needs the unit's
firmware patched: a table in the navigation program on the unit's NAND flash. Finland and the
rest of Europe lie inside the bound and need no patch.

The patch is a separate step, not in this repository. It needs a dump of the unit's NAND, the
table edited, and the dump written back.

## Profiles

One TOML per region in `profiles/`. `uv run tools/clarion_profile.py iceland` prints what the
tools will read. The keys are explained in comments in `profiles/iceland.toml` and
`profiles/finland.toml`.

## Limits

- Stand-alone Iceland cards are built from scratch, own tiles and own coarse file. Adding
  a country to a card that already carries others is untested; the coarse file is written
  fresh, not merged into what is there.
- Building outlines (25 m scale) are only drawn in populated areas: near a place node or
  residential, commercial, industrial or retail landuse. A house out in the open country
  gets no shape even where OSM has its footprint.
- North of about 60° the 640-160 km views look stretched east-west, as on factory cards.

## Docs

| File | What |
|---|---|
| [FORMAT.md](docs/FORMAT.md) | card files, tile grid, tile header, index |
| [GEOMETRY.md](docs/GEOMETRY.md) | tile records, section by section |
| [BUILD-LOG.md](docs/BUILD-LOG.md) | how the format was worked out: what the unit accepted and refused |
| [BUILD-STEPS.md](docs/BUILD-STEPS.md) | what each step of the Iceland chain writes, and the options behind it |
| [ROAD-CLASSES.md](docs/ROAD-CLASSES.md) | road widths and the OSM mapping |
| [LEVEL5.md](docs/LEVEL5.md) | the coarse levels |
| [ADDRESS-IMPORT.md](docs/ADDRESS-IMPORT.md) | addresses: the register reader and the shape another source needs |
| [REFER-FILES.md](docs/REFER-FILES.md) | `COORD001`, `ZIPFR001`, `FRWAY`, the second `ZCODE` layout and the `ICADM` tier table, measured on two 2011 QY7 cards |
| [QY7-UNIT.md](docs/QY7-UNIT.md) | what a 2011 QY7 unit checks at start, and how a card from another market is made to run on it |

## Licence

Code: GPL-3.0-or-later ([LICENSE](LICENSE)). Maps built from OSM: ODbL 1.0. Finnish
addresses from Ryhti: CC BY 4.0, "Lähde: Syke Ryhti". Factory card data: commercial, not
covered. Details in [LICENSES.md](LICENSES.md); tests and what not to
commit in [CONTRIBUTING.md](CONTRIBUTING.md).
