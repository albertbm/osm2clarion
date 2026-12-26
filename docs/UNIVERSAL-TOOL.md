# Universal QY7 & QY8 Map Builder

`osm2clarion` supports both **Clarion QY7** (`X08-02-00`, 2011-2015 Leaf ZE0/AZE0) and
**Clarion QY8** (`X08-03-00`, 2016+ Leaf AZE0/ZE1 & e-NV200) navigation SD cards through
either the CLI (`build.py`) or the cross-platform PySide6 desktop GUI (`gui/osm2clarion_gui.py`).

## Desktop GUI

Run directly from a repository checkout (Python 3.10+ with `PySide6-Essentials`):

```bash
python gui/osm2clarion_gui.py
```

The GUI inspects any dropped-in `.img` card backup using `tools/cardinfo.py` and adapts
automatically:

| Detected card | Output mode | Extras engine | Safety note |
| --- | --- | --- | --- |
| **QY7** (`HDD_INFO.TXT`) | Always **Full card** (preserves the 100 MB WinCE ROM prefix and raw copy at `0x06000000`) | Native `osm2clarion` (`point`, `ev`, `frway`, `cameras`, `map_icons`) | Cards use an SD CMD42 password from the unit (`LeafSDTools`) |
| **QY8** (`DB_INFO.TXT`, G214/G218) | **Compact** (selected countries only, `LBA 1 CLARION ID` synced) or **Full card** (keeps other European countries) | Native Rust `qy8-extras` (`ev`, `poi`, `frway`, `zcode`, 3D `house`) + `cameras`/`map_icons` | Cards are CID-locked; keep a verified factory `.img` backup |
| **Japanese** (`JPN` / `J`) | Rejected before build | — | Japanese cards use a different map format |

Multi-country builds of full countries automatically use `build.py --recipe` with a persistent
`store/` directory so border roads are joined and per-country/cell artifacts are cached.
Sub-region updates and shifted Atlantic islands (Azores, Madeira, Canary Islands) preserve
untouched tiles and stock search records outside rebuilt cells.

## CLI with Opt-in QY8 Extras

When `rust/qy8-extras` is built (`cargo build --release --manifest-path rust/qy8-extras/Cargo.toml`),
area-mode QY8 profiles can enable:

```toml
[build]
qy8_extras = true # opt-in Rust bridge for X08-03 point/ev/frway
point = true      # REFER001/POINTnnn.DAT.{cmp,ind}
ev = true         # REFER002/POINTnnn.DAT + COORD001.DAT
frway = true      # REFER001/FRWAYnnn.DAT.{cmp,ind}
zcode = true      # REFER001/ZCODEnnn.DAT.{cmp,ind}
house = "cities"  # HOUSE001/B*.DAT ("cities" or "full", per-building heights)
```

If the `qy8-extras` binary is not present, `build.py` skips those X08-03 steps cleanly without
failing. QY7 (`x08-02`) builds continue to use the built-in Python writers untouched.
