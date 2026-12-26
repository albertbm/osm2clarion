#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Country-selectable Clarion QY8xxx SD card packer (pure stdlib).

Builds compact, bootable QY8 SD card images containing only the selected
European countries (tiles, REFER001 search indexes, and SPEECH voices),
rebuilding ``MMAIN001.DAT``, ``CMP.LST``, and ``DRSTR001.DAT``, shrinking
FAT32 Partition 0, and relocating exFAT Partition 1 cleanly (verified
``PartitionOffset = 0`` in the shipped QY8 exFAT VBR).

Usage:
  qy8_map_pack.py list-countries
  qy8_map_pack.py plan SRC.img --countries PT [--speech PT,BE] [--no-traffic] [--no-3d]
  qy8_map_pack.py pack SRC.img OUT.img --countries PT [--speech PT,BE] [--no-traffic] [--no-3d] [--free-mb 256]
  qy8_map_pack.py --selftest
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import struct
import sys
import tempfile
from typing import Iterator

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import drstr  # noqa: E402
import mesh_grid  # noqa: E402
import qy8_sd  # noqa: E402

SECTOR = 512
COPY_CHUNK = 1024 * 1024
DEFAULT_FREE_MB = 256
ALIGN_SECTORS = 2048  # 1 MiB alignment
FAT32_MIN_CLUSTERS = 66000  # strictly above 65,525 FAT32 threshold
MMAIN_LEVEL_OFF = 0x1AC
DRSTR_DIR_REC = 0x28
DRSTR_CHILD_REC = 0x20
DRSTR_NAME_LEN = 0x14
DRSTR_SKIP = {"SPEECH", "DRSTR001.DAT", "System Volume Information"}


@dataclass(frozen=True)
class CountrySpec:
    code: str
    name: str
    ordinal: int  # 1-based file suffix in REFER001 (e.g. 27 -> ADDRE027.DAT)
    bbox: tuple[float, float, float, float]  # lat_min, lat_max, lon_min, lon_max
    speech: str | None  # directory under SPEECH/, or None if no native voice


# Verified against REFER001/ICODE001.DAT on the 2018 QY8 EUR card (ord 001..042).
COUNTRIES: dict[str, CountrySpec] = {
    c.code: c
    for c in (
        CountrySpec("AL", "Albania", 1, (39.6, 42.7, 19.2, 21.1), None),
        CountrySpec("AD", "Andorra", 2, (42.4, 42.7, 1.4, 1.8), "SP"),
        CountrySpec("BE", "Belgium", 3, (49.4, 51.6, 2.5, 6.4), "BE"),
        CountrySpec("BA", "Bosnia and Herzegovina", 4, (42.5, 45.3, 15.7, 19.7), None),
        CountrySpec("BG", "Bulgaria", 5, (41.2, 44.3, 22.3, 28.7), None),
        CountrySpec("DK", "Denmark", 6, (54.5, 57.8, 8.0, 15.2), "DA"),
        CountrySpec("DE", "Germany", 7, (47.2, 55.1, 5.8, 15.1), "GE"),
        CountrySpec("EE", "Estonia", 8, (57.5, 59.7, 21.7, 28.2), None),
        CountrySpec("FI", "Finland", 9, (59.7, 70.1, 20.5, 31.6), "FI"),
        CountrySpec("FR", "France", 10, (41.3, 51.1, -5.2, 9.6), "FR"),
        CountrySpec("GR", "Greece", 11, (34.8, 41.8, 19.3, 29.7), "EL"),
        CountrySpec("IE", "Ireland", 12, (51.4, 55.4, -10.5, -5.9), "BE"),
        CountrySpec("IT", "Italy", 13, (35.5, 47.1, 6.6, 18.6), "IT"),
        CountrySpec("HR", "Croatia", 14, (42.3, 46.6, 13.4, 19.5), None),
        CountrySpec("LV", "Latvia", 15, (55.6, 58.1, 20.9, 28.3), None),
        CountrySpec("LI", "Liechtenstein", 16, (47.0, 47.3, 9.4, 9.7), "GE"),
        CountrySpec("LT", "Lithuania", 17, (53.8, 56.5, 20.9, 26.9), None),
        CountrySpec("LU", "Luxembourg", 18, (49.4, 50.2, 5.7, 6.6), "FR"),
        CountrySpec("MK", "North Macedonia", 19, (40.8, 42.4, 20.4, 23.1), None),
        CountrySpec("MD", "Moldova", 20, (45.4, 48.5, 26.6, 30.2), None),
        CountrySpec("MC", "Monaco", 21, (43.7, 43.8, 7.4, 7.5), "FR"),
        CountrySpec("ME", "Montenegro", 22, (41.8, 43.6, 18.4, 20.4), None),
        CountrySpec("NL", "Netherlands", 23, (50.7, 53.6, 3.3, 7.3), "DU"),
        CountrySpec("NO", "Norway", 24, (57.9, 71.2, 4.5, 31.2), "NO"),
        CountrySpec("AT", "Austria", 25, (46.3, 49.1, 9.5, 17.2), "GE"),
        CountrySpec("PL", "Poland", 26, (49.0, 54.9, 14.1, 24.2), "PL"),
        CountrySpec("PT", "Portugal", 27, (36.9, 42.2, -9.6, -6.1), "PT"),
        CountrySpec("RO", "Romania", 28, (43.6, 48.3, 20.2, 29.7), None),
        CountrySpec("SM", "San Marino", 29, (43.8, 44.0, 12.4, 12.6), "IT"),
        CountrySpec("SE", "Sweden", 30, (55.3, 69.1, 10.9, 24.2), "SV"),
        CountrySpec("CH", "Switzerland", 31, (45.8, 47.9, 5.9, 10.5), "GE"),
        CountrySpec("RS", "Serbia", 32, (42.2, 46.2, 18.8, 23.0), None),
        CountrySpec("SK", "Slovakia", 33, (47.7, 49.6, 16.8, 22.6), "SK"),
        CountrySpec("SI", "Slovenia", 34, (45.4, 46.9, 13.3, 16.6), None),
        CountrySpec("ES", "Spain", 35, (35.9, 43.8, -9.4, 3.4), "SP"),
        CountrySpec("CZ", "Czechia", 36, (48.5, 51.1, 12.0, 18.9), "CS"),
        CountrySpec("TR", "Turkey", 37, (35.8, 42.2, 25.6, 44.9), "TR"),
        CountrySpec("UA", "Ukraine", 38, (44.3, 52.4, 22.1, 40.3), "RU"),
        CountrySpec("HU", "Hungary", 39, (45.7, 48.6, 16.1, 22.9), "HU"),
        CountrySpec("VA", "Vatican City", 40, (41.8, 42.0, 12.4, 12.5), "IT"),
        CountrySpec("GB", "United Kingdom", 41, (49.9, 60.9, -8.2, 1.8), "BE"),
        CountrySpec("BY", "Belarus", 42, (51.2, 56.2, 23.1, 32.8), "RU"),
    )
}

REFER_GLOBAL_PREFIXES = ("ICODE001.DAT", "COORD001.DAT", "ZIPFR001.DAT")
REFER_COUNTRY_PREFIXES = ("ADDRE", "INTER", "POINT", "FRWAY", "ZCODE")


# ---------------------------------------------------------------------------
# Country & file selection helpers
# ---------------------------------------------------------------------------

def parse_country_codes(spec: str) -> list[CountrySpec]:
    codes = [tok.strip().upper() for tok in spec.split(",") if tok.strip()]
    if not codes:
        raise ValueError("at least one country code is required")
    out: list[CountrySpec] = []
    seen: set[str] = set()
    for code in codes:
        if code not in COUNTRIES:
            valid = ", ".join(sorted(COUNTRIES))
            raise ValueError(f"unknown country code {code!r}; valid: {valid}")
        if code not in seen:
            seen.add(code)
            out.append(COUNTRIES[code])
    return out


def parse_speech_dirs(spec: str | None, countries: list[CountrySpec]) -> set[str]:
    if spec is None:
        dirs = {c.speech for c in countries if c.speech}
        dirs.add("BE")
        return dirs
    low = spec.strip().lower()
    if low in ("", "none", "off"):
        return set()
    return {tok.strip().upper() for tok in spec.split(",") if tok.strip()}


def tile_intersects_bbox(
    tile_b: tuple[float, float, float, float],
    country_b: tuple[float, float, float, float],
) -> bool:
    t_lat_min, t_lat_max, t_lon_min, t_lon_max = tile_b
    c_lat_min, c_lat_max, c_lon_min, c_lon_max = country_b
    return (
        t_lon_min < c_lon_max
        and c_lon_min < t_lon_max
        and t_lat_min < c_lat_max
        and c_lat_min < t_lat_max
    )


def select_map_tiles(
    available_names: list[str],
    countries: list[CountrySpec],
    extra_bboxes: list[tuple[float, float, float, float]] | None = None,
) -> list[str]:
    bboxes = [c.bbox for c in countries] + list(extra_bboxes or ())
    kept: list[str] = []
    for name in sorted(available_names):
        up = name.upper()
        if up == "LEV3456R.DAT":
            kept.append(name)
            continue
        try:
            tbox = mesh_grid.tile_box(up)
        except ValueError:
            continue
        if any(tile_intersects_bbox(tbox, b) for b in bboxes):
            kept.append(name)
    return kept


def house_cell_box(name: str) -> tuple[float, float, float, float]:
    """Return ``(lat_min, lat_max, lon_min, lon_max)`` for a ``HOUSE001/B*.DAT`` file.

    Format: ``B<my:2x><r:1x><1024-mx:3x><c:1x>.DAT`` (level-2 parcel, 7.5' x 5').
    """
    up = name.upper()
    if len(up) != 12 or not up.startswith("B") or not up.endswith(".DAT"):
        raise ValueError(f"invalid HOUSE001 filename: {name!r}")
    my = int(up[1:3], 16)
    r = int(up[3:4], 16)
    mx = 1024 - int(up[4:7], 16)
    c = int(up[7:8], 16)
    if not (0 <= r < 8 and 0 <= c < 8):
        raise ValueError(f"out-of-range HOUSE001 subcell: {name!r}")
    lon_min = mx - 924 + c / 8.0
    lat_min = (my + r / 8.0) / 1.5
    return (lat_min, lat_min + 1.0 / 12.0, lon_min, lon_min + 1.0 / 8.0)


def select_house_files(
    available_names: list[str],
    countries: list[CountrySpec],
    extra_bboxes: list[tuple[float, float, float, float]] | None = None,
) -> list[str]:
    bboxes = [c.bbox for c in countries] + list(extra_bboxes or ())
    kept: list[str] = []
    for name in sorted(available_names):
        try:
            hbox = house_cell_box(name)
        except ValueError:
            continue
        if any(tile_intersects_bbox(hbox, b) for b in bboxes):
            kept.append(name)
    return kept


def _scan_overlay(overlay_dir: Path | None) -> dict[str, dict[str, Path]]:
    """Map UPPER_DIRNAME -> {UPPER_FILENAME: Path} for supported overlay folders."""
    out: dict[str, dict[str, Path]] = {}
    if overlay_dir is None:
        return out
    for sub in ("MAPAL001", "REFER001", "REFER002", "HOUSE001"):
        p = overlay_dir / sub
        if p.is_dir():
            files = {ch.name.upper(): ch for ch in sorted(p.iterdir()) if ch.is_file()}
            if files:
                out[sub] = files
    return out


def _iter_host_file(path: Path) -> Iterator[bytes]:
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(COPY_CHUNK)
            if not chunk:
                break
            yield chunk


def should_keep_refer_file(name: str, ordinals: set[int]) -> bool:
    up = name.upper()
    if up in REFER_GLOBAL_PREFIXES or any(up.startswith(p + ".") for p in REFER_GLOBAL_PREFIXES):
        return True
    for pref in REFER_COUNTRY_PREFIXES:
        if up.startswith(pref) and len(up) >= len(pref) + 7:
            num_s = up[len(pref) : len(pref) + 3]
            if num_s.isdigit() and int(num_s) in ordinals:
                return True
    return False


# ---------------------------------------------------------------------------
# Clarion database index rebuilders (MMAIN001.DAT, CMP.LST, DRSTR001.DAT)
# ---------------------------------------------------------------------------

def _walk_level_table(buf: bytes, off: int = MMAIN_LEVEL_OFF, elen: int = 4) -> tuple[list[tuple[int, list[bytes]]], int]:
    count = struct.unpack_from(">H", buf, off)[0]
    p = off + 2
    sections: list[tuple[int, list[bytes]]] = []
    for _ in range(count):
        sid, cnt = buf[p], buf[p + 1]
        p += 2
        ents = [buf[p + i * elen : p + (i + 1) * elen] for i in range(cnt)]
        p += cnt * elen
        sections.append((sid, ents))
    return sections, p


def _parse_data_version_tuple(hdr: bytes) -> tuple[int, ...] | None:
    """Parse UTF-16BE ``DATA VERSION YY/MM/DD/NN`` at header offset ``0xe0..0x120``."""
    if len(hdr) < 0x120:
        return None
    raw = hdr[0xE0:0x120]
    chars: list[str] = []
    for i in range(0, len(raw), 2):
        code = (raw[i] << 8) | raw[i + 1]
        if code in (0x0000, 0xFFFF):
            break
        chars.append(chr(code))
    txt = "".join(chars).strip()
    if not txt.startswith("DATA VERSION "):
        return None
    parts = txt[len("DATA VERSION ") :].split("/")
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


def rebuild_mmain(
    orig_mmain: bytes,
    tile_headers: list[bytes],
    *,
    house_count: int | None = None,
) -> bytes:
    """Sum level-table counts across kept tiles + LEV3456R.DAT into MMAIN001.DAT.

    When ``house_count`` is provided, updates section ``5`` level ``0`` to match
    the number of ``HOUSE001/*.DAT`` files on the packed card.

    Also clamps ``DATA VERSION`` (``0xe0..0x120``) down to the kept tile header
    when ``orig_mmain`` carries a newer stamp (e.g. ``26/...`` over stock
    ``18/...`` tiles), because QY8 ``NK2:Navi.exe`` ``ChkVolDate`` (``0x4989f8``)
    rejects maps newer than the unit SMD with ``Map data read error (4)``.
    """
    totals: dict[tuple[int, int], tuple[int, int]] = {}
    for hdr in tile_headers:
        secs, _ = _walk_level_table(hdr, MMAIN_LEVEL_OFF, 4)
        for sid, ents in secs:
            for e in ents:
                level, typ = e[0], e[1]
                cnt = struct.unpack_from(">H", e, 2)[0]
                _, prev = totals.get((sid, level), (typ, 0))
                totals[(sid, level)] = (typ, prev + cnt)

    card_secs, end = _walk_level_table(orig_mmain, MMAIN_LEVEL_OFF, 4)
    rebuilt = bytearray(struct.pack(">H", len(card_secs)))
    for sid, ents in card_secs:
        rebuilt.extend((sid, len(ents)))
        sid_present = any(k[0] == sid for k in totals)
        for e in ents:
            level, typ = e[0], e[1]
            if sid == 5 and level == 0 and house_count is not None:
                cnt = house_count
            elif not sid_present:
                cnt = struct.unpack_from(">H", e, 2)[0]
            else:
                _, cnt = totals.get((sid, level), (typ, 0))
            rebuilt.extend(struct.pack(">BBH", level, typ, min(cnt, 0xFFFF)))

    out = bytearray(orig_mmain)
    orig_ver = _parse_data_version_tuple(orig_mmain)
    if orig_ver is not None:
        tile_vers = [(v, hdr) for hdr in tile_headers if (v := _parse_data_version_tuple(hdr)) is not None]
        if tile_vers:
            best_ver, best_hdr = min(tile_vers, key=lambda kv: kv[0])
            if orig_ver > best_ver:
                out[0xE0:0x120] = best_hdr[0xE0:0x120]
    if len(rebuilt) > end - MMAIN_LEVEL_OFF:
        raise ValueError("rebuilt MMAIN001.DAT level table exceeds original slot")
    out[MMAIN_LEVEL_OFF : MMAIN_LEVEL_OFF + len(rebuilt)] = rebuilt
    if MMAIN_LEVEL_OFF + len(rebuilt) < end:
        out[MMAIN_LEVEL_OFF + len(rebuilt) : end] = b"\x00" * (end - MMAIN_LEVEL_OFF - len(rebuilt))
    # Propagate westernmost shifted database bounds (e.g. Azores 16 deg west shift)
    if len(out) >= 0x5D4:
        orig_bounds = struct.unpack_from(">hhhh", out, 0x184)
        best_bounds = orig_bounds
        for hdr in tile_headers:
            if len(hdr) >= 0x18C:
                tb = struct.unpack_from(">hhhh", hdr, 0x184)
                if tb[0] > tb[1] and tb[3] > tb[2] and tb[2] < best_bounds[2]:
                    best_bounds = tb
        if best_bounds != orig_bounds:
            struct.pack_into(">hhhh", out, 0x184, *best_bounds)
            struct.pack_into(">hh", out, 0x5D0, best_bounds[1], best_bounds[2])
    return bytes(out)


def rebuild_cmp_lst(kept_cmp_names: list[str]) -> bytes:
    """Build NUL-separated Windows-style CMP.LST matching kept REFER001/*.cmp files."""
    parts = []
    for name in kept_cmp_names:
        logical = name[:-4] if name.lower().endswith(".cmp") else name
        parts.append(f"\\SystemSD\\REFER001\\{logical}".encode("ascii"))
    return b"\x00".join(parts)


@dataclass
class TreeNode:
    name: str
    is_dir: bool
    logical_size: int = 0
    children: list["TreeNode"] | None = None


def _drstr_name_field(name: str) -> bytes:
    raw = name.encode("ascii")
    if len(raw) > DRSTR_NAME_LEN:
        raise ValueError(f"DRSTR name too long ({len(raw)} > {DRSTR_NAME_LEN}): {name}")
    return raw.ljust(DRSTR_NAME_LEN, b"\x00")


def _drstr_listing(node: TreeNode) -> list[tuple[str, bool, int]]:
    assert node.children is not None
    rows = []
    for ch in node.children:
        if ch.name in DRSTR_SKIP:
            continue
        rows.append((ch.name, ch.is_dir, ch.logical_size))
    # Preserve exact child order so subdirectory listing matches the BFS
    # directory record array (NK2:Navi.exe 0x49743c + 0x4967cc assigns dir_ids
    # sequentially from child entries and attaches records by index).
    return rows


def _drstr_fill_dir_sizes(node: TreeNode) -> int:
    if not node.is_dir:
        return node.logical_size
    assert node.children is not None
    total = 0
    for ch in node.children:
        if ch.name in DRSTR_SKIP:
            continue
        total += _drstr_fill_dir_sizes(ch)
    node.logical_size = total & 0xFFFFFFFF
    return total


def rebuild_drstr(root_node: TreeNode) -> bytes:
    """Build DRSTR001.DAT matching Clarion's BFS directory index layout."""
    _drstr_fill_dir_sizes(root_node)
    dirs: list[tuple[TreeNode, str, int]] = []
    q: deque[tuple[TreeNode, str, int]] = deque([(root_node, "/", 1)])
    while q:
        node, name, parent_id = q.popleft()
        my_id = len(dirs) + 1
        dirs.append((node, name, parent_id))
        assert node.children is not None
        for ch in node.children:
            if ch.is_dir and ch.name not in DRSTR_SKIP:
                q.append((ch, ch.name, my_id))

    blocks: list[list[tuple[str, bool, int]]] = []
    for node, _, _ in dirs:
        blocks.append([(n, d, s & 0xFFFFFFFF) for n, d, s in _drstr_listing(node)])

    out = bytearray(len(dirs) * DRSTR_DIR_REC)
    offset = len(out)
    for idx, ((_, name, parent_id), rows) in enumerate(zip(dirs, blocks)):
        struct.pack_into(
            "<20sHHH", out, idx * DRSTR_DIR_REC, _drstr_name_field(name), idx + 1, parent_id, len(rows)
        )
        struct.pack_into("<I", out, idx * DRSTR_DIR_REC + 0x24, offset)
        offset += len(rows) * DRSTR_CHILD_REC

    for rows in blocks:
        for name, is_dir, size in rows:
            out.extend(
                struct.pack("<20sHHII", _drstr_name_field(name), 0, 2 if is_dir else 0, 0, size)
            )
    raw = bytes(out)
    verify_drstr_bfs_order(raw)
    return raw


def verify_drstr_bfs_order(raw: bytes) -> None:
    """Verify DRSTR001.DAT matches NK2:Navi.exe's sequential BFS dir_id assignment.

    Simulates ``0x49743c`` + ``0x4967cc``: ``dir_id``s are assigned in the order
    subdirectories appear in parent child listings, and directory records are
    then loaded by sequential index ``dir_id``.
    """
    parsed = drstr.parse(raw)
    nodes = parsed["nodes"]
    assigned: list[tuple[int, str, int]] = [(1, "/", 1)]
    for idx, node in enumerate(nodes):
        if idx >= len(assigned):
            raise ValueError(f"DRSTR001 extra directory record idx={idx} name={node['name']!r}")
        aid, aname, apar = assigned[idx]
        if node["name"] != aname or node["parent"] != apar - 1:
            raise ValueError(
                f"DRSTR001 BFS mismatch at idx={idx}: "
                f"record=({node['name']!r}, parent={node['parent']}) != "
                f"assigned=({aname!r}, parent={apar - 1})"
            )
        for ent in node["entries"]:
            if ent["type"] == 2:
                assigned.append((len(assigned) + 1, ent["name"], aid))
    if len(assigned) != len(nodes):
        raise ValueError(
            f"DRSTR001 directory count mismatch: assigned={len(assigned)} != records={len(nodes)}"
        )


# ---------------------------------------------------------------------------
# Streaming FAT32 filesystem builder (pure Python stdlib)
# ---------------------------------------------------------------------------

_SHORT_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789$%'-_@~`!(){}^#&")


def _is_clean_83(name: str) -> bool:
    if not name or name in (".", "..") or name != name.upper():
        return False
    if name.count(".") > 1 or name.startswith(".") or name.endswith("."):
        return False
    if "." in name:
        base, ext = name.split(".", 1)
    else:
        base, ext = name, ""
    if not (1 <= len(base) <= 8) or len(ext) > 3:
        return False
    return all(ch in _SHORT_CHARS for ch in base + ext)


def _format_83_bytes(short_name: str) -> bytes:
    if "." in short_name:
        base, ext = short_name.split(".", 1)
    else:
        base, ext = short_name, ""
    return (base.ljust(8, " ")[:8] + ext.ljust(3, " ")[:3]).encode("ascii")


def _make_short_alias(name: str, used: set[bytes]) -> bytes:
    if _is_clean_83(name):
        raw = _format_83_bytes(name)
        if raw not in used:
            used.add(raw)
            return raw
    clean = name.upper()
    if "." in clean:
        stem, ext = clean.rsplit(".", 1)
    else:
        stem, ext = clean, ""
    stem_c = "".join(ch for ch in stem if ch in _SHORT_CHARS) or "FILE"
    ext_c = "".join(ch for ch in ext if ch in _SHORT_CHARS)[:3]
    for n in range(1, 10000):
        suffix = f"~{n}"
        base = stem_c[: 8 - len(suffix)] + suffix
        raw = (base.ljust(8, " ") + ext_c.ljust(3, " ")).encode("ascii")
        if raw not in used:
            used.add(raw)
            return raw
    raise RuntimeError(f"cannot allocate unique 8.3 alias for {name!r}")


def _lfn_checksum(short11: bytes) -> int:
    s = 0
    for b in short11:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _make_lfn_entries(name: str, short11: bytes) -> list[bytes]:
    cksum = _lfn_checksum(short11)
    u16 = name.encode("utf-16-le") + b"\x00\x00"
    rem = len(u16) % 26
    if rem:
        u16 += b"\xff" * (26 - rem)
    chunks = [u16[i : i + 26] for i in range(0, len(u16), 26)]
    out: list[bytes] = []
    for idx in range(len(chunks), 0, -1):
        frag = chunks[idx - 1]
        seq = idx | (0x40 if idx == len(chunks) else 0x00)
        ent = (
            bytes([seq])
            + frag[0:10]
            + bytes([0x0F, 0x00, cksum])
            + frag[10:22]
            + b"\x00\x00"
            + frag[22:26]
        )
        out.append(ent)
    return out


def _make_dir_record(short11: bytes, attr: int, cluster: int, size: int) -> bytes:
    hi = (cluster >> 16) & 0xFFFF
    lo = cluster & 0xFFFF
    ent = bytearray(32)
    ent[0:11] = short11
    ent[11] = attr
    struct.pack_into("<H", ent, 20, hi)
    struct.pack_into("<H", ent, 26, lo)
    struct.pack_into("<I", ent, 28, size)
    return bytes(ent)


def _choose_fat32_geometry(
    data_bytes_needed: int,
    free_bytes: int,
    *,
    min_clusters: int = FAT32_MIN_CLUSTERS,
    align_sectors: int = ALIGN_SECTORS,
) -> dict:
    rsvd = 32
    nfats = 2
    target_bytes = data_bytes_needed + free_bytes
    for spc in (128, 64, 32, 16, 8, 4, 2, 1):
        cbytes = spc * SECTOR
        est_clusters = max(min_clusters, (target_bytes + cbytes - 1) // cbytes)
        fatsz = ((est_clusters + 2) * 4 + SECTOR - 1) // SECTOR
        total_sectors = rsvd + nfats * fatsz + est_clusters * spc
        total_sectors = ((total_sectors + align_sectors - 1) // align_sectors) * align_sectors
        data_sectors = total_sectors - rsvd - nfats * fatsz
        data_clusters = data_sectors // spc
        # Recompute fatsz once so FAT covers every data cluster
        fatsz = ((data_clusters + 2) * 4 + SECTOR - 1) // SECTOR
        data_sectors = total_sectors - rsvd - nfats * fatsz
        data_clusters = data_sectors // spc
        if data_clusters >= min_clusters:
            return {
                "bps": SECTOR,
                "spc": spc,
                "cluster_bytes": cbytes,
                "rsvd": rsvd,
                "nfats": nfats,
                "fatsz": fatsz,
                "total_sectors": total_sectors,
                "data_clusters": data_clusters,
            }
    raise ValueError("cannot compute valid FAT32 geometry")


class Fat32Builder:
    """Streams directories and files into a new FAT32 partition inside ``fh``."""

    def __init__(self, fh, p0_lba: int, geom: dict) -> None:
        self.fh = fh
        self.p0_lba = p0_lba
        self.p0_off = p0_lba * SECTOR
        self.geom = geom
        self.cbytes = geom["cluster_bytes"]
        self.data_off = self.p0_off + (geom["rsvd"] + geom["nfats"] * geom["fatsz"]) * SECTOR
        self.fat: list[int] = [0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF]  # clus 0, 1, root=2
        self.root_clus = 2
        self.dir_entries: dict[int, list[bytes]] = {2: []}
        self.dir_short_used: dict[int, set[bytes]] = {2: set()}
        self.dir_parent: dict[int, int] = {2: 0}

    def _alloc_cluster(self) -> int:
        clus = len(self.fat)
        if clus >= self.geom["data_clusters"] + 2:
            raise RuntimeError(
                f"FAT32 partition out of clusters (used={clus}, max={self.geom['data_clusters'] + 1})"
            )
        self.fat.append(0x0FFFFFFF)
        return clus

    def _write_cluster(self, clus: int, data: bytes) -> None:
        assert len(data) <= self.cbytes
        self.fh.seek(self.data_off + (clus - 2) * self.cbytes)
        self.fh.write(data)
        if len(data) < self.cbytes:
            self.fh.write(b"\x00" * (self.cbytes - len(data)))

    def _add_entry(self, parent_clus: int, name: str, attr: int, start_clus: int, size: int) -> None:
        used = self.dir_short_used[parent_clus]
        short11 = _make_short_alias(name, used)
        if not _is_clean_83(name):
            self.dir_entries[parent_clus].extend(_make_lfn_entries(name, short11))
        self.dir_entries[parent_clus].append(_make_dir_record(short11, attr, start_clus, size))

    def mkdir(self, parent_clus: int, name: str) -> int:
        clus = self._alloc_cluster()
        self.dir_entries[clus] = [
            _make_dir_record(b".          ", 0x10, clus, 0),
            _make_dir_record(b"..         ", 0x10, 0 if parent_clus == self.root_clus else parent_clus, 0),
        ]
        self.dir_short_used[clus] = set()
        self.dir_parent[clus] = parent_clus
        self._add_entry(parent_clus, name, 0x10, clus, 0)
        return clus

    def add_file_stream(self, parent_clus: int, name: str, chunks: Iterator[bytes]) -> int:
        first_clus = 0
        prev_clus = 0
        total_size = 0
        buf = bytearray()
        for chunk in chunks:
            if not chunk:
                continue
            buf.extend(chunk)
            total_size += len(chunk)
            while len(buf) >= self.cbytes:
                clus = self._alloc_cluster()
                if first_clus == 0:
                    first_clus = clus
                else:
                    self.fat[prev_clus] = clus
                self._write_cluster(clus, bytes(buf[: self.cbytes]))
                del buf[: self.cbytes]
                prev_clus = clus
        if buf:
            clus = self._alloc_cluster()
            if first_clus == 0:
                first_clus = clus
            else:
                self.fat[prev_clus] = clus
            self._write_cluster(clus, bytes(buf))
            prev_clus = clus
        self._add_entry(parent_clus, name, 0x20, first_clus, total_size)
        return total_size

    def add_file_bytes(self, parent_clus: int, name: str, data: bytes) -> int:
        return self.add_file_stream(parent_clus, name, iter([data]) if data else iter(()))

    def _flush_dir(self, clus: int) -> None:
        raw = b"".join(self.dir_entries[clus])
        # Append final 0x00 terminator entry if exact cluster multiple isn't full
        n_chunks = max(1, (len(raw) + self.cbytes - 1) // self.cbytes)
        cur = clus
        for idx in range(n_chunks):
            part = raw[idx * self.cbytes : (idx + 1) * self.cbytes]
            self._write_cluster(cur, part)
            if idx < n_chunks - 1:
                nxt = self._alloc_cluster()
                self.fat[cur] = nxt
                cur = nxt

    def finalize(self) -> None:
        # Flush all directories (must allocate directory chain clusters before writing FAT)
        for clus in list(self.dir_entries.keys()):
            self._flush_dir(clus)

        # Build VBR (sector 0 and backup sector 6)
        g = self.geom
        vbr = bytearray(SECTOR)
        vbr[0:3] = b"\xeb\x58\x90"
        vbr[3:11] = b"MSDOS5.0"
        struct.pack_into("<H", vbr, 11, g["bps"])
        vbr[13] = g["spc"]
        struct.pack_into("<H", vbr, 14, g["rsvd"])
        vbr[16] = g["nfats"]
        vbr[21] = 0xF8
        struct.pack_into("<HH", vbr, 24, 63, 255)
        struct.pack_into("<I", vbr, 28, self.p0_lba)
        struct.pack_into("<I", vbr, 32, g["total_sectors"])
        struct.pack_into("<I", vbr, 36, g["fatsz"])
        struct.pack_into("<I", vbr, 44, self.root_clus)
        struct.pack_into("<HH", vbr, 48, 1, 6)  # FSInfo=1, BackupBoot=6
        vbr[64] = 0x80
        vbr[66] = 0x29
        struct.pack_into("<I", vbr, 67, 0x20261223)
        vbr[71:82] = b"NO NAME    "
        vbr[82:90] = b"FAT32   "
        vbr[510:512] = b"\x55\xaa"

        free_clus = g["data_clusters"] - (len(self.fat) - 2)
        fsinfo = bytearray(SECTOR)
        fsinfo[0:4] = b"RRaA"
        fsinfo[484:488] = b"rrAa"
        struct.pack_into("<II", fsinfo, 488, max(0, free_clus), len(self.fat))
        fsinfo[508:512] = b"\x00\x00\x55\xaa"

        # Zero reserved region, then write VBR + FSInfo + backups
        self.fh.seek(self.p0_off)
        self.fh.write(b"\x00" * (g["rsvd"] * SECTOR))
        for sec, blk in ((0, vbr), (1, fsinfo), (6, vbr), (7, fsinfo)):
            self.fh.seek(self.p0_off + sec * SECTOR)
            self.fh.write(blk)

        # Write both FAT copies
        fat_bytes = bytearray(g["fatsz"] * SECTOR)
        struct.pack_into(f"<{len(self.fat)}I", fat_bytes, 0, *self.fat)
        for fi in range(g["nfats"]):
            self.fh.seek(self.p0_off + (g["rsvd"] + fi * g["fatsz"]) * SECTOR)
            self.fh.write(fat_bytes)

        # Ensure output reaches exact end of P0
        end_p0 = self.p0_off + g["total_sectors"] * SECTOR
        self.fh.seek(end_p0 - 1)
        self.fh.write(b"\x00")


# ---------------------------------------------------------------------------
# Streaming copy plan & execution
# ---------------------------------------------------------------------------

def _iter_src_file(src: qy8_sd.Fat32Image, start_clus: int, size: int) -> Iterator[bytes]:
    if size <= 0:
        return
    c = start_clus
    cbytes = src.bpb["cluster_bytes"]
    doff = src.bpb["data_offset"]
    remaining = size
    seen: set[int] = set()
    while remaining > 0 and 2 <= c < 0x0FFFFFF8 and c not in seen:
        seen.add(c)
        pos = doff + (c - 2) * cbytes
        src.fh.seek(pos)
        take = min(cbytes, remaining)
        yield src.fh.read(take)
        remaining -= take
        c = src._next_cluster(c)


def _dir_bytes(src: qy8_sd.Fat32Image, clus: int) -> int:
    total = 0
    for e in src.list_dir(clus):
        if e["is_dir"]:
            total += _dir_bytes(src, e["cluster"])
        else:
            total += e["size"]
    return total


def _merge_dir_with_overlay(
    src_entries: list[dict],
    overlay_files: dict[str, Path],
) -> list[dict]:
    """Combine source FAT entries with overlay host files (overlay overrides by name)."""
    merged: list[dict] = []
    seen: set[str] = set()
    for e in src_entries:
        if e["is_dir"]:
            merged.append(e)
            continue
        up = e["name"].upper()
        seen.add(up)
        if up in overlay_files:
            hp = overlay_files[up]
            merged.append({"name": hp.name, "is_dir": False, "size": hp.stat().st_size, "host_path": hp})
        else:
            merged.append(e)
    for up, hp in sorted(overlay_files.items()):
        if up not in seen:
            merged.append({"name": hp.name, "is_dir": False, "size": hp.stat().st_size, "host_path": hp})
    return merged


def build_plan(
    src: qy8_sd.Fat32Image,
    countries: list[CountrySpec],
    speech_dirs: set[str],
    *,
    no_traffic: bool = False,
    no_3d: bool = False,
    overlay_dir: Path | None = None,
    extra_bboxes: list[tuple[float, float, float, float]] | None = None,
) -> dict:
    root_entries = src.list_dir(src.bpb["root_clus"])
    root_map = {e["name"].upper(): e for e in root_entries}
    ordinals = {c.ordinal for c in countries}
    overlay = _scan_overlay(overlay_dir)

    mapal_ent = root_map.get("MAPAL001")
    if not mapal_ent:
        raise ValueError("source image missing MAPAL001/")
    mapal_all = src.list_dir(mapal_ent["cluster"])
    kept_tile_names = set(
        n.upper() for n in select_map_tiles([e["name"] for e in mapal_all if not e["is_dir"]], countries, extra_bboxes)
    )
    mapal_entries = _merge_dir_with_overlay(
        [e for e in mapal_all if e["name"].upper() in kept_tile_names],
        overlay.get("MAPAL001", {}),
    )
    kept_tiles = sorted(e["name"] for e in mapal_entries if not e["is_dir"])

    refer_ent = root_map.get("REFER001")
    if not refer_ent:
        raise ValueError("source image missing REFER001/")
    refer_all = src.list_dir(refer_ent["cluster"])
    kept_refer = _merge_dir_with_overlay(
        [e for e in refer_all if not e["is_dir"] and should_keep_refer_file(e["name"], ordinals)],
        overlay.get("REFER001", {}),
    )

    refer2_entries: list[dict] = []
    if "REFER002" in root_map:
        r2_all = src.list_dir(root_map["REFER002"]["cluster"])
        refer2_entries = _merge_dir_with_overlay(r2_all, overlay.get("REFER002", {}))

    house_entries: list[dict] = []
    if "HOUSE001" in root_map:
        h_all = src.list_dir(root_map["HOUSE001"]["cluster"])
        kept_h_names = set(
            n.upper() for n in select_house_files([e["name"] for e in h_all if not e["is_dir"]], countries, extra_bboxes)
        )
        house_entries = _merge_dir_with_overlay(
            [e for e in h_all if e["name"].upper() in kept_h_names],
            overlay.get("HOUSE001", {}),
        )
        house_entries.sort(key=lambda x: x["name"].upper())

    kept_speech: list[dict] = []
    if "SPEECH" in root_map and speech_dirs:
        for e in src.list_dir(root_map["SPEECH"]["cluster"]):
            if e["name"].upper() in speech_dirs:
                kept_speech.append(e)

    kept_root_items: list[dict] = []
    total_bytes = 0
    breakdown: dict[str, int] = {}

    for e in root_entries:
        up = e["name"].upper()
        if up in ("SYSTEM VOLUME INFORMATION", "DRSTR001.DAT", "CMP.LST", "MMAIN001.DAT"):
            continue
        if up == "MAPAL001":
            sz = sum(x["size"] for x in mapal_entries)
            breakdown["MAPAL001"] = sz
            total_bytes += sz
            kept_root_items.append(e)
        elif up == "REFER001":
            sz = sum(x["size"] for x in kept_refer)
            breakdown["REFER001"] = sz
            total_bytes += sz
            kept_root_items.append(e)
        elif up == "REFER002":
            sz = sum(x["size"] for x in refer2_entries if not x["is_dir"])
            breakdown["REFER002"] = sz
            total_bytes += sz
            kept_root_items.append(e)
        elif up == "HOUSE001":
            if no_3d and not overlay.get("HOUSE001"):
                continue
            sz = sum(x["size"] for x in house_entries)
            breakdown["HOUSE001"] = sz
            total_bytes += sz
            kept_root_items.append(e)
        elif up == "SPEECH":
            if kept_speech:
                sz = sum(_dir_bytes(src, x["cluster"]) if x["is_dir"] else x["size"] for x in kept_speech)
                breakdown["SPEECH"] = sz
                total_bytes += sz
                kept_root_items.append(e)
        elif up == "TFTBL001" and no_traffic:
            continue
        elif up == "OBJCT001" and no_3d:
            continue
        else:
            sz = _dir_bytes(src, e["cluster"]) if e["is_dir"] else e["size"]
            breakdown[up] = sz
            total_bytes += sz
            kept_root_items.append(e)

    total_bytes += 4 * 1024 * 1024  # headroom for rebuilt MMAIN/CMP.LST/DRSTR + dir entries
    return {
        "countries": [c.code for c in countries],
        "ordinals": sorted(ordinals),
        "kept_tiles": kept_tiles,
        "kept_refer_count": len(kept_refer),
        "kept_refer_names": [e["name"] for e in kept_refer],
        "kept_house_count": len(house_entries),
        "kept_speech_dirs": sorted(e["name"] for e in kept_speech),
        "total_data_bytes": total_bytes,
        "breakdown": breakdown,
        "root_entries": kept_root_items,
        "mapal_entries": mapal_entries,
        "refer_entries": kept_refer,
        "refer2_entries": refer2_entries,
        "house_entries": house_entries,
        "speech_entries": kept_speech,
    }


def _copy_dir_recursive(
    src: qy8_sd.Fat32Image,
    builder: Fat32Builder,
    src_clus: int,
    dst_clus: int,
) -> TreeNode:
    children: list[TreeNode] = []
    for e in src.list_dir(src_clus):
        if e["is_dir"]:
            sub_dst = builder.mkdir(dst_clus, e["name"])
            sub_node = _copy_dir_recursive(src, builder, e["cluster"], sub_dst)
            sub_node.name = e["name"]
            children.append(sub_node)
        else:
            sz = builder.add_file_stream(dst_clus, e["name"], _iter_src_file(src, e["cluster"], e["size"]))
            children.append(TreeNode(name=e["name"], is_dir=False, logical_size=sz))
    return TreeNode(name="", is_dir=True, children=children)


def _entry_chunks(src: qy8_sd.Fat32Image, entry: dict) -> Iterator[bytes]:
    if "host_path" in entry:
        return _iter_host_file(entry["host_path"])
    return _iter_src_file(src, entry["cluster"], entry["size"])


def _entry_head(src: qy8_sd.Fat32Image, entry: dict, n: int) -> bytes:
    if "host_path" in entry:
        with entry["host_path"].open("rb") as fh:
            return fh.read(n)
    src.fh.seek(src.bpb["data_offset"] + (entry["cluster"] - 2) * src.bpb["cluster_bytes"])
    return src.fh.read(min(n, entry["size"]))


def pack_image(
    src_path: Path,
    out_path: Path,
    countries: list[CountrySpec],
    speech_dirs: set[str],
    *,
    no_traffic: bool = False,
    no_3d: bool = False,
    overlay_dir: Path | None = None,
    extra_bboxes: list[tuple[float, float, float, float]] | None = None,
    free_mb: int = DEFAULT_FREE_MB,
    min_clusters: int = FAT32_MIN_CLUSTERS,
    align_sectors: int = ALIGN_SECTORS,
) -> dict:
    with qy8_sd.Fat32Image(src_path) as src:
        if src.p0["byte_offset"] % SECTOR != 0:
            raise ValueError("P0 is not sector-aligned")
        p0_lba = src.p0["lba_start"]
        plan = build_plan(
            src,
            countries,
            speech_dirs,
            no_traffic=no_traffic,
            no_3d=no_3d,
            overlay_dir=overlay_dir,
            extra_bboxes=extra_bboxes,
        )
        geom = _choose_fat32_geometry(
            plan["total_data_bytes"],
            free_mb * 1024 * 1024,
            min_clusters=min_clusters,
            align_sectors=align_sectors,
        )

        # Read source MBR and check P1 exFAT PartitionOffset invariant
        src.fh.seek(0)
        mbr = bytearray(src.fh.read(SECTOR))
        p1_info = src.partitions[1] if len(src.partitions) > 1 else None
        if p1_info is not None:
            src.fh.seek(p1_info["byte_offset"] + 64)
            exfat_poff = struct.unpack("<Q", src.fh.read(8))[0]
            if exfat_poff != 0:
                raise ValueError(
                    f"P1 exFAT PartitionOffset={exfat_poff} != 0; refusing unsafe relocation"
                )

        with out_path.open("wb") as out_fh:
            # 1. Copy pre-partition region verbatim (MBR updated at the end)
            src.fh.seek(0)
            left = p0_lba * SECTOR
            while left > 0:
                chunk = src.fh.read(min(COPY_CHUNK, left))
                if not chunk:
                    raise EOFError("unexpected EOF in pre-partition region")
                out_fh.write(chunk)
                left -= len(chunk)

            # 2. Populate FAT32 P0
            builder = Fat32Builder(out_fh, p0_lba, geom)
            root_children: list[TreeNode] = []

            kept_tile_headers: list[bytes] = []
            kept_cmp_names: list[str] = []
            house_written: int | None = None

            for e in plan["root_entries"]:
                up = e["name"].upper()
                if up == "MAPAL001":
                    dst_dir = builder.mkdir(builder.root_clus, e["name"])
                    kids: list[TreeNode] = []
                    for te in plan["mapal_entries"]:
                        kept_tile_headers.append(_entry_head(src, te, 0x400))
                        sz = builder.add_file_stream(dst_dir, te["name"], _entry_chunks(src, te))
                        kids.append(TreeNode(name=te["name"], is_dir=False, logical_size=sz))
                    root_children.append(TreeNode(name=e["name"], is_dir=True, children=kids))
                elif up == "REFER001":
                    dst_dir = builder.mkdir(builder.root_clus, e["name"])
                    ind_sizes: dict[str, int] = {}
                    for re_ent in plan["refer_entries"]:
                        if re_ent["name"].lower().endswith(".ind"):
                            raw_ind = _entry_head(src, re_ent, 16)
                            if len(raw_ind) >= 4:
                                ind_sizes[re_ent["name"][:-4].upper()] = struct.unpack_from("<I", raw_ind, 0)[0]
                    kids = []
                    for re_ent in plan["refer_entries"]:
                        sz = builder.add_file_stream(dst_dir, re_ent["name"], _entry_chunks(src, re_ent))
                        low = re_ent["name"].lower()
                        if low.endswith(".ind"):
                            continue
                        if low.endswith(".cmp"):
                            kept_cmp_names.append(re_ent["name"])
                            logical = re_ent["name"][:-4]
                            lsz = ind_sizes.get(logical.upper(), sz)
                            kids.append(TreeNode(name=logical, is_dir=False, logical_size=lsz))
                        else:
                            kids.append(TreeNode(name=re_ent["name"], is_dir=False, logical_size=sz))
                    root_children.append(TreeNode(name=e["name"], is_dir=True, children=kids))
                elif up == "REFER002":
                    dst_dir = builder.mkdir(builder.root_clus, e["name"])
                    kids = []
                    for r2_ent in plan["refer2_entries"]:
                        if r2_ent["is_dir"]:
                            continue
                        sz = builder.add_file_stream(dst_dir, r2_ent["name"], _entry_chunks(src, r2_ent))
                        kids.append(TreeNode(name=r2_ent["name"], is_dir=False, logical_size=sz))
                    root_children.append(TreeNode(name=e["name"], is_dir=True, children=kids))
                elif up == "HOUSE001":
                    dst_dir = builder.mkdir(builder.root_clus, e["name"])
                    kids = []
                    for he in plan["house_entries"]:
                        sz = builder.add_file_stream(dst_dir, he["name"], _entry_chunks(src, he))
                        kids.append(TreeNode(name=he["name"], is_dir=False, logical_size=sz))
                    house_written = len(kids)
                    root_children.append(TreeNode(name=e["name"], is_dir=True, children=kids))
                elif up == "SPEECH":
                    dst_dir = builder.mkdir(builder.root_clus, e["name"])
                    for se in plan["speech_entries"]:
                        if se["is_dir"]:
                            sub = builder.mkdir(dst_dir, se["name"])
                            _copy_dir_recursive(src, builder, se["cluster"], sub)
                        else:
                            builder.add_file_stream(
                                dst_dir, se["name"], _iter_src_file(src, se["cluster"], se["size"])
                            )
                elif e["is_dir"]:
                    dst_dir = builder.mkdir(builder.root_clus, e["name"])
                    node = _copy_dir_recursive(src, builder, e["cluster"], dst_dir)
                    node.name = e["name"]
                    root_children.append(node)
                else:
                    sz = builder.add_file_stream(
                        builder.root_clus, e["name"], _iter_src_file(src, e["cluster"], e["size"])
                    )
                    root_children.append(TreeNode(name=e["name"], is_dir=False, logical_size=sz))

            # 3. Rebuild CMP.LST, MMAIN001.DAT, and DRSTR001.DAT
            kept_cmp_names.sort()
            cmp_bytes = rebuild_cmp_lst(kept_cmp_names)
            builder.add_file_bytes(builder.root_clus, "CMP.LST", cmp_bytes)
            root_children.append(TreeNode(name="CMP.LST", is_dir=False, logical_size=len(cmp_bytes)))

            orig_mmain = src.read_file("MMAIN001.DAT")
            if orig_mmain is None:
                raise ValueError("source image missing MMAIN001.DAT")
            mmain_bytes = rebuild_mmain(orig_mmain, kept_tile_headers, house_count=house_written)
            builder.add_file_bytes(builder.root_clus, "MMAIN001.DAT", mmain_bytes)
            root_children.append(TreeNode(name="MMAIN001.DAT", is_dir=False, logical_size=len(mmain_bytes)))

            drstr_bytes = rebuild_drstr(TreeNode(name="/", is_dir=True, children=root_children))
            builder.add_file_bytes(builder.root_clus, "DRSTR001.DAT", drstr_bytes)

            builder.finalize()

            # 4. Copy P1 (exFAT) directly after P0
            p1_lba_new = p0_lba + geom["total_sectors"]
            if p1_info is not None:
                out_fh.seek(p1_lba_new * SECTOR)
                src.fh.seek(p1_info["byte_offset"])
                left = p1_info["sectors"] * SECTOR
                while left > 0:
                    chunk = src.fh.read(min(COPY_CHUNK, left))
                    if not chunk:
                        raise EOFError("unexpected EOF in P1 exFAT partition")
                    out_fh.write(chunk)
                    left -= len(chunk)

            # 5. Pad total image size to a 1 MiB boundary (required by QEMU SD: multiple of 512 KiB)
            out_fh.seek(0, os.SEEK_END)
            cur_size = out_fh.tell()
            pad_align = 1024 * 1024
            rem = cur_size % pad_align
            if rem:
                out_fh.seek(cur_size + (pad_align - rem) - 1)
                out_fh.write(b"\x00")

            # 6. Update MBR partition entries (P0 + optional P1) and mirror into
            # LBA 1 ("CLARION ID"), which NK1:SDHC.dll substitutes when WinCE
            # reads sector 0 (0xefa29918..0xefa299a8).
            struct.pack_into("<II", mbr, 446 + 8, p0_lba, geom["total_sectors"])
            if p1_info is not None:
                struct.pack_into("<II", mbr, 446 + 16 + 8, p1_lba_new, p1_info["sectors"])
            out_fh.seek(0)
            out_fh.write(mbr)
            src.fh.seek(SECTOR)
            lba1 = bytearray(src.fh.read(SECTOR))
            if lba1[:10] == b"CLARION ID":
                lba1[446:512] = mbr[446:512]
                out_fh.seek(SECTOR)
                out_fh.write(lba1)

        final_size = out_path.stat().st_size
        return {
            "output_bytes": final_size,
            "p0_lba": p0_lba,
            "p0_sectors": geom["total_sectors"],
            "p0_cluster_bytes": geom["cluster_bytes"],
            "p0_data_clusters": geom["data_clusters"],
            "p1_lba": p1_lba_new if p1_info is not None else None,
            "kept_tiles": plan["kept_tiles"],
            "kept_cmp_count": len(kept_cmp_names),
            "kept_house_count": house_written or 0,
            "drstr_bytes": len(drstr_bytes),
            "kept_speech_dirs": plan["kept_speech_dirs"],
        }


# ---------------------------------------------------------------------------
# Self-test (synthetic 2-partition QY8 image)
# ---------------------------------------------------------------------------

def _synthetic_tile_hdr(counts: dict[int, int]) -> bytes:
    hdr = bytearray(0x400)
    hdr[0:14] = "CLARION".encode("utf-16-be")
    struct.pack_into(">H", hdr, MMAIN_LEVEL_OFF, 1)
    hdr[MMAIN_LEVEL_OFF + 2 : MMAIN_LEVEL_OFF + 4] = bytes([1, len(counts)])
    p = MMAIN_LEVEL_OFF + 4
    for lvl in sorted(counts, reverse=True):
        struct.pack_into(">BBH", hdr, p, lvl, 0x01, counts[lvl])
        p += 4
    return bytes(hdr)


def run_selftest() -> int:
    passed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"FAIL {name}: {detail}")
        passed += 1

    # 1-3: Country & tile selection
    pt = parse_country_codes("PT")
    tiles = select_map_tiles(
        ["B28R070R.DAT", "B30R070R.DAT", "B38R070R.DAT", "B30R068R.DAT", "B38R068R.DAT", "B48R060R.DAT", "LEV3456R.DAT"],
        pt,
    )
    check("pt_tiles_exact", tiles == ["B30R070R.DAT", "B38R070R.DAT", "LEV3456R.DAT"], str(tiles))
    check("pt_refer_filter", should_keep_refer_file("ADDRE027.DAT.cmp", {27}) and should_keep_refer_file("ICODE001.DAT", {27}))
    check("de_refer_dropped", not should_keep_refer_file("ADDRE007.DAT.cmp", {27}))

    # 4: Negative control - invalid country code
    try:
        parse_country_codes("ZZ")
    except ValueError:
        passed += 1
    else:
        raise AssertionError("FAIL neg_bad_country")

    # 5: MMAIN rebuild sums counts cleanly & clamps newer DATA VERSION to tile header
    t_pt = bytearray(_synthetic_tile_hdr({2: 10, 1: 100}))
    t_pt[0xE0:0x120] = "DATA VERSION 18/02/05/01".encode("utf-16-be").ljust(0x40, b"\x00")
    t_de = _synthetic_tile_hdr({2: 50, 1: 500})
    t_lev = bytearray(_synthetic_tile_hdr({2: 3, 1: 7}))
    t_lev[0xE0:0x120] = "DATA VERSION 18/02/05/01".encode("utf-16-be").ljust(0x40, b"\x00")
    m_orig = bytearray(_synthetic_tile_hdr({2: 63, 1: 607}))
    m_orig[0xE0:0x120] = "DATA VERSION 26/02/05/01".encode("utf-16-be").ljust(0x40, b"\x00")
    m_new = rebuild_mmain(bytes(m_orig), [bytes(t_pt), bytes(t_lev)])
    secs, _ = _walk_level_table(m_new)
    got_counts = {e[0]: struct.unpack_from(">H", e, 2)[0] for e in secs[0][1]}
    check("mmain_sum", got_counts == {2: 13, 1: 107}, str(got_counts))
    check("mmain_date_clamped", _parse_data_version_tuple(m_new) == (18, 2, 5, 1), str(_parse_data_version_tuple(m_new)))
    t_pt = bytes(t_pt)
    t_lev = bytes(t_lev)
    m_orig = bytes(m_orig)

    # 6-11: End-to-end synthetic 2-partition QY8 pack + readback verification
    with tempfile.TemporaryDirectory() as td:
        src_img = Path(td) / "src.img"
        out_img = Path(td) / "out.img"
        p0_lba = 64
        geom = _choose_fat32_geometry(1024 * 1024, 512 * 1024, min_clusters=16, align_sectors=8)
        p1_sectors = 16
        exfat_blob = bytearray(p1_sectors * SECTOR)
        exfat_blob[3:11] = b"EXFAT   "
        exfat_blob[100:112] = b"CWS_TEST_123"
        exfat_blob[510:512] = b"\x55\xaa"

        with src_img.open("wb") as fh:
            pre = bytearray(p0_lba * SECTOR)
            pre[0x200:0x20A] = b"CLARION ID"
            pre[0x1FE:0x200] = b"\x55\xaa"
            struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
            struct.pack_into("<B3xB3xII", pre, 446 + 16, 0, 0x0C, p0_lba + geom["total_sectors"], p1_sectors)
            fh.write(pre)
            b = Fat32Builder(fh, p0_lba, geom)
            dm = b.mkdir(b.root_clus, "MAPAL001")
            b.add_file_bytes(dm, "B30R070R.DAT", t_pt)
            b.add_file_bytes(dm, "B38R070R.DAT", t_pt)
            b.add_file_bytes(dm, "B48R060R.DAT", t_de)
            b.add_file_bytes(dm, "LEV3456R.DAT", t_lev)
            dr = b.mkdir(b.root_clus, "REFER001")
            b.add_file_bytes(dr, "ICODE001.DAT", b"ICO")
            b.add_file_bytes(dr, "ADDRE027.DAT.cmp", b"PTCMP")
            b.add_file_bytes(dr, "ADDRE027.DAT.ind", struct.pack("<IIII", 4096, 5, 1, 0x10000))
            b.add_file_bytes(dr, "ADDRE007.DAT.cmp", b"DECMP")
            b.add_file_bytes(dr, "ADDRE007.DAT.ind", struct.pack("<IIII", 8192, 5, 1, 0x10000))
            ds = b.mkdir(b.root_clus, "SPEECH")
            dpt = b.mkdir(ds, "PT")
            b.add_file_bytes(dpt, "long_voice_filename_portuguese_01.wav", b"VOZ")
            dfr = b.mkdir(ds, "FR")
            b.add_file_bytes(dfr, "long_voice_filename_french_01.wav", b"VOIX")
            dv = b.mkdir(b.root_clus, "VER_INFO")
            b.add_file_bytes(dv, "DB_INFO.TXT", b"GEURX-30-106-100 | 0100 | 18-04\n")
            b.add_file_bytes(b.root_clus, "MMAIN001.DAT", m_orig)
            b.add_file_bytes(b.root_clus, "CMP.LST", b"old")
            b.add_file_bytes(b.root_clus, "DRSTR001.DAT", b"old")
            b.finalize()
            fh.seek((p0_lba + geom["total_sectors"]) * SECTOR)
            fh.write(exfat_blob)

        res = pack_image(
            src_img,
            out_img,
            pt,
            {"PT"},
            free_mb=0,
            min_clusters=16,
            align_sectors=8,
        )
        check("pack_kept_tiles", res["kept_tiles"] == ["B30R070R.DAT", "B38R070R.DAT", "LEV3456R.DAT"])
        check("pack_cmp_count", res["kept_cmp_count"] == 1)
        check("pack_qemu_align", res["output_bytes"] % (512 * 1024) == 0, str(res["output_bytes"]))

        with qy8_sd.Fat32Image(out_img) as out_sd:
            check("out_clarion_id", out_sd.read_clarion_id() == "CLARION ID")
            out_sd.fh.seek(0)
            out_l0 = out_sd.fh.read(SECTOR)
            out_l1 = out_sd.fh.read(SECTOR)
            check(
                "out_lba1_mbr_synced",
                out_l1[:10] == b"CLARION ID" and out_l1[446:512] == out_l0[446:512],
                "LBA 1 partition table did not match LBA 0",
            )
            r1_ent = out_sd.find_entry("REFER001")
            assert r1_ent is not None
            ref_names = [e["name"].upper() for e in out_sd.list_dir(r1_ent["cluster"])]
            check("out_refer_pt_only", "ADDRE027.DAT.CMP" in ref_names and "ADDRE007.DAT.CMP" not in ref_names, str(ref_names))
            sp_ent = out_sd.find_entry("SPEECH")
            assert sp_ent is not None
            sp_names = [e["name"].upper() for e in out_sd.list_dir(sp_ent["cluster"])]
            check("out_speech_pt_only", sp_names == ["PT"], str(sp_names))
            cmp_raw = out_sd.read_file("CMP.LST")
            check("out_cmp_lst", cmp_raw == b"\\SystemSD\\REFER001\\ADDRE027.DAT", repr(cmp_raw))
            dr_bytes = out_sd.read_file("DRSTR001.DAT")
            assert dr_bytes is not None
            dr_tree = drstr.parse(dr_bytes)
            check("out_drstr_valid", dr_tree["node_count"] == 4, str(dr_tree["node_count"]))
            verify_drstr_bfs_order(dr_bytes)
            check("out_drstr_bfs_order", True)
            dr_bad = bytearray(dr_bytes)
            root_off = dr_tree["nodes"][0]["listing_offset"]
            e0 = bytes(dr_bad[root_off : root_off + DRSTR_CHILD_REC])
            e1 = bytes(dr_bad[root_off + DRSTR_CHILD_REC : root_off + 2 * DRSTR_CHILD_REC])
            dr_bad[root_off : root_off + DRSTR_CHILD_REC] = e1
            dr_bad[root_off + DRSTR_CHILD_REC : root_off + 2 * DRSTR_CHILD_REC] = e0
            try:
                verify_drstr_bfs_order(bytes(dr_bad))
            except ValueError:
                check("neg_drstr_misaligned", True)
            else:
                check("neg_drstr_misaligned", False, "expected ValueError on swapped root dirs")
            # Check relocated P1 exFAT payload matches
            out_sd.fh.seek(out_sd.partitions[1]["byte_offset"])
            p1_back = out_sd.fh.read(p1_sectors * SECTOR)
            check("out_p1_exfat_exact", p1_back == exfat_blob)

        # HOUSE001 bbox filter & overlay test (B3A006E6.DAT = Lisbon ~38.7N, -9.2W)
        pt_hb = house_cell_box("B3A006E6.DAT")
        check("house_box_pt", 38.6 < pt_hb[0] < 38.8 and -9.3 < pt_hb[2] < -9.1, str(pt_hb))
        check(
            "house_filter_pt",
            select_house_files(["B3A006E6.DAT", "B48004A0.DAT", "BAD.DAT"], pt) == ["B3A006E6.DAT"],
        )
        m_h = bytearray(m_orig)
        struct.pack_into(">H", m_h, MMAIN_LEVEL_OFF, 2)
        m_h[MMAIN_LEVEL_OFF + 2 : MMAIN_LEVEL_OFF + 16] = struct.pack(">BB BBH BB BBH", 1, 1, 1, 0x92, 50, 5, 1, 0, 0x91, 999)
        m_h2 = rebuild_mmain(bytes(m_h), [bytes(t_pt)], house_count=42)
        h_secs, _ = _walk_level_table(m_h2)
        check("mmain_house_count", struct.unpack_from(">H", h_secs[1][1][0], 2)[0] == 42)
        ov_dir = Path(td) / "overlay"
        (ov_dir / "REFER001").mkdir(parents=True)
        (ov_dir / "REFER001" / "ADDRE027.DAT.cmp").write_bytes(b"NEWCMP")
        (ov_dir / "REFER001" / "ADDRE027.DAT.ind").write_bytes(struct.pack("<IIII", 12345, 6, 1, 0x10000))
        (ov_dir / "HOUSE001").mkdir(parents=True)
        (ov_dir / "HOUSE001" / "B38006B7.DAT").write_bytes(b"HOUSE")
        out_ov = Path(td) / "out_ov.img"
        ov_res = pack_image(src_img, out_ov, pt, {"PT"}, overlay_dir=ov_dir, free_mb=0, min_clusters=16, align_sectors=8)
        with qy8_sd.Fat32Image(out_ov) as ov_sd:
            check("overlay_cmp_replaced", ov_sd.read_file("REFER001/ADDRE027.DAT.cmp") == b"NEWCMP")
            ov_dr_raw = ov_sd.read_file("DRSTR001.DAT")
            assert ov_dr_raw is not None
            ov_dr = drstr.parse(ov_dr_raw)
            r1_node = next(n for n in ov_dr["nodes"] if n["name"] == "REFER001")
            a_ent = next(e for e in r1_node["entries"] if e["name"] == "ADDRE027.DAT")
            check("overlay_ind_size_drstr", a_ent["value"] == 12345, str(a_ent))
        check("overlay_result_ok", ov_res["kept_cmp_count"] == 1)

        # extra_bboxes keeps Azores tiles and rebuild_mmain propagates shifted bounds
        az_tiles = select_map_tiles(
            ["B30R070R.DAT", "B38R070R.DAT", "B30R080R.DAT", "B38R080R.DAT", "B38R088R.DAT", "LEV3456R.DAT"],
            pt,
            extra_bboxes=[(36.8, 39.9, -31.6, -24.8)],
        )
        check(
            "extra_bboxes_azores_tiles",
            az_tiles == ["B30R070R.DAT", "B30R080R.DAT", "B38R070R.DAT", "B38R080R.DAT", "B38R088R.DAT", "LEV3456R.DAT"],
            str(az_tiles),
        )
        m_std = bytearray(m_h2)
        m_std.extend(b"\x00" * (0x600 - len(m_std)))
        struct.pack_into(">hhhh", m_std, 0x184, 4800, 1280, -1200, 4080)
        struct.pack_into(">hh", m_std, 0x5D0, 1280, -1200)
        t_shift = bytearray(t_pt)
        struct.pack_into(">hhhh", t_shift, 0x184, 4800, 1280, -2160, 3120)
        m_shifted = rebuild_mmain(bytes(m_std), [bytes(t_shift)])
        check(
            "mmain_shifted_bounds",
            struct.unpack_from(">hhhh", m_shifted, 0x184) == (4800, 1280, -2160, 3120)
            and struct.unpack_from(">hh", m_shifted, 0x5D0) == (1280, -2160),
            str(struct.unpack_from(">hhhh", m_shifted, 0x184)),
        )

    print(f"qy8_map_pack selftest: {passed}/{passed} PASS")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Country-selectable QY8 SD card packer")
    parser.add_argument("--selftest", action="store_true", help="Run built-in synthetic tests")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("list-countries", help="List all 42 European countries supported")

    p_plan = sub.add_parser("plan", help="Show selected tiles/files and estimated size (dry run)")
    p_plan.add_argument("src", type=Path)
    p_plan.add_argument("--countries", required=True, help="Comma-separated ISO codes, e.g. PT or PT,ES")
    p_plan.add_argument("--speech", default=None, help="Speech dirs (default: selected + BE; use 'none' to drop)")
    p_plan.add_argument("--no-traffic", action="store_true", help="Drop TFTBL001/TFCAT253.DAT (868 MB)")
    p_plan.add_argument("--no-3d", action="store_true", help="Drop OBJCT001/ and HOUSE001/ (~715 MB)")
    p_plan.add_argument("--overlay", type=Path, default=None, help="Overlay dir with rebuilt MAPAL001/REFER001/REFER002/HOUSE001")

    p_pack = sub.add_parser("pack", help="Build a compact QY8 SD card image")
    p_pack.add_argument("src", type=Path)
    p_pack.add_argument("out", type=Path)
    p_pack.add_argument("--countries", required=True, help="Comma-separated ISO codes, e.g. PT or PT,ES")
    p_pack.add_argument("--speech", default=None, help="Speech dirs (default: selected + BE; use 'none' to drop)")
    p_pack.add_argument("--no-traffic", action="store_true", help="Drop TFTBL001/TFCAT253.DAT (868 MB)")
    p_pack.add_argument("--no-3d", action="store_true", help="Drop OBJCT001/ and HOUSE001/ (~715 MB)")
    p_pack.add_argument("--overlay", type=Path, default=None, help="Overlay dir with rebuilt MAPAL001/REFER001/REFER002/HOUSE001")
    p_pack.add_argument("--free-mb", type=int, default=DEFAULT_FREE_MB, help="Free space margin in FAT32 P0 (MiB)")

    args = parser.parse_args(argv)
    if args.selftest:
        return run_selftest()
    if args.cmd == "list-countries":
        for c in sorted(COUNTRIES.values(), key=lambda x: x.ordinal):
            print(f"{c.ordinal:03d}  {c.code}  {c.name:<24s}  speech={c.speech or '-'}")
        return 0
    if args.cmd == "plan":
        countries = parse_country_codes(args.countries)
        speech_dirs = parse_speech_dirs(args.speech, countries)
        with qy8_sd.Fat32Image(args.src) as src:
            plan = build_plan(
                src, countries, speech_dirs, no_traffic=args.no_traffic, no_3d=args.no_3d, overlay_dir=args.overlay
            )
        print(f"Countries:     {','.join(plan['countries'])} (ordinals {plan['ordinals']})")
        print(f"Tiles ({len(plan['kept_tiles'])}):     {', '.join(plan['kept_tiles'])}")
        print(f"REFER001:      {plan['kept_refer_count']} files")
        print(f"HOUSE001:      {plan['kept_house_count']} files")
        print(f"SPEECH:        {', '.join(plan['kept_speech_dirs']) or '(none)'}")
        print(f"Data total:    {plan['total_data_bytes'] / 1e9:.2f} GB ({plan['total_data_bytes']} B)")
        for k, v in sorted(plan["breakdown"].items(), key=lambda kv: -kv[1]):
            print(f"  {k:<16s} {v / 1e6:8.2f} MB")
        return 0
    if args.cmd == "pack":
        countries = parse_country_codes(args.countries)
        speech_dirs = parse_speech_dirs(args.speech, countries)
        res = pack_image(
            args.src,
            args.out,
            countries,
            speech_dirs,
            no_traffic=args.no_traffic,
            no_3d=args.no_3d,
            overlay_dir=args.overlay,
            free_mb=args.free_mb,
        )
        print(f"Wrote {args.out} ({res['output_bytes']} B, {res['output_bytes'] / (1024**3):.2f} GiB)")
        print(
            f"  P0 FAT32: lba={res['p0_lba']} sectors={res['p0_sectors']} "
            f"cluster={res['p0_cluster_bytes']} B clusters={res['p0_data_clusters']}"
        )
        print(f"  P1 exFAT: lba={res['p1_lba']}")
        print(f"  Tiles:    {', '.join(res['kept_tiles'])}")
        print(f"  HOUSE001: {res['kept_house_count']} files")
        print(f"  CMP.LST:  {res['kept_cmp_count']} entries; DRSTR001: {res['drstr_bytes']} B")
        print(f"  SPEECH:   {', '.join(res['kept_speech_dirs']) or '(none)'}")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
