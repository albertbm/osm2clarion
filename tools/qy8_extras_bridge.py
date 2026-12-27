#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bridge between ``build.py`` and the native Rust ``qy8-extras`` CLI.

Supports QY8 (``X08-03-00``) area-mode builds for:
  - ``ev``:    ``REFER002/POINT<nnn>.DAT`` + ``REFER002/COORD001.DAT``
  - ``poi``:   ``REFER001/POINT<nnn>.DAT.{cmp,ind}``
  - ``frway``: ``REFER001/FRWAY<nnn>.DAT.{cmp,ind}``
  - ``zcode``: ``REFER001/ZCODE<nnn>.DAT.{cmp,ind}``
  - ``house``: ``HOUSE001/B*.DAT`` (per-building 3D heights)

Uses ``fatread.py`` and ``icode_io.py`` so it stays decoupled from GUI code
and matches the exact ``card.json`` manifest convention of ``tools/addr/``.

Usage:
  python3 tools/qy8_extras_bridge.py --selftest
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import fatread  # noqa: E402
import icode_io  # noqa: E402

REPO_ROOT = Path(HERE).resolve().parent
VALID_STEPS = ("ev", "poi", "frway", "zcode", "house")
_EXT = ".exe" if os.name == "nt" else ""


def find_binary(explicit: str | None = None) -> str | None:
    """Locate the compiled ``qy8-extras`` executable, or ``None`` if absent."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    for env_key in ("OSM2CLARION_EXTRAS_BIN", "OSM2LEAF_EXTRAS_BIN"):
        env_val = os.environ.get(env_key)
        if env_val:
            candidates.append(Path(env_val))
    candidates.extend([
        REPO_ROOT / "rust" / "qy8-extras" / "target" / "release" / f"qy8-extras{_EXT}",
        REPO_ROOT / "rust" / "qy8-extras" / "target" / "release" / "qy8-extras",
        REPO_ROOT / f"qy8-extras{_EXT}",
        REPO_ROOT / "qy8-extras",
    ])
    if os.name != "nt":
        candidates.append(Path("/tmp/qy8-extras-target/release/qy8-extras"))
    for cand in candidates:
        if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
            return str(cand)
    found = shutil.which("qy8-extras")
    return found


def plain_size_from_ind(ind_path: Path) -> int:
    """Return uncompressed payload byte count from a Clarion ``.ind`` header."""
    data = ind_path.read_bytes()
    if len(data) < 4:
        raise ValueError(f"truncated .ind file: {ind_path}")
    return int(struct.unpack_from("<I", data, 0)[0])


def country_ordinal(card_path: str | Path, iso_numeric: int) -> int:
    """Return the 1-based Clarion country ordinal (``POINT027`` -> ``27``)."""
    with fatread.Fat32(str(card_path)) as fs:
        for p, sz, clus, _ in fs.walk():
            if sz is not None and p.strip("/").upper() == "REFER001/ICODE001.DAT":
                raw = b"".join(fs.chunks(clus, sz))[:sz]
                return int(icode_io.iso_ordinal(raw, iso_numeric)) + 1
    raise FileNotFoundError(f"REFER001/ICODE001.DAT not found in {card_path}")


def _decompress_cmp(cmp_bytes: bytes, ind_bytes: bytes) -> bytes:
    if len(ind_bytes) < 16:
        raise ValueError("truncated .ind header")
    plain_len, _, blocks, _ = struct.unpack_from("<IIII", ind_bytes, 0)
    if len(ind_bytes) < 16 + 4 * blocks:
        raise ValueError("truncated .ind block table")
    offs = list(struct.unpack_from(f"<{blocks}I", ind_bytes, 16)) + [len(cmp_bytes)]
    out = b"".join(zlib.decompress(cmp_bytes[offs[i] : offs[i + 1]]) for i in range(blocks))
    if len(out) != plain_len:
        raise ValueError(f"decompressed length {len(out)} != header {plain_len}")
    return out


def extract_stock(card_path: str | Path, country_num: int, stock_dir: Path) -> dict[str, Path]:
    """Extract stock ``REFER001``/``REFER002``/template inputs needed by ``qy8-extras``."""
    stock_dir.mkdir(parents=True, exist_ok=True)
    n3 = f"{country_num:03d}"
    want: dict[str, str] = {
        f"REFER002/POINT{n3}.DAT": "ev_stock.DAT",
        "REFER002/COORD001.DAT": "coord_stock.DAT",
        f"REFER001/POINT{n3}.DAT.CMP": "point_stock.cmp",
        f"REFER001/POINT{n3}.DAT.IND": "point_stock.ind",
        f"REFER001/ZCODE{n3}.DAT.CMP": "zcode_stock.cmp",
        f"REFER001/ZCODE{n3}.DAT.IND": "zcode_stock.ind",
        f"REFER001/FRWAY{n3}.DAT.CMP": "frway_stock.cmp",
        f"REFER001/FRWAY{n3}.DAT.IND": "frway_stock.ind",
    }
    found: dict[str, Path] = {}
    tpl_pick: tuple[str, int, int] | None = None
    with fatread.Fat32(str(card_path)) as fs:
        for p, sz, clus, _ in fs.walk():
            if sz is None:
                continue
            up = p.strip("/").upper()
            if up in want:
                dst = stock_dir / want[up]
                data = b"".join(fs.chunks(clus, sz))[:sz]
                dst.write_bytes(data)
                found[want[up]] = dst
            elif up.startswith("MAPAL001/B") and up.endswith(".DAT"):
                if tpl_pick is None or up < tpl_pick[0]:
                    tpl_pick = (up, clus, sz)
        if tpl_pick is not None:
            _, t_clus, t_sz = tpl_pick
            t_dst = stock_dir / "template.DAT"
            t_dst.write_bytes(b"".join(fs.chunks(t_clus, t_sz))[:t_sz])
            found["template.DAT"] = t_dst

    pcmp = found.get("point_stock.cmp")
    pind = found.get("point_stock.ind")
    if pcmp is not None and pind is not None:
        plain = _decompress_cmp(pcmp.read_bytes(), pind.read_bytes())
        pdst = stock_dir / "point_stock.DAT"
        pdst.write_bytes(plain)
        found["point_stock.DAT"] = pdst
    return found


def write_card_manifest(out_dir: Path) -> dict[str, object]:
    """Scan ``out_dir/{REFER001,REFER002,HOUSE001}`` and write ``out_dir/card.json``."""
    files: dict[str, str] = {}
    index: dict[str, int] = {}
    for folder in ("REFER001", "REFER002", "HOUSE001"):
        sub = out_dir / folder
        if not sub.is_dir():
            continue
        for entry in sorted(sub.iterdir()):
            if not entry.is_file():
                continue
            rel = f"{folder}/{entry.name}"
            files[rel] = rel
            up = entry.name.upper()
            if up.endswith(".DAT.CMP"):
                ind = sub / (entry.name[:-4] + ".ind")
                if not ind.is_file():
                    ind = sub / (entry.name[:-4] + ".IND")
                if not ind.is_file():
                    raise FileNotFoundError(f"missing .ind for {entry}")
                plain_name = entry.name[:-4]
                index[f"{folder}:{plain_name}"] = plain_size_from_ind(ind)
            elif up.endswith(".DAT.IND"):
                continue
            else:
                index[f"{folder}:{entry.name}"] = entry.stat().st_size
    manifest: dict[str, object] = {"files": files, "index": index}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "card.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def _format_bbox(bbox: tuple[float, float, float, float]) -> str:
    lon_min, lat_min, lon_max, lat_max = bbox
    return f"{lon_min},{lat_min},{lon_max},{lat_max}"


def build_command(
    step: str,
    *,
    exe: str,
    stock_dir: Path,
    pbf: Path,
    out_dir: Path,
    country_num: int,
    bbox: tuple[float, float, float, float],
    tiles: list[str] | tuple[str, ...] = (),
    shapes: list[str] | tuple[str, ...] = (),
    boundary: str | Path | None = None,
    refs: str | None = None,
    house_mode: str = "cities",
    floors: int = 1,
    adm_lang: int = 0,
    fmt: str | None = None,
) -> list[str]:
    """Build the exact ``qy8-extras`` argv for ``step``."""
    if step not in VALID_STEPS:
        raise ValueError(f"unknown qy8-extras step: {step!r}")
    bbox_arg = f"--bbox={_format_bbox(bbox)}"
    if step == "ev":
        return [
            exe, "ev",
            str(stock_dir / "ev_stock.DAT"),
            str(stock_dir / "coord_stock.DAT"),
            str(stock_dir / "point_stock.DAT"),
            str(out_dir),
            "--pbf", str(pbf),
            *(["--boundary", str(boundary)] if boundary else []),
            "--country-num", str(country_num),
            bbox_arg,
        ]
    if step == "zcode":
        return [
            exe, "zcode",
            str(stock_dir / "zcode_stock.cmp"),
            str(stock_dir / "zcode_stock.ind"),
            str(pbf),
            str(stock_dir / "point_stock.DAT"),
            str(out_dir),
            "--country-num", str(country_num),
            bbox_arg,
        ]
    if step == "frway":
        cmd = [
            exe, "frway",
            str(stock_dir / "frway_stock.cmp"),
            str(stock_dir / "frway_stock.ind"),
            str(stock_dir / "point_stock.DAT"),
            str(out_dir),
            "--pbf", str(pbf),
            *(["--boundary", str(boundary)] if boundary else []),
            *(["--refs", refs] if refs else []),
            "--country-num", str(country_num),
            bbox_arg,
        ]
        if tiles:
            cmd += ["--tiles", *map(str, tiles)]
        if shapes:
            cmd += ["--shapes", *map(str, shapes)]
        return cmd
    if step == "poi":
        cmd = [
            exe, "poi",
            str(stock_dir / "point_stock.cmp"),
            str(stock_dir / "point_stock.ind"),
            str(pbf),
            str(out_dir),
            *(["--boundary", str(boundary)] if boundary else []),
            "--adm-lang", str(adm_lang),
            "--country-num", str(country_num),
            bbox_arg,
        ]
        if tiles:
            cmd += ["--tiles", *map(str, tiles)]
        return cmd
    # house
    cmd = [
        exe, "house",
        "--pbf", str(pbf),
        "--out-dir", str(out_dir),
        "--house-mode", house_mode,
        "--floors", str(floors),
        *(["--format", fmt] if fmt in ("x08-02", "x08-03") else []),
        bbox_arg,
    ]
    tpl = stock_dir / "template.DAT"
    if tpl.is_file():
        cmd += ["--template", str(tpl)]
    if boundary:
        cmd += ["--boundary", str(boundary)]
    return cmd


def _required_stock_files(step: str) -> tuple[str, ...]:
    if step == "ev":
        return ("ev_stock.DAT", "coord_stock.DAT", "point_stock.DAT")
    if step == "zcode":
        return ("zcode_stock.cmp", "zcode_stock.ind", "point_stock.DAT")
    if step == "frway":
        return ("frway_stock.cmp", "frway_stock.ind", "point_stock.DAT")
    if step == "poi":
        return ("point_stock.cmp", "point_stock.ind")
    return ()


def run_step(
    step: str,
    *,
    card: str | Path,
    pbf: str | Path,
    out_dir: str | Path,
    country_num: int,
    bbox: tuple[float, float, float, float],
    tiles: list[str] | tuple[str, ...] = (),
    shapes: list[str] | tuple[str, ...] = (),
    boundary: str | Path | None = None,
    refs: str | None = None,
    house_mode: str = "cities",
    floors: int = 1,
    adm_lang: int = 0,
    fmt: str | None = None,
    binary: str | None = None,
) -> dict[str, object]:
    """Run one ``qy8-extras`` step for ``build.py`` and write ``card.json``."""
    if step not in VALID_STEPS:
        raise ValueError(f"unknown qy8-extras step: {step!r}")
    exe = find_binary(binary)
    if exe is None:
        raise FileNotFoundError("qy8-extras binary not found; build rust/qy8-extras first")
    out_path = Path(out_dir)
    if out_path.exists():
        shutil.rmtree(out_path)
    out_path.mkdir(parents=True, exist_ok=True)
    stock_dir = Path(tempfile.mkdtemp(prefix=f"qy8_stock_{step}_"))
    try:
        found = extract_stock(card, country_num, stock_dir)
        missing = [name for name in _required_stock_files(step) if name not in found]
        if missing:
            raise FileNotFoundError(
                f"card missing stock input(s) for QY8 {step} (country {country_num:03d}): {', '.join(missing)}"
            )
        cmd = build_command(
            step,
            exe=exe,
            stock_dir=stock_dir,
            pbf=Path(pbf),
            out_dir=out_path,
            country_num=country_num,
            bbox=bbox,
            tiles=tiles,
            shapes=shapes,
            boundary=boundary,
            refs=refs,
            house_mode=house_mode,
            floors=floors,
            adm_lang=adm_lang,
            fmt=fmt,
        )
        print("\n$", " ".join(cmd), flush=True)
        subprocess.run(cmd, check=True)
    finally:
        shutil.rmtree(stock_dir, ignore_errors=True)
    return write_card_manifest(out_path)


def run_selftest() -> int:
    import qy8_map_pack
    import qy8_sd

    passed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"FAIL {name}: {detail}")
        passed += 1

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        # 1. find_binary honors explicit path.
        fake_bin = td_p / f"qy8-extras{_EXT}"
        fake_bin.write_bytes(b"#!/bin/sh\n")
        if os.name != "nt":
            fake_bin.chmod(0o755)
        check("find_binary_explicit", find_binary(str(fake_bin)) == str(fake_bin))

        # 2. plain_size_from_ind and write_card_manifest.
        r1 = td_p / "out" / "REFER001"
        r2 = td_p / "out" / "REFER002"
        hs = td_p / "out" / "HOUSE001"
        r1.mkdir(parents=True)
        r2.mkdir(parents=True)
        hs.mkdir(parents=True)
        pt_plain = b"POINT-DATA-" * 64
        pt_cmp = zlib.compress(pt_plain)
        pt_ind = struct.pack("<IIIII", len(pt_plain), len(pt_cmp), 1, 0x10000, 0)
        (r1 / "POINT027.DAT.cmp").write_bytes(pt_cmp)
        (r1 / "POINT027.DAT.ind").write_bytes(pt_ind)
        (r2 / "POINT027.DAT").write_bytes(b"EVDATA")
        (hs / "B38R070R.DAT").write_bytes(b"HOUSEDAT")
        check("plain_size_from_ind", plain_size_from_ind(r1 / "POINT027.DAT.ind") == len(pt_plain))
        manifest = write_card_manifest(td_p / "out")
        check(
            "manifest_files_and_index",
            manifest["files"] == {
                "HOUSE001/B38R070R.DAT": "HOUSE001/B38R070R.DAT",
                "REFER001/POINT027.DAT.cmp": "REFER001/POINT027.DAT.cmp",
                "REFER001/POINT027.DAT.ind": "REFER001/POINT027.DAT.ind",
                "REFER002/POINT027.DAT": "REFER002/POINT027.DAT",
            }
            and manifest["index"] == {
                "HOUSE001:B38R070R.DAT": 8,
                "REFER001:POINT027.DAT": len(pt_plain),
                "REFER002:POINT027.DAT": 6,
            },
            str(manifest),
        )

        # 3. extract_stock reads synthetic FAT32 image cleanly via fatread.Fat32.
        img = td_p / "stock.img"
        p0_lba = 64
        geom = qy8_map_pack._choose_fat32_geometry(1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8)
        with img.open("wb") as fh:
            pre = bytearray(p0_lba * qy8_sd.SECTOR)
            pre[0x1FE:0x200] = b"\x55\xaa"
            struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
            fh.write(pre)
            b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
            dr1 = b.mkdir(b.root_clus, "REFER001")
            dr2 = b.mkdir(b.root_clus, "REFER002")
            dmp = b.mkdir(b.root_clus, "MAPAL001")
            b.add_file_bytes(dr1, "POINT027.DAT.cmp", pt_cmp)
            b.add_file_bytes(dr1, "POINT027.DAT.ind", pt_ind)
            b.add_file_bytes(dr1, "ZCODE027.DAT.cmp", pt_cmp)
            b.add_file_bytes(dr1, "ZCODE027.DAT.ind", pt_ind)
            b.add_file_bytes(dr2, "POINT027.DAT", b"EV")
            b.add_file_bytes(dr2, "COORD001.DAT", b"CO")
            b.add_file_bytes(dmp, "B38R070R.DAT", b"T" * 128)
            b.finalize()
        extracted = extract_stock(img, 27, td_p / "stock")
        check(
            "extract_stock_keys",
            set(extracted) >= {"ev_stock.DAT", "coord_stock.DAT", "point_stock.cmp", "point_stock.ind", "point_stock.DAT", "zcode_stock.cmp", "zcode_stock.ind", "template.DAT"}
            and extracted["point_stock.DAT"].read_bytes() == pt_plain,
            str(sorted(extracted)),
        )

        # 4. build_command formats lon_min,lat_min,lon_max,lat_max bbox.
        cmd_ev = build_command(
            "ev",
            exe="qy8-extras",
            stock_dir=td_p / "stock",
            pbf=td_p / "pt.pbf",
            out_dir=td_p / "out",
            country_num=27,
            bbox=(-9.6, 36.9, -6.1, 42.2),
        )
        check("build_command_ev_bbox", "--bbox=-9.6,36.9,-6.1,42.2" in cmd_ev and cmd_ev[1] == "ev", str(cmd_ev))

    print(f"qy8_extras_bridge selftest: {passed}/{passed} PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if "--selftest" in argv:
        return run_selftest()
    print(__doc__ or "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
