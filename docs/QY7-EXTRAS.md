# QY7 (`X08-02-00`) Extras Support (Experimental)

This branch (`pr/qy7-extras-support`) extends `rust/qy8-extras` and `tools/qy8_extras_bridge.py`
to support the two area-mode extras that `osm2clarion` did not previously implement on QY7 cards:

| Extra | Status | Notes |
| --- | --- | --- |
| **`HOUSE001` 3D buildings (`--format x08-02`)** | **Synthetic-tested** | Uses `HITACHI`, `CLA-NAVI05-01`, `FORMAT VERSION X08-02-00`, `V05.00.00`, `0x3ac=0000`, `table_fill=0x00`, `sect_slots=341`, and `zlib wbits=15` (`0x78 0x9c`) padded to 4 bytes (`clarion_format.X08_02`). Auto-detected from `template.DAT` or explicit `--format x08-02`. |
| **`ZCODE` postcodes (Form A `0x1000` + Form B `0x1100`)** | **Synthetic-tested** | Dynamically locates the active frame header in `0x1000..0x1800`, reads both Form A trie (NL/UK) and Form B 12-byte table (stub at `0x1000`, header at `0x1100`, 31 other EU countries on the 2011 QY7 card), and preserves the header offset on write. |
| **`EV`, `POINT`, `FRWAY` on QY7** | Kept on upstream Python | `build_ev.py`, `build_point.py`, and `build_frway.py` already handle QY7 `X08-02` in Python. |

## Important Hardware Caveat

No real QY7 `.img` dump (2011 or 2014) is present in this workspace. Everything added here
is verified against `docs/REFER-FILES.md`, `tools/clarion_format.py`, `tools/zcode_io.py`,
and synthetic unit tests only. **Test on a copy and in `leaf-hu-emulator` before writing to a
real QY7 SD card.**

- ZCODE Form B *writing* currently emits a Form A trie anchored at `hdr_off` (`0x1100`) with
  the stub at `0x1000` preserved; verify whether the QY7 firmware accepts this layout or
  requires Form B's 12-byte table format verbatim.
- QY7 2014 `REFER002` (EV stations without the 4-byte guide parcel words) still needs a real
  2014 QY7 dump to confirm exact field layout.

## Usage (Opt-in Only)

In a QY7 (`format = "x08-02"`) profile, keep both `qy8_extras = true` and the desired extra:

```toml
[build]
qy8_extras = true
zcode = true
house = "cities"
```

By default (`qy8_extras` unset/false), QY7 builds stay 100% identical to upstream
`albertbm/osm2clarion`. The GUI also keeps QY7 `ZCODE` and `Buildings` locked until tested
on real QY7 hardware.
