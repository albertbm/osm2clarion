<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# Design: `build.py init`

A wizard for someone with a Clarion unit, a dump of its card and no knowledge of this repo.
It ends with a card image. Writing the image to an SD card is the LeafSDTools companion's
job and stays out.

The wizard writes a local TOML and, if the profile is new, a generated profile. It runs no
build itself unless the user says so. Everything it detects, it shows before it uses it.

## 1. What the user goes through

| # | Step | Asked | Detected |
|---|---|---|---|
| 1 | Card image | Path to the dump | `cardinfo`: series (QY7/QY8), generation (G214 ZE0 family, G218 ZE1), app, market, DATA VERSION, map database, tile list. Refuses Japanese cards, partial dumps, and a path that is a device |
| 2 | Country | Which country to update or add | Guess from the card's market and the country list on the card (the unit's ICODE table). The user confirms or types an ISO code |
| 3 | Mode | Nothing, unless unclear | Update if the card already has roads for that country, add if its cells hold no roads of it (section 3) |
| 4 | Extract | Download now? Or path to a `.osm.pbf` | Geofabrik name from the ISO code, size, free disk, extract age. `doctor`'s extract check runs on a given file |
| 5 | Cells and areas | Show the cell list and the neighbours the rebuild touches; ask yes/no | Cells from the extract's bbox and the card's tiles (`clarion_profile.cells_for`). Areas from admin relations in the extract |
| 6 | Addresses | OSM tags (default) or a register file | Share of buildings and roads with `addr:*` in the extract, shown as a number. A known register for the country is named with its licence |
| 7 | Server URL | CARWINGS URL, or skip | Whether `cws_url` is set; explains the old URL is dead |
| 8 | Consent tool (ME0 only) | Path to the consent command | Whether the unit family needs one |
| 9 | Output | Output folder and work folder | Free space against the card size and the work estimate; whether the filesystem shares blocks |
| 10 | Review | Confirm | Prints the two files it will write and the exact `build.py` command |
| 11 | Preflight | Nothing | `doctor` on the result; stops on FAIL |
| 12 | Build | Start now? | Runs `build.py`; progress and resume are a later feature. Ends by printing the image path and its `card_verify` result |

The wizard must be re-runnable. It reads an existing local TOML and offers its values as
defaults. A `--yes` flag takes every default, for scripts. All prompts have a flag.

## 2. What a profile holds, and what can be generated

Parts of `profiles/iceland.toml` and `profiles/finland.toml`, by origin:

| Part | Example | Source |
|---|---|---|
| `name`, `description`, `country` | `country = 352` | Generated. ISO 3166 numeric from the user's choice |
| `format` | `"x08-02"` (QY7) | Generated from `cardinfo` series |
| `[build]` flags | `mode`, `sec4`, `signposts`, `inter`, `point`, `coarse_graph` | Generated from a fixed default set per series. QY8 and QY7 have different defaults. The flags are tested only on Iceland (QY8) and Finland (QY7) |
| `[source] osm` / `[data] pbf` | `build/finland-latest.osm.pbf` | Generated from the download step |
| `[grid] cells` | `B58R050R` ... | Generated. Derived from the bbox and the tile list on the base card. `build.py` already does this when `cells` is left out |
| `[grid] bbox`, `boxes` | Finland's two boxes (mainland, Aland) | Partly. The extract header gives a bbox. Dropping empty sea (Finland's boxes leave out the cells west of 20 E) needs land polygons. Without them the wizard keeps the full bbox and the rebuild covers a few empty cells |
| `[areas.NAME] relations`, `bbox` | `relations = [54224]` | Generated. The country relation is in the extract (`boundary=administrative`, `admin_level=2`). Sub-areas (Iceland's 12 regions) are optional and only help resumable builds |
| `[areas.NAME] cells` | Per area | Generated. Cells whose tile intersects the area's bbox |
| `[units.NAME] version` | `"14/11/17/01"` | Generated from `cardinfo`. It reads the DATA VERSION stamped into the base card's tiles |
| `[units.NAME] base`, `icode`, `consent_cmd` | Local file | Asked. Paths on the user's machine |
| `[targets]` | volume names, 2014/2017 retarget | Generated from DB_INFO.TXT. The retarget table is Iceland-specific and is not needed for an update |
| `[roads]` tuning | `simplify_metres = 2`, `l2_classes`, `lift_routes` | Copied from the template. `lift_routes` (numbered routes forced to level 4) is per country. Default empty. `level5_routes` (routes the card has on level 5 that are no E-roads) is read off the card by hand and not generated |
| `speed_unit` | `"mph"` for the UK | Generated from a small table: UK, US-market cards use mph |
| `[addr]` | `source = "osm"` | Generated for OSM. A register needs its reader (section 4) |
| `[shift]`, `bounds` | Iceland, west of -20 deg | Generated only if the country is outside the card's database box. Needs the box from the base card's header. Rare. The wizard refuses these in v1 |
| `[poicap.settlements]`, `[addr.area_municipalities]`, `towns_expected`, `alphabet` | Iceland: municipality codes, town positions | Not generated. They come from the national register and the card's own town rows. Iceland needs them because it is an add. An update reads the card's existing ICODE rows instead (Finland's `settle.py` route) |
| `[dealer]`, `[roads_poc]` | My test fixtures | Never generated. Not needed |

What cannot be generated, and why:

- Town and settlement identity for a new country. The unit's town rows are numbered in
  ICODE, and a new country needs rows the factory never wrote.
- The shipment-area patch for countries outside -20 to 68. It is a firmware change on
  NAND, outside this repo.
- Any value that depends on a physical unit: consent command, CWS URL.
- A judgement on which cells are worth rebuilding. The wizard can only offer the maximum.

## 3. Update versus add

Iceland was an add: four cells the base card had as sea or background, retargeted from
Pantelleria tiles, with its own coarse file. Finland replaced one town, then the whole
country, on a card that already had Finland. A full update of a country that the card
already has is untested at country scale outside Finland, and Finland has only run on a QY7.

The rule, set on 12 Nov 2026, is per cell, not per country. "Update country X" means:

1. Take the extract's bbox for X.
2. Take every tile on the base card whose cell touches it. That is the cell list.
3. Strip every road in those cells, whatever country, and rebuild every road in them from
   OSM. The extract must therefore cover the whole of every cell, not just X.
4. Rebuild the coarse levels for those cells and the address, intersection and POI search
   that point at the roads.

What the generator needs:

- The cell naming rule (`B<lat*1.5>R<1024-lon-924>`, hex) and the card's tile list.
- A check that each cell lies fully inside the extract. Geofabrik country extracts stop at
  the border, so a cell that crosses into a neighbour has a hole there.

Risks:

- Borders. A cell holds roads of two or three countries. Rebuilding it from a one-country
  extract wipes the neighbour's roads and puts nothing back. The fix is a second extract
  for each neighbour, merged (`osmium merge`), or a regional extract. The wizard must
  list the neighbours by name and refuse to continue until each extract is there. Finland's
  profile notes the same gap: Swedish, Norwegian and Russian land stays empty.
- Seams. Where a rebuilt cell meets a factory cell, roads end at the cell edge. Routing
  across it is untested. Only a rebuild of the whole card removes it.
- Residue. Address, POI and voice-street-name files for the neighbour's roads in those
  cells now point at roads that are gone. Finland's README says these are likely to crash.
  The generator must name them and the build must blank them, which is not a step yet.
- Size. A big country is dozens of cells. Finland's 7 cells needed 4.6 GiB of work space.
  Germany would need roughly ten times that.
- Unit family. Update has been tried on QY7 only. QY8 has the Iceland chain, a generate mode
  that writes its own tiles. The two modes have different flags and different checks, so
  the wizard picks a mode from the series and must say which is proven.

Recommendation: ship v1 for "update country X" where X's cells touch only X and the sea
(Iceland-like islands, Portugal, Ireland-ish cases), then widen to merged extracts.

## 4. Addresses

Default is `source = "osm"`: `addr:*` tags on nodes, closed ways and relations. The wizard
counts them in the extract (a few seconds with `osmium`) and prints the coverage. Under
about 20 percent of buildings, it warns and offers a register.

A register reader is a function from a source file to the flat row shape in
`docs/ADDRESS-IMPORT.md`. It registers in `tools/addr/addr_sources.py` under a name, and
the profile says `source = "register"`, `register = "name"`. The wizard lists a register for
the country if one exists, with licence and download page. Only `stadfangaskra` (Iceland)
and `ryhti` (Finland) exist.

My survey of open registers (23 usable, 4 partial, UK and Ireland closed) is not in the
repo. It is the input for a later
`registers.toml` in the repo that the wizard reads. Build none now. Four licences (EE, LT,
HR, RS) are unverified, so they are not listed until checked.

## 5. Downloading the extract

Geofabrik path: `https://download.geofabrik.de/<continent>/<name>-latest.osm.pbf`, for example
`europe/finland-latest.osm.pbf`, with an `.md5` beside it. Some names are not ISO names or
are merged: `great-britain`, `britain-and-ireland`, `switzerland` (with Liechtenstein),
`germany` (and a state per file under `europe/germany/`), `serbia`, `kosovo`. The machine
list is `https://download.geofabrik.de/index-v1-nogeom.json`. The wizard maps ISO code to
name from that file, cached for a day, and falls back to asking.

Rough sizes (2026) and time at 20 Mbit/s:

| Country | Size | Download |
|---|---|---|
| Iceland, Luxembourg | 60 to 80 MB | about 30 s |
| Finland, Sweden, Norway | 0.7 to 1.5 GB | 5 to 10 min |
| Great Britain, Poland, Italy | 1.5 to 2.5 GB | 10 to 20 min |
| France, Germany | 4 to 5 GB | 30 to 40 min |

Build time follows: Iceland is 10 to 40 minutes, so a country the size of Finland is hours,
and Germany is not tried. These are guesses beyond the two measured cases. The wizard says
so. The download is resumable (`curl -C -`), checks the md5, and never overwrites a file the
user pointed at. Geofabrik asks automated users to be gentle: one download, no mirror loops.

## 6. Implementation plan

Each step is a commit with tests that need no card or network.

| # | Step | Effort | Test |
|---|---|---|---|
| 1 | `tools/geofab.py`: ISO to Geofabrik path from a saved index file, md5 check, resumable download | 0.5 day | Fixture index; no network |
| 2 | `tools/cells.py`: bbox from a pbf header, cell list from bbox plus tile list, neighbour report (which other countries' bboxes the cells touch) | 1 day | Finland and Iceland must reproduce their profiles' cells |
| 3 | `tools/gen_profile.py`: writes a profile and local TOML from cardinfo, country and cells; the template flags per series | 1 day | Round-trip: generate Finland and diff against `finland.toml` on the keys that are generated |
| 4 | Address coverage count (`tools/addr/osm_cover.py`), register list lookup | 0.5 day | Small pbf fixture |
| 5 | `build.py init` prompts and flags, `--yes`, re-run defaults; calls steps 1 to 4 | 1 day | Scripted stdin |
| 6 | Wire `doctor`: run at step 11 and again at the start of every `build.py` | 0.5 day | Existing `doctor` tests |
| 7 | Docs: README quickstart replaces "Build a card" intro; Iceland and Finland become examples | 0.5 day | Link check |
| 8 | First full test: update Finland on a QY7 base through `init` alone, compare with the hand profile | 1 day plus a build | Card diff and `card_check` |
| 9 | Neighbour merge: `osmium merge` of extracts, wired to step 2's report | 1 day | Border country on a QY7 |

`doctor` runs twice. At step 6 of the wizard it checks tools, disk and extract before any
download is large. At step 11 it checks the whole generated config. A user also runs it by
hand before a rerun.

Steps 1 to 7 give a wizard that works for "add" and for "update with sea-only neighbours".
Step 9 is what makes a mainland country possible.

## 7. Open questions

1. **Which mode first, update or add?** Recommended: update. Add needs a new town table,
   and most users have a card that already carries their country.
2. **Should v1 refuse countries whose cells touch another country?** Recommended: yes,
   with a clear message and the neighbour list, until step 9 exists. A silent wipe of a
   neighbour's roads is worse than a refusal.
3. **Should the wizard download the extract itself?** Recommended: yes, behind a prompt
   that shows the size, because a stranger should not have to learn Geofabrik naming.
4. **Where does the generated profile live?** Recommended: `local/NAME.profile.toml`, ignored by
   git, so `profiles/` stays the set of proven profiles. A user can PR one after a car test.
5. **QY8 update before a QY7 one?** Recommended: QY7 first, because Finland is the
   only proven update. Say "untested" on screen for QY8 updates, and ask the user to
   confirm.
