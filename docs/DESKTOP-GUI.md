# Desktop GUI

`gui/osm2clarion_gui.py` is an optional PySide6 (Qt 6) desktop front end for `osm2clarion`.
It contains no map-building or card-packing code of its own: it inspects cards with
`tools/cardinfo.py`, reads supported country codes from `tools/wizard.py`, and runs `build.py`
(`init`, `--profile`, and `--recipe`). A card built in the GUI matches the command line.

## Run from source

Install `PySide6-Essentials` (or `PySide6`) in an environment with Python 3.12+ and run:

```
python gui/osm2clarion_gui.py
```

The GUI works on Windows, macOS, and Linux. When running the build step it looks for the locked
`osm2clarion` Python environment (`osmium`, `shapely`, `numpy`) in:

1. `$OSM2CLARION_DIR` (if set)
2. `<app>/osm2clarion` (when running a frozen installer build)
3. The repository checkout containing `gui/osm2clarion_gui.py`
4. WSL2 on Windows (`~/osm2clarion/.venv/bin/python`) if no native environment is found

Keep your original SD card image read-only. The GUI refuses to overwrite the base image and
writes through `build.py`'s `.partial` check flow.

## Options for QY7 and QY8

- **Speed cameras** (`cameras`) and **map facility icons** (`map_icons`) apply to both QY7 and QY8.
- **POI search** (`point`), **EV charging stations** (`ev`), and **motorway exits** (`frway`) are
  enabled for QY7 cards only. QY8 cards keep their existing search data.
- **CARWINGS URL** (`cws_url`) is optional; leave it blank to keep the base card's setting.
- **Build store cache** enables `build.py --recipe` with a persistent `store/` directory (always
  used for multi-country builds).

## Packaging (Windows)

The Windows installer bundles the PySide6 app, a relocatable Python 3.12 runtime with the exact
versions from `pyproject.toml`, and `build.py`/`tools/`/`profiles/`:

```
python installer/make_assets.py
pyinstaller --noconfirm gui/osm2clarion.spec
python installer/stage_windows_installer.py --stage installer/stage --exe dist/osm2clarion.exe
iscc /DAppVersion=0.1.0 /DStageDir=stage installer/osm2clarion.iss
```

`.github/workflows/release-windows.yml` automates those steps for tagged releases and manual
runs.

## Self-tests

Without PySide6 installed, the pure-stdlib logic and installer helpers can be checked with:

```
python gui/osm2clarion_gui.py --selftest
python installer/make_assets.py --selftest
python installer/stage_windows_installer.py --selftest
python -m unittest tests/test_gui.py
```
