# osm2clarion

Builds map cards for Clarion QY7 and QY8 navigation units from OpenStreetMap. These units are
in the Nissan Leaf and e-NV200, and Nissan no longer ships map updates for them.

You need the SD card from your own unit. The build puts the new map on a copy and never writes
to the original.

## Supported units

| Unit | Car | State |
|---|---|---|
| QY8202NA | Leaf 2016-2017, Europe | Tested |
| QY8602NB | Leaf 2018 and later, Europe | Tested |
| QY8202PB | e-NV200, Europe | Tested |
| QY7221NL | Older Leaf, Europe | Tested on one unit and in an emulator |
| North American QY8 | Leaf 2016 and later | Should work now, but only run in the emulator so far. The map, routes and POI search work. Address search doesn't yet, and I haven't checked voice |
| North American QY7 | Older Leaf | Not tried yet |
| Japanese QY7 and QY8 | | Not supported; their cards hold the map in another form |

## What works

| Feature | State |
|---|---|
| Coast, land, roads and road names | Works |
| Town, lake, bay and sea names | Works |
| Route guidance | Works; long routes have had little testing in a car |
| Speed limits and speed cameras | Works |
| Address search and house numbers | Works |
| POI icons and search | Works; places have a phone number where OpenStreetMap does |
| Direction signs | Written to the card, not yet seen on a unit |
| Build number on the map version screen | Works on QY8; a QY7 card still shows the old version |

| Country | Unit | State |
|---|---|---|
| Iceland | QY8 | Works |
| Finland | QY7 | Works |
| Sweden, Norway, Denmark | QY7 | Built on one card with Finland, tried in the emulator only |
| Hawaii (test area) | QY8 | Works in the emulator on a North American card, without address search |
| Other US states | QY8 | Should work with a profile of their own; untested |
| Poland | QY7 | Has a profile |
| Other countries | QY7 | `init` writes a profile; untested |
| Other countries | QY8 | `init` writes a profile; no such card has been driven |

Hawaii is the only US state I have built. Copy `profiles/hawaii.toml` to start another one. On the
mainland a map cell often holds several states, and sometimes part of Canada or Mexico, so expect
to build the neighbours too.

Known bugs:

- On QY7 a route can leave a motorway at an exit and come straight back on.
- In a municipality with no town of its own, a POI can show a nearby town.

## Install

You need macOS or Linux, [uv](https://docs.astral.sh/uv/) and room for the card images. A QY8
card is 16 GB and a QY7 card 8 GB. On APFS, btrfs and XFS a copy takes almost no space at
first; on other file systems a build can hold three full copies at once.

```
git clone https://github.com/albertbm/osm2clarion
cd osm2clarion
uv run python -m unittest discover -s tests
```

uv installs Python 3.12 and the locked library versions. Keep to those: another version of
shapely can change the finished map.

## The base card

Take the SD card out of the unit and copy the whole device, not one partition. Find it with
`diskutil list` on macOS or `lsblk` on Linux.

```
sudo dd if=/dev/rdisk4 of=my-card.img bs=4m      # macOS, rdiskN for diskN
sudo dd if=/dev/sdb of=my-card.img bs=4M         # Linux
chmod a-w my-card.img
```

A QY7 card can be locked with a password, and then `dd` fails. The password is in the unit, and
[LeafSDTools](https://github.com/developerfromjokela/leafsdtools) can show it. See
[QY7-UNIT.md](docs/QY7-UNIT.md).

To see what the image is:

```
uv run tools/cardinfo.py my-card.img
```

A QY8 unit refuses a card whose map files carry another version than the one in its memory, so
the base card has to come from the same type of unit.

## Update a country

This replaces the roads of a country the card already has.

1. Run `uv run build.py init --card my-card.img`. It asks for the country, offers to download
   the OpenStreetMap extract and writes the settings to `local/`. Then it checks your setup and
   prints a build command.
2. Run the command it prints. A country the size of Finland takes hours.
3. Write the finished image to an SD card with an SD card tool. osm2clarion does not write
   cards.

Addresses come from OpenStreetMap, and in some places few are mapped. `init` prints how many it
found.

If the country shares map tiles with a neighbour, `init` stops and names it. The neighbour
would lose its roads in those tiles, and its address, crossing and POI search. You can go on
with `--allow-neighbour CODE`, or build both countries as below.

An e-NV200 card also needs the consent tool from
[nissan-nav-tools](https://github.com/albertbm/nissan-nav-tools). `init` asks for it.

## Build Iceland

Iceland is not on the original card, so its map is built from scratch.

1. Download `iceland-latest.osm.pbf` from [Geofabrik](https://download.geofabrik.de/europe/iceland.html),
   the address register `Stadfangaskra.csv` from HMS (fasteignaskra.is) and the postcode list
   from Pósturinn (postur.is). [ADDRESS-IMPORT.md](docs/ADDRESS-IMPORT.md) has the formats.
2. Copy [examples/iceland.local.toml](examples/iceland.local.toml) to `local/iceland.toml` and
   fill in the three paths under `[data]`.
3. Build. The file name has to have this form, with `ZE0` (Leaf to 2017), `ZE1` (Leaf from 2018)
   or `ME0` (e-NV200) in it:

```
uv run build.py --profile iceland --base my-card.img \
    --out cards/builds/IS-001-ZE1-iceland.img --work work/ZE1
```

It takes 10 to 40 minutes. To put the same map on another type of unit, which takes about a
minute, use that unit's own base card:

```
uv run build.py --profile iceland --base my-ZE0-card.img \
    --out cards/builds/IS-001-ZE0-iceland.img --work work/ZE0 \
    --restamp-from cards/builds/IS-001-ZE1-iceland.img
```

European units ignore a GPS position west of 20° W, and most of Iceland is west of it. The map
draws, but the car does not show until the unit's own memory is patched. That patch is not in
this repository.

## Build Finland

Finland's addresses can come from the national register, Ryhti, which has far more of them than
OpenStreetMap. The download is about 3.9 million rows.

```
uv run tools/addr/pull_ryhti.py build/ryhti-finland.csv 19.0 59.7 31.6 70.1
uv run build.py --profile finland --area finland --base my-card.img \
    --osm finland-latest.osm.pbf --out out/finland.img --work work/finland
```

`--area jyvaskyla` builds one town and is a quicker first try. Postcode search still reads the
original data and is untested.

## Several countries on one card

List them in a file. Roads are joined at the borders, and each country gets its own search.

```toml
base = "my-card.img"
store = "work/store"

[[country]]
profile = "finland"
area = "finland"
osm = "finland-latest.osm.pbf"
addresses = "build/ryhti-finland.csv"

[[country]]
profile = "sweden"
osm = "sweden-latest.osm.pbf"
```

```
uv run build.py --recipe nordic.toml --out out/nordic.img
```

Paths are read from the folder the file is in. The finished parts are kept in `store`, so a
build that stops goes on where it left off.

## Options

| Option | What it does |
|---|---|
| `build.py doctor` | checks the tools, disk space, base card and input files, and builds nothing |
| `--work DIR` | where the generated files go |
| `--list` | prints the build steps |
| `--only STEP` | runs one step |
| `--from STEP` | runs from one step to the end |
| `--replace` | replaces a finished card of the same name (not for Iceland, where you use the next number) |

`uv run build.py --help` has the rest.

A card is called `NAME.img.partial` until every check has passed.

## Before you use a card

Keep the original card as it was, so you can put it back. If you can, try the new image
in an emulator first, with a dump of your own unit's memory. That shows whether the unit takes
the card and draws the map. Guidance and the car's position still need a drive.

## Limits

- Outside the built countries the card keeps its old map.
- Building outlines show only in built-up areas.
- North of about 60° the widest views look stretched east to west, as on the original card.

## Docs

| File | What |
|---|---|
| [BUILD-STEPS.md](docs/BUILD-STEPS.md) | what each build step does |
| [ADDRESS-IMPORT.md](docs/ADDRESS-IMPORT.md) | address sources, and how to add one |
| [FORMAT.md](docs/FORMAT.md) | card files, tiles and index |
| [GEOMETRY.md](docs/GEOMETRY.md) | the records inside a tile |
| [LEVEL5.md](docs/LEVEL5.md) | the wide zoom levels |
| [ROAD-CLASSES.md](docs/ROAD-CLASSES.md) | how OSM roads become road classes |
| [REFER-FILES.md](docs/REFER-FILES.md) | the search files on QY7 cards |
| [QY7-UNIT.md](docs/QY7-UNIT.md) | what a QY7 unit checks when it starts |
| [BUILD-LOG.md](docs/BUILD-LOG.md) | how the format was worked out |

## Licence

The code is GPL-3.0-or-later. A map built from OpenStreetMap is under the ODbL 1.0, and the
address registers have their own terms. A finished card also holds the original commercial data,
so don't share it. See [LICENSES.md](LICENSES.md), and [CONTRIBUTING.md](CONTRIBUTING.md) if you
want to help.
