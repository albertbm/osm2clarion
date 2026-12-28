#!/usr/bin/env python3
"""Inspect and census Clarion QY8xxx SD card images (read-only).

Standard library only (reuses sibling ``tools/cerom.py`` and ``tools/drstr.py``).
Streams directly from raw ``.img`` files without loading 16 GB images into RAM.

Supports:
- MBR partition table parsing (1- or 2-partition cards, FAT32 P0, exFAT/FAT P1)
- Pre-partition ``CLARION ID`` and ``G3...`` WinCE XIP image (``0x02000000``)
- FAT32 walking with full VFAT Long File Name (LFN) decoding
- ``VER_INFO/DB_INFO.TXT`` and sample ``MAPAL001/*.DAT`` UTF-16BE header parsing
- Full directory/file/byte census plus ``CMP.LST`` and ``DRSTR001.DAT`` checks

Usage:
  qy8_sd.py info IMG [--json]
  qy8_sd.py census IMG [--json]
  qy8_sd.py nk3-modules IMG [--filter SUBSTR] [--json]
  qy8_sd.py --selftest
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import drstr  # noqa: E402

SECTOR = 512
OFF_CLARION_ID = 0x200
OFF_NK3 = 0x02000000
WRAPPER_HDR_SIZE = 0x200
MAX_NK3_READ = 64 * 1024 * 1024


def _decode_lfn_fragment(ent: bytes) -> str:
    raw = ent[1:11] + ent[14:26] + ent[28:32]
    out = []
    for i in range(0, len(raw), 2):
        ch = raw[i] | (raw[i + 1] << 8)
        if ch in (0x0000, 0xFFFF):
            break
        out.append(chr(ch))
    return "".join(out)


def _decode_short_name(ent: bytes) -> str:
    name = ent[0:8].decode("ascii", "replace").rstrip(" ")
    ext = ent[8:11].decode("ascii", "replace").rstrip(" ")
    return f"{name}.{ext}" if ext else name


def _cstr(buf: bytes, start: int, end: int) -> str:
    raw = buf[start:end].split(b"\x00", 1)[0]
    raw = raw.split(b"\xff", 1)[0]
    return raw.decode("ascii", "replace").strip()


def parse_tile_header(hdr: bytes) -> dict:
    """Parse common 512-byte UTF-16BE header fields from a Clarion map tile."""
    if len(hdr) < 0x140:
        raise ValueError("tile header too short")

    def field(off: int, length: int = 0x40) -> str:
        raw = hdr[off : off + length]
        # Clarion pads unused UTF-16BE slots with 0xFFFF.
        chars = []
        for i in range(0, len(raw), 2):
            code = (raw[i] << 8) | raw[i + 1]
            if code in (0x0000, 0xFFFF):
                break
            chars.append(chr(code))
        return "".join(chars).strip()

    return {
        "vendor": field(0x00, 0x40),
        "provider": field(0x40, 0x40),
        "engine": field(0x80, 0x20),
        "format_version": field(0xA0, 0x40),
        "data_version": field(0xE0, 0x40),
    }


class Fat32Image:
    """Seekable read-only reader for a raw Clarion QY8 SD card image."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.fh = self.path.open("rb")
        try:
            self.size = self.path.stat().st_size
            if self.size < SECTOR:
                raise ValueError(f"image too small: {self.size} bytes")
            self.partitions = self._read_mbr()
            if not self.partitions:
                raise ValueError("no valid MBR partition found")
            self.p0 = self.partitions[0]
            self._init_fat32(self.p0["byte_offset"])
        except Exception:
            self.fh.close()
            raise

    def close(self) -> None:
        self.fh.close()

    def __enter__(self) -> "Fat32Image":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _read_mbr(self) -> list[dict]:
        self.fh.seek(0)
        mbr = self.fh.read(SECTOR)
        if mbr[510:512] != b"\x55\xaa":
            raise ValueError("missing MBR boot signature 0x55AA")
        parts = []
        for i in range(4):
            e = mbr[446 + i * 16 : 446 + (i + 1) * 16]
            ptype = e[4]
            lba, secs = struct.unpack_from("<II", e, 8)
            if ptype != 0 and secs > 0:
                byte_off = lba * SECTOR
                byte_size = secs * SECTOR
                if byte_off + SECTOR > self.size:
                    raise ValueError(f"partition {i} starts past EOF (0x{byte_off:x} > 0x{self.size:x})")
                parts.append(
                    {
                        "index": i,
                        "type": f"0x{ptype:02x}",
                        "lba_start": lba,
                        "sectors": secs,
                        "byte_offset": byte_off,
                        "byte_size": byte_size,
                    }
                )
        return parts

    def _init_fat32(self, p_off: int) -> None:
        self.fh.seek(p_off)
        bpb = self.fh.read(SECTOR)
        if len(bpb) < SECTOR or bpb[510:512] != b"\x55\xaa":
            raise ValueError(f"missing FAT32 boot signature at 0x{p_off:x}")
        oem = bpb[3:11].decode("ascii", "replace").strip()
        bps, spc, rsvd, nfats = struct.unpack_from("<HBHB", bpb, 11)
        fatsz = struct.unpack_from("<I", bpb, 36)[0]
        root_clus = struct.unpack_from("<I", bpb, 44)[0]
        vol_label = bpb[71:82].decode("ascii", "replace").strip()
        fstype = bpb[82:90].decode("ascii", "replace").strip()
        if bps != SECTOR or spc == 0 or nfats == 0 or fatsz == 0 or root_clus < 2:
            raise ValueError(
                f"invalid FAT32 BPB at 0x{p_off:x}: bps={bps} spc={spc} nfats={nfats} fatsz={fatsz} root={root_clus}"
            )
        self.bpb = {
            "oem": oem,
            "bps": bps,
            "spc": spc,
            "cluster_bytes": bps * spc,
            "rsvd": rsvd,
            "nfats": nfats,
            "fatsz": fatsz,
            "root_clus": root_clus,
            "vol_label": vol_label,
            "fstype": fstype,
            "fat_offset": p_off + rsvd * bps,
            "data_offset": p_off + (rsvd + nfats * fatsz) * bps,
        }
        # Preload the FAT table (only ~0.9 MiB on a 16 GB card) for fast walks.
        self.fh.seek(self.bpb["fat_offset"])
        self._fat_raw = self.fh.read(fatsz * bps)

    def _next_cluster(self, clus: int) -> int:
        off = clus * 4
        if off + 4 > len(self._fat_raw):
            return 0x0FFFFFFF
        return struct.unpack_from("<I", self._fat_raw, off)[0] & 0x0FFFFFFF

    def read_chain(self, start_clus: int, max_bytes: int | None = None) -> bytes:
        out = bytearray()
        c = start_clus
        cbytes = self.bpb["cluster_bytes"]
        doff = self.bpb["data_offset"]
        seen: set[int] = set()
        while 2 <= c < 0x0FFFFFF8 and c not in seen:
            seen.add(c)
            pos = doff + (c - 2) * cbytes
            if pos >= self.size:
                break
            self.fh.seek(pos)
            to_read = cbytes if max_bytes is None else min(cbytes, max_bytes - len(out))
            out.extend(self.fh.read(to_read))
            if max_bytes is not None and len(out) >= max_bytes:
                break
            c = self._next_cluster(c)
        return bytes(out if max_bytes is None else out[:max_bytes])

    def list_dir(self, clus: int) -> list[dict]:
        raw = self.read_chain(clus)
        entries: list[dict] = []
        lfn_parts: dict[int, str] = {}
        for i in range(0, len(raw), 32):
            ent = raw[i : i + 32]
            if len(ent) < 32 or ent[0] == 0x00:
                break
            if ent[0] == 0xE5:
                lfn_parts.clear()
                continue
            attr = ent[11]
            if attr == 0x0F:
                seq = ent[0] & 0x3F
                if ent[0] & 0x40:
                    lfn_parts.clear()
                lfn_parts[seq] = _decode_lfn_fragment(ent)
                continue
            if attr & 0x08:  # volume label
                lfn_parts.clear()
                continue
            if lfn_parts:
                name = "".join(lfn_parts[k] for k in sorted(lfn_parts))
                lfn_parts.clear()
            else:
                name = _decode_short_name(ent)
            hi = struct.unpack_from("<H", ent, 20)[0]
            lo = struct.unpack_from("<H", ent, 26)[0]
            size = struct.unpack_from("<I", ent, 28)[0]
            if name in (".", ".."):
                continue
            entries.append(
                {
                    "name": name,
                    "is_dir": bool(attr & 0x10),
                    "cluster": (hi << 16) | lo,
                    "size": size,
                }
            )
        return entries

    def find_entry(self, rel_path: str) -> dict | None:
        parts = [p for p in rel_path.strip("/").split("/") if p]
        clus = self.bpb["root_clus"]
        for idx, part in enumerate(parts):
            want = part.lower()
            found = None
            for e in self.list_dir(clus):
                if e["name"].lower() == want:
                    found = e
                    break
            if found is None:
                return None
            if idx == len(parts) - 1:
                return found
            if not found["is_dir"]:
                return None
            clus = found["cluster"]
        return None

    def read_file(self, rel_path: str, max_bytes: int | None = None) -> bytes | None:
        ent = self.find_entry(rel_path)
        if ent is None or ent["is_dir"]:
            return None
        limit = ent["size"] if max_bytes is None else min(ent["size"], max_bytes)
        return self.read_chain(ent["cluster"], limit)

    def read_clarion_id(self) -> str:
        if self.size < OFF_CLARION_ID + 32:
            return ""
        self.fh.seek(OFF_CLARION_ID)
        return _cstr(self.fh.read(32), 0, 32)

    def read_nk3_header(self) -> dict | None:
        if self.size < OFF_NK3 + WRAPPER_HDR_SIZE:
            return None
        self.fh.seek(OFF_NK3)
        hdr = self.fh.read(WRAPPER_HDR_SIZE)
        if hdr[0x30:0x34] != b"SUM4" or hdr[0x1FC:0x200] != b"NKOK":
            return None
        total_len = struct.unpack_from("<I", hdr, 0)[0]
        sum4_ck = struct.unpack_from("<I", hdr, 0x34)[0]
        build = _cstr(hdr, 0x16, 0x30)
        part = _cstr(hdr, 0x50, 0x70)
        read_len = min(total_len, MAX_NK3_READ)
        if OFF_NK3 + WRAPPER_HDR_SIZE + read_len > self.size:
            return None
        self.fh.seek(OFF_NK3 + WRAPPER_HDR_SIZE)
        blob = self.fh.read(read_len)
        xip = None
        if len(blob) >= 0x4C and blob[0x40:0x44] == b"ECEC":
            try:
                import importlib
                cerom = importlib.import_module("cerom")
                rom = cerom.CERom(blob, 0)
                h = rom.hdr
                xip = {
                    "physfirst": h["physfirst"],
                    "physlast": h["physlast"],
                    "nummods": h["nummods"],
                    "numfiles": h["numfiles"],
                    "usCPUType": h["usCPUType"],
                    "ulRAMStart": h["ulRAMStart"],
                    "ulRAMEnd": h["ulRAMEnd"],
                }
            except Exception:
                xip = None
        return {
            "offset": OFF_NK3,
            "total_len": total_len,
            "build": build,
            "part": part,
            "sum4_checksum": sum4_ck,
            "xip": xip,
        }

    def read_nk3_modules(self, substr: str = "") -> dict:
        meta = self.read_nk3_header()
        if meta is None or meta["xip"] is None:
            return {"present": False, "build": None, "modules": [], "files": []}
        self.fh.seek(OFF_NK3 + WRAPPER_HDR_SIZE)
        blob = self.fh.read(min(meta["total_len"], MAX_NK3_READ))
        import importlib
        cerom = importlib.import_module("cerom")
        rom = cerom.CERom(blob, 0)
        needle = substr.lower()
        return {
            "present": True,
            "build": meta["build"],
            "part": meta["part"],
            "modules": [m["name"] for m in rom.modules() if needle in str(m.get("name") or "").lower()],
            "files": [f["name"] for f in rom.files() if needle in str(f.get("name") or "").lower()],
        }

    def read_extra_partitions(self) -> list[dict]:
        extras = []
        for p in self.partitions[1:]:
            self.fh.seek(p["byte_offset"])
            bpb = self.fh.read(SECTOR)
            oem = bpb[3:11].decode("ascii", "replace").strip() if len(bpb) >= 11 else ""
            fstype = "exFAT" if bpb[3:11] == b"EXFAT   " else (
                bpb[82:90].decode("ascii", "replace").strip() if len(bpb) >= 90 else "unknown"
            )
            extras.append({**p, "oem": oem, "fs": fstype})
        return extras

    def info(self) -> dict:
        db_raw = self.read_file("VER_INFO/DB_INFO.TXT")
        db_lines = db_raw.decode("ascii", "replace").splitlines() if db_raw else []
        tile_hdr = None
        mapal = self.find_entry("MAPAL001")
        sample_tile = None
        if mapal and mapal["is_dir"]:
            for e in self.list_dir(mapal["cluster"]):
                if not e["is_dir"] and e["name"].upper().endswith(".DAT") and e["size"] >= 512:
                    sample_tile = e["name"]
                    tile_hdr = parse_tile_header(self.read_chain(e["cluster"], 512))
                    break
        return {
            "size": self.size,
            "clarion_id": self.read_clarion_id(),
            "partitions": self.partitions,
            "extra_partitions": self.read_extra_partitions(),
            "bpb": {k: v for k, v in self.bpb.items() if k not in ("fat_offset", "data_offset")},
            "nk3": self.read_nk3_header(),
            "db_info": db_lines,
            "sample_tile": sample_tile,
            "sample_tile_header": tile_hdr,
        }

    def census(self) -> dict:
        total_dirs = 0
        total_files = 0
        total_bytes = 0
        top_level: dict[str, dict] = {}
        refer_cmp = 0
        refer_ind = 0
        refer_other = 0
        mapal_tiles = 0
        mapal_lev = False

        def walk(clus: int, top: str | None) -> tuple[int, int, int]:
            nonlocal total_dirs, total_files, total_bytes
            nonlocal refer_cmp, refer_ind, refer_other, mapal_tiles, mapal_lev
            d_cnt = f_cnt = b_cnt = 0
            for e in self.list_dir(clus):
                bucket = top if top is not None else e["name"]
                if e["is_dir"]:
                    total_dirs += 1
                    d_cnt += 1
                    if e["cluster"] >= 2:
                        sd, sf, sb = walk(e["cluster"], bucket)
                        d_cnt += sd
                        f_cnt += sf
                        b_cnt += sb
                        if top is None:
                            top_level[bucket] = {"dirs": sd, "files": sf, "bytes": sb}
                else:
                    total_files += 1
                    total_bytes += e["size"]
                    f_cnt += 1
                    b_cnt += e["size"]
                    if top is None:
                        top_level[bucket] = {"dirs": 0, "files": 1, "bytes": e["size"]}
                    elif top.upper() == "REFER001":
                        up = e["name"].upper()
                        if up.endswith(".CMP"):
                            refer_cmp += 1
                        elif up.endswith(".IND"):
                            refer_ind += 1
                        else:
                            refer_other += 1
                    elif top.upper() == "MAPAL001":
                        up = e["name"].upper()
                        if up == "LEV3456R.DAT":
                            mapal_lev = True
                        elif up.endswith(".DAT"):
                            mapal_tiles += 1
            return d_cnt, f_cnt, b_cnt

        walk(self.bpb["root_clus"], None)

        cmp_lst_raw = self.read_file("CMP.LST")
        cmp_lst_entries = (
            [x.decode("ascii", "replace") for x in cmp_lst_raw.split(b"\x00") if x]
            if cmp_lst_raw
            else []
        )

        drstr_raw = self.read_file("DRSTR001.DAT")
        drstr_summary = None
        if drstr_raw:
            try:
                parsed = drstr.parse(drstr_raw)
                drstr_summary = {
                    "size": len(drstr_raw),
                    "node_count": parsed["node_count"],
                    "entry_total": sum(n["entry_count"] for n in parsed["nodes"]),
                }
            except Exception as exc:
                drstr_summary = {"size": len(drstr_raw), "error": str(exc)}

        return {
            "total_dirs": total_dirs,
            "total_files": total_files,
            "total_bytes": total_bytes,
            "top_level": top_level,
            "mapal001": {"tiles": mapal_tiles, "has_lev3456r": mapal_lev},
            "refer001": {"cmp": refer_cmp, "ind": refer_ind, "other": refer_other},
            "cmp_lst_count": len(cmp_lst_entries),
            "drstr": drstr_summary,
        }


# ---------------------------------------------------------------------------
# Synthetic selftest
# ---------------------------------------------------------------------------


def _make_lfn_entries(name: str, short_alias: bytes) -> bytes:
    # Checksum of 11-byte 8.3 name
    s = 0
    for b in short_alias:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    u16 = name.encode("utf-16-le") + b"\x00\x00"
    chunks = [u16[i : i + 26] for i in range(0, len(u16), 26)]
    out = bytearray()
    for idx in range(len(chunks), 0, -1):
        chunk = chunks[idx - 1].ljust(26, b"\xff")
        seq = idx | (0x40 if idx == len(chunks) else 0x00)
        ent = bytearray(32)
        ent[0] = seq
        ent[1:11] = chunk[0:10]
        ent[11] = 0x0F
        ent[13] = s
        ent[14:26] = chunk[10:22]
        ent[28:32] = chunk[22:26]
        out.extend(ent)
    return bytes(out)


def _short_entry(short_11: bytes, attr: int, clus: int, size: int) -> bytes:
    ent = bytearray(32)
    ent[0:11] = short_11
    ent[11] = attr
    struct.pack_into("<H", ent, 20, (clus >> 16) & 0xFFFF)
    struct.pack_into("<H", ent, 26, clus & 0xFFFF)
    struct.pack_into("<I", ent, 28, size)
    return bytes(ent)


def _build_synthetic_sd() -> bytes:
    p_lba = 2
    spc = 1
    rsvd = 1
    nfats = 1
    fatsz = 1
    nclus = 16
    p_secs = rsvd + nfats * fatsz + nclus * spc
    total_secs = p_lba + p_secs
    img = bytearray(total_secs * SECTOR)

    # MBR with single FAT32 LBA (0x0c) partition
    struct.pack_into("<BBBBBBBBII", img, 446, 0, 0, 0, 0, 0x0C, 0, 0, 0, p_lba, p_secs)
    img[510:512] = b"\x55\xaa"
    img[OFF_CLARION_ID : OFF_CLARION_ID + 10] = b"CLARION ID"

    p_off = p_lba * SECTOR
    img[p_off : p_off + 3] = b"\xeb\x58\x90"
    img[p_off + 3 : p_off + 11] = b"MSDOS5.0"
    struct.pack_into("<HBHB", img, p_off + 11, SECTOR, spc, rsvd, nfats)
    struct.pack_into("<I", img, p_off + 36, fatsz)
    struct.pack_into("<I", img, p_off + 44, 2)  # root cluster
    img[p_off + 71 : p_off + 82] = b"TESTCARD   "
    img[p_off + 82 : p_off + 90] = b"FAT32   "
    img[p_off + 510 : p_off + 512] = b"\x55\xaa"

    fat_off = p_off + rsvd * SECTOR
    data_off = fat_off + nfats * fatsz * SECTOR

    def set_fat(c: int, val: int) -> None:
        struct.pack_into("<I", img, fat_off + c * 4, val)

    def write_clus(c: int, payload: bytes) -> None:
        pos = data_off + (c - 2) * SECTOR
        img[pos : pos + len(payload)] = payload

    for c in range(2, 11):
        set_fat(c, 0x0FFFFFFF)

    # Tile header (512 B UTF-16BE)
    tile = bytearray(512)
    for off, txt, span in [
        (0x00, "CLARION", 0x40),
        (0x40, "ZENRIN", 0x40),
        (0x80, "CLA-NAVI06-01", 0x20),
        (0xA0, "FORMAT VERSION X08-03-00", 0x40),
        (0xE0, "DATA VERSION 18/02/05/01", 0x40),
    ]:
        enc = txt.encode("utf-16-be")
        tile[off : off + span] = enc.ljust(span, b"\xff")

    db_txt = b"GEURX-30-106-100\r\n0100\r\n18-04\r\n"
    cmp_lst = b"REFER001/ADDRE001.DAT\x00"

    # Root dir (cluster 2): VER_INFO (3), MAPAL001 (4), REFER001 (5), CMP.LST (6)
    root = (
        _short_entry(b"VER_INFO   ", 0x10, 3, 0)
        + _short_entry(b"MAPAL001   ", 0x10, 4, 0)
        + _short_entry(b"REFER001   ", 0x10, 5, 0)
        + _short_entry(b"CMP     LST", 0x20, 6, len(cmp_lst))
    )
    write_clus(2, root)
    write_clus(3, _short_entry(b"DB_INFO TXT", 0x20, 7, len(db_txt)))
    write_clus(4, _short_entry(b"B28R070RDAT", 0x20, 8, len(tile)))
    refer = (
        _make_lfn_entries("ADDRE001.DAT.cmp", b"ADDRE0~1CMP")
        + _short_entry(b"ADDRE0~1CMP", 0x20, 9, 12)
        + _make_lfn_entries("ADDRE001.DAT.ind", b"ADDRE0~1IND")
        + _short_entry(b"ADDRE0~1IND", 0x20, 10, 16)
    )
    write_clus(5, refer)
    write_clus(6, cmp_lst)
    write_clus(7, db_txt)
    write_clus(8, bytes(tile))
    write_clus(9, b"0123456789ab")
    write_clus(10, b"0123456789abcdef")
    return bytes(img)


def selftest() -> int:
    checks = 0
    fails = 0

    def check(name: str, cond: bool) -> None:
        nonlocal checks, fails
        checks += 1
        if not cond:
            fails += 1
            print(f"FAIL: {name}")

    raw = _build_synthetic_sd()
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "synth.img"
        p.write_bytes(raw)

        with Fat32Image(p) as sd:
            info = sd.info()
            check("clarion id parsed", info["clarion_id"] == "CLARION ID")
            check("single partition", len(info["partitions"]) == 1)
            check("db_info line 1", info["db_info"][0] == "GEURX-30-106-100")
            check("db_info line 2", info["db_info"][1] == "0100")
            check("sample tile found", info["sample_tile"] == "B28R070R.DAT")
            th = info["sample_tile_header"]
            check("tile provider ZENRIN", th["provider"] == "ZENRIN")
            check("tile engine CLA-NAVI06-01", th["engine"] == "CLA-NAVI06-01")
            check("tile format X08-03-00", th["format_version"] == "FORMAT VERSION X08-03-00")

            cen = sd.census()
            check("census total_dirs == 3", cen["total_dirs"] == 3)
            check("census total_files == 5", cen["total_files"] == 5)
            check("mapal001 tiles == 1", cen["mapal001"]["tiles"] == 1)
            check("refer001 LFN cmp/ind pair", cen["refer001"] == {"cmp": 1, "ind": 1, "other": 0})
            check("cmp_lst_count == 1", cen["cmp_lst_count"] == 1)

        # Negative controls
        bad_mbr = Path(td) / "bad_mbr.img"
        bad_mbr.write_bytes(b"\x00" * 1024)
        try:
            Fat32Image(bad_mbr)
            check("rejects missing MBR signature", False)
        except ValueError:
            check("rejects missing MBR signature", True)

        bad_bpb = bytearray(raw)
        bad_bpb[2 * SECTOR + 11 : 2 * SECTOR + 13] = b"\x00\x00"
        p_bpb = Path(td) / "bad_bpb.img"
        p_bpb.write_bytes(bytes(bad_bpb))
        try:
            Fat32Image(p_bpb)
            check("rejects corrupt BPB", False)
        except ValueError:
            check("rejects corrupt BPB", True)

        p_short = Path(td) / "short.img"
        p_short.write_bytes(b"tiny")
        try:
            Fat32Image(p_short)
            check("rejects truncated image", False)
        except ValueError:
            check("rejects truncated image", True)

    print(f"qy8_sd selftest: {'OK' if fails == 0 else 'FAIL'} ({checks} checks, {fails} failed)")
    return 0 if fails == 0 else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Inspect and census Clarion QY8xxx SD card images.")
    ap.add_argument("--selftest", action="store_true", help="Run synthetic unit tests")
    sub = ap.add_subparsers(dest="cmd")

    for name, h in [
        ("info", "Show MBR, pre-partition NK3, FAT32 BPB, DB_INFO.TXT, and tile header"),
        ("census", "Walk FAT32 filesystem and report counts/bytes"),
    ]:
        p = sub.add_parser(name, help=h)
        p.add_argument("img", type=Path)
        p.add_argument("--json", action="store_true")

    p_nk3 = sub.add_parser("nk3-modules", help="List modules in pre-partition G3... XIP image")
    p_nk3.add_argument("img", type=Path)
    p_nk3.add_argument("--filter", default="")
    p_nk3.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.cmd:
        ap.print_help()
        return 2

    with Fat32Image(args.img) as sd:
        if args.cmd == "info":
            res = sd.info()
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"Image size:  {res['size']} bytes ({res['size'] / (1024**3):.2f} GiB)")
                print(f"CLARION ID:  {res['clarion_id']!r}")
                for p in res["partitions"]:
                    print(
                        f"Partition {p['index']}: type={p['type']} lba={p['lba_start']} "
                        f"sectors={p['sectors']} offset=0x{p['byte_offset']:x} size={p['byte_size']} B"
                    )
                for ep in res["extra_partitions"]:
                    print(f"  Part {ep['index']} FS: {ep['fs']} (oem={ep['oem']!r})")
                b = res["bpb"]
                print(
                    f"FAT32 P0:    oem={b['oem']!r} bps={b['bps']} spc={b['spc']} "
                    f"cluster={b['cluster_bytes']} B rsvd={b['rsvd']} fats={b['nfats']} "
                    f"fatsz={b['fatsz']} label={b['vol_label']!r}"
                )
                if res["nk3"]:
                    n = res["nk3"]
                    x = n["xip"]
                    x_str = (
                        f"cpu=0x{x['usCPUType']:04x} mods={x['nummods']} files={x['numfiles']} "
                        f"phys=0x{x['physfirst']:08x}..0x{x['physlast']:08x}"
                        if x
                        else "no XIP"
                    )
                    print(
                        f"NK3 @0x{n['offset']:x}: {n['build']} (part {n['part']}, "
                        f"len=0x{n['total_len']:x}) {x_str}"
                    )
                if res["db_info"]:
                    print(f"DB_INFO.TXT: {' | '.join(res['db_info'][:5])}")
                if res["sample_tile_header"]:
                    th = res["sample_tile_header"]
                    print(
                        f"Tile {res['sample_tile']}: {th['vendor']} / {th['provider']} / "
                        f"{th['engine']} / {th['format_version']} / {th['data_version']}"
                    )
            return 0

        if args.cmd == "census":
            res = sd.census()
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"Total dirs:  {res['total_dirs']}")
                print(f"Total files: {res['total_files']}")
                print(f"Total bytes: {res['total_bytes']} ({res['total_bytes'] / (1024**3):.2f} GiB)")
                print(
                    f"MAPAL001:    {res['mapal001']['tiles']} tiles "
                    f"(LEV3456R.DAT={'yes' if res['mapal001']['has_lev3456r'] else 'no'})"
                )
                r1 = res["refer001"]
                print(f"REFER001:    {r1['cmp']} .cmp / {r1['ind']} .ind / {r1['other']} other")
                print(f"CMP.LST:     {res['cmp_lst_count']} entries")
                if res["drstr"]:
                    ds = res["drstr"]
                    print(
                        f"DRSTR001:    {ds['size']} B, {ds.get('node_count')} nodes, "
                        f"{ds.get('entry_total')} entries"
                    )
                print("Top-level:")
                for k, v in sorted(res["top_level"].items()):
                    print(f"  {k:<24} dirs={v['dirs']:<3} files={v['files']:<5} bytes={v['bytes']}")
            return 0

        if args.cmd == "nk3-modules":
            res = sd.read_nk3_modules(args.filter)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                if not res["present"]:
                    print("no pre-partition NK3 XIP image found")
                    return 1
                print(f"NK3 {res['build']} (part {res['part']}) modules ({len(res['modules'])}): {', '.join(res['modules'])}")
            return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
