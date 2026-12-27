<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# Addresses: bring your own source

`addre_io`, `zcode_io` and `icode_io` write an address database onto a card.
`tools/addr/addr_csv.py` reads the rows. `[addr] source` in the profile picks where they come
from: `"register"`, a national address register's CSV at `[data] addresses` in the layout
`[addr] register` names, or `"osm"`, the `addr:*` tags of the OSM extract.

| source | register | reads | from |
|---|---|---|---|
| `register` | `stadfangaskra` | Iceland's address register | `[data] addresses`, `[data] postcodes` |
| `register` | `ryhti` | a CSV pulled from Finland's Ryhti open_address service | `[data] addresses` |
| `register` | `kartverket` | Norway's address register from Kartverket, in the Ryhti CSV's columns | `[data] addresses` |
| `register` | `dar` | Denmark's address register (DAR), in the Ryhti CSV's columns | `[data] addresses` |
| `osm` | | `addr:*` tags on nodes, closed ways and multipolygon relations | `[data] pbf` |

```toml
[addr]
source = "register"
register = "ryhti"

[data]
addresses = "build/ryhti-finland.csv"
```

Iceland, Finland, Norway and Denmark read their registers. `tools/addr/register_csv.py`
turns Kartverket's "Matrikkelen - Adresse" CSV (EPSG:4258, CC BY 4.0, credit "Kartverket") and
OpenAddresses' copy of DAR (`dk_addresses.csv`, CC BY 4.0, credit "Klimadatastyrelsen") into
that CSV. DAR's rows name no kommune; the build takes it from the OSM boundary that holds the
address. The older single key, `format = "osm"` or
`format = "<register>"`, still reads; a table may not set both. Another country needs one
more reader that gives the same rows. The flat shape below describes what such a reader has
to deliver.

## The shape

One row per address, country code, up to four administrative levels (outermost
first, blank where the country has fewer), street, house number, suffix,
postcode, latitude and longitude:

```
country_iso,level1,level2,level3,level4,street,number,suffix,postcode,lat,lon
352,Höfuðborgarsvæðið,Reykjavík,,,Kirkjustræti,14,,101,64.14667,-21.94025
```

Levels run outermost first and may be blank. The ladder's depth is whatever the
data has, not a fixed set of names: Andorra is 3 deep, the UK 4, Italy 5, and
`df[0x49]` has to match. Calling the columns `level1..n` rather than `region`,
`province` and `city` keeps the shape out of the business of deciding what a
country's divisions are called.

Coordinates are per address and required. A source with none needs a join
against road geometry first - the caller's problem, not this repo's.

The tier labels themselves can't come from the rows. The ISO entry carries
seven slots of text - `COUNTRY / PARROQUIA / SETTLEMENT` for Andorra,
`COUNTRY / REGION / PROVINCE / COMMUNIONE / BUILT-UP AREA` for Italy - and the
unit shows them as given, so they're a small config beside the address rows,
not something derived.

## Source 1: a CSV

Iceland's own source is Staðfangaskrá, the national address registry (CSV,
plus a `;`-delimited `postnumeraskra` file mapping postcodes to towns). The
columns that matter: `HEITI_NF` (street, nominative case), `HUSNR` (house
number), `BOKST` (letter), `POSTNR` (postcode), `SVFNR` (municipality code),
`N_HNIT_WGS84` / `E_HNIT_WGS84` (lat/lon). `tools/addr/addr_csv.py` reads it, and
`tools/addr/build_addr_area0.py` turns the rows into `ADDRE`, `ZCODE` and `POINT`
records through `addre_io.py`.

HMS (Húsnæðis- og mannvirkjastofnun) publishes `Stadfangaskra.csv` as open data on
fasteignaskra.is. The postcode list comes from Pósturinn (postur.is); save it as
`;`-separated CSV, postcode in the first column and town in the second.

A different country's registry will have different column names but the same
shape: street, number, postcode, town or municipality, coordinates. Map those
columns to the row above and the writers don't care where the data came from.

## Source 2: OSM

`source = "osm"` reads `addr:street` and `addr:housenumber` (and `addr:postcode`,
`addr:city` where present) from the pbf, inside `[addr] box`. A house number such as
`12a` or `12 A` splits into number 12 and letter A; a range keeps its first number. The
containing administrative boundary at `admin_level=8` supplies the municipality's `ref`
or its name; `[addr] admin_level` names another level (Poland's gmina is 7, written
`gmina X` in OSM and `X (GMINA)` or `X` on the card). `towns()` takes the town written most often beside each postcode.

The Overpass queries below give the same rows for a place you have no pbf for.

Addresses tagged `addr:street` + `addr:housenumber` on nodes, ways or
relations give the same rows without a national source. An Overpass query for
one area:

```
[out:json];
area["name"="Reykjavík"]->.a;
(
  node["addr:street"]["addr:housenumber"](area.a);
  way["addr:street"]["addr:housenumber"](area.a);
  relation["addr:street"]["addr:housenumber"](area.a);
);
out center tags;
```

or by bounding box instead of a named area:

```
[out:json];
(
  node["addr:street"]["addr:housenumber"](64.08,-22.05,64.20,-21.65);
  way["addr:street"]["addr:housenumber"](64.08,-22.05,64.20,-21.65);
  relation["addr:street"]["addr:housenumber"](64.08,-22.05,64.20,-21.65);
);
out center tags;
```

`out center tags` gives a way or relation's centre point along with its tags,
which is enough to fill the row above (`addr:street`, `addr:housenumber`,
`addr:postcode`, `addr:city`, and the centre for lat/lon). The same tags can be
read offline from a local `.osm.pbf` with `osmium`, for an area too large for
one Overpass call.

## Source 3: Ryhti (Finland)

`register = "ryhti"` reads a CSV of Finland's building addresses. The data is from Syke's
Ryhti service (`open_address` at
`paikkatiedot.ymparisto.fi/geoserver/ryhti_building/ogc/features/v1/`), licensed CC BY 4.0;
credit "Lähde: Syke Ryhti" (see LICENSES.md). The columns are `street`, `street_swe` (the
Swedish name where the municipality has one), `number`, `number2` (end of a range), `letter`,
`letter2`, `postcode`, `town`, `municipality` (three digits, becomes `svf`), `lat` and `lon`,
with `address_key` and `building_key` kept for reference. The service returns WGS84 and no
reprojection is needed. Rows with no street or number are skipped.

`tools/addr/pull_ryhti.py OUT.csv LON_MIN LAT_MIN LON_MAX LAT_MAX` pulls a box. The whole
country (`19.0 59.7 31.6 70.1`) is 3.9 million rows, about 780 requests made one after
another; a stopped pull starts again at its last whole page, and a failed request is retried.

## A factory card with one rebuilt area (QY7)

An area-mode card keeps the factory area tree and postcode file, so there is no ICODE or
ZCODE to write (unless `[addr.tree]` writes the tree anew: see the `icode` step in
[BUILD-STEPS.md](BUILD-STEPS.md)). `tools/addr/build_addr_country.py` rewrites the country's `ADDRE` from the
addresses inside the area's relations. With `[build] inter` and `[build] point`,
`build_inter.py` and `build_point.py` also rewrite its `INTER` and `POINT` files from the
rebuilt roads. The `ADDRE` file is built like this:

- with `[areas.NAME] municipality`, the ladder is the row it names one level above the
  deepest tier of the card's own `ICODE001.DAT`, plus the settlement under it that the
  address's town names. An address whose town is no settlement row goes to the settlement
  named like the municipality;
- without one, as both areas of the Finland profile are, each address goes to the kunta its
  municipality number names (the OSM boundary with that `ref`, on its Finnish or Swedish
  name; a kunta merged away since the card was made is picked by the nearest factory
  record, also one whose name another municipality still has, as Os, Bø, Sande and Lardal
  in Norway), then to the settlement where the factory file has the street: the only one, or
  the one of the nearest record of that name. A street the factory never had takes the
  settlement of the nearest factory record in the kunta, which gives the factory's answer
  for 92.7% of a held-out sample. `tools/addr/settle.py` has the rules;
- a Ryhti row with a Swedish name as well is found under both names, as the factory file
  lists MANNERHEIMINTIE and MANNERHEIMVÄGEN. The factory labels such a road
  `MANNERHEIMINTIE:MANNERHEIMVÄGEN`; ours carry OSM's `name` alone, so the name not on the
  label gets the same rows on the same links as the one that is. `addr_other_language.json`
  lists those names, and `other_names.json` tells `addr_resolve.py` which label each may
  lie on;
- a street gets one row per road link with the house numbers along it, as
  `--house-ranges ALL` writes for Iceland, or a plain row when it has no numbers. A row
  holds both sides of its link, the right side first, each as the number at the link's
  first end and the number at its last. That is the factory's layout, read off the Finnish
  files of the 2014 QY7 and QY8 cards;
- a side of a row takes every number from its lowest to its highest, so a row must not
  reach over the numbers of the next link. A filled number stops at another link's houses;
  one that lands beside houses of the other parity crosses the road or is left out; and a
  link whose two ends of the numbering share a side (a ring road, a cul-de-sac's end)
  gets them one to a side. The factory writes that last form on 14.7% of Denmark's rows.
  `addr_resolve.py` fails a file with over 6.2% of its numbers on two links;
- a row runs from one junction to the next. Where a parcel line cuts the link, the row
  goes on in the next parcel behind a hop group (0x40 north, 0x50 east, 0x60 south, 0x70
  west). The factory does not end a row on the line (8 of 10,903 two-group rows under
  Jyväskylä do). An earlier Finland card did, and its street search could not find
  SARPATINTIE, whose two rows both stopped there. A link that cannot be followed over the line is left out and
  listed in `addr_skipped.json`;
- a street with no road of its name in the rebuilt tile is left out (`addr_skipped.json`);
- the file is the card's own layout. A QY7 card's is described at the top of `addre_io.py`.

Street search outside the area then finds nothing, where the factory file pointed at roads
the build removed. `build.py --area finland --addr-area jyvaskyla` builds the whole country's
roads with one town's street search, for testing the search on a small file.

For a country-wide address build, the `check` step compares the ADDRE ladders against
the base card after resolving their road references. It allows a rise in empty city
scopes of up to 5% of the base's scope count and requires every base municipality
prefix to retain streets. Where the road set cannot reach a municipality row, `[addr]
scope_lost_rows` is the number of base street rows such rows may hold between them
(Denmark: 2, for Christiansø, which takes no cars). To compare two existing images, run
`uv run python tools/addr_scope_check.py IMAGE --base BASE --iso N`.
