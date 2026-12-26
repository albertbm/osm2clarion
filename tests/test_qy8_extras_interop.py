#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit & interop tests for QY8 extras CLI bridge (build.py <-> rust/qy8-extras)."""

import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TOOLS))

import build  # noqa: E402
import card_pack  # noqa: E402
import clarion_profile  # noqa: E402
import make_mmain  # noqa: E402
import qy8_extras_bridge  # noqa: E402
import qy8_map_pack  # noqa: E402
import qy8_sd  # noqa: E402


class TestQy8ExtrasBridge(unittest.TestCase):
    def test_selftest_passes(self):
        self.assertEqual(qy8_extras_bridge.run_selftest(), 0)

    def test_make_mmain_house_count_matches_card_pack(self):
        # Minimal 0x400 header with section 5 level 0 entry in level table at 0x1ac.
        hdr = bytearray(0x600)
        hdr[0x1AC:0x1B4] = struct.pack(">HBB", 1, 5, 1) + struct.pack(">BBH", 0, 0, 12)
        struct.pack_into(">hhhh", hdr, 0x184, 700, 350, -100, 400)
        struct.pack_into(">hh", hdr, 0x5D0, 350, -100)
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src = td_p / "MMAIN001.DAT"
            dst = td_p / "OUT.DAT"
            src.write_bytes(hdr)
            with mock.patch.object(sys, "argv", [
                "make_mmain.py", "--profile", "iceland", "--house-count", "42",
                "--bounds", "700,350,-100,400", str(src), str(dst),
            ]):
                make_mmain.main()
            got = dst.read_bytes()
            expected = card_pack.mmain_card(bytes(hdr), [bytes(hdr)], 42)
            # Check section 5 level 0 count equals 42 in both.
            self.assertEqual(struct.unpack_from(">H", got, 0x1B2)[0], 42)
            self.assertEqual(struct.unpack_from(">H", expected, 0x1B2)[0], 42)

    def test_area_steps_keeps_tail_and_adds_zcode_house(self):
        self.assertEqual(build.AREA_STEPS[-5:], ["card", "neighbours", "font", "cws", "check"])
        self.assertIn("zcode", build.AREA_STEPS)
        self.assertIn("house", build.AREA_STEPS)

    def test_qy8_extras_steps_skip_gracefully_without_binary(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            prof_p = td_p / "pt.toml"
            prof_p.write_text(
                'name = "pt"\n'
                'country = 620\n'
                'format = "x08-03"\n'
                '[build]\n'
                'mode = "area"\n'
                'qy8_extras = true\n'
                'point = true\n'
                'ev = true\n'
                'frway = true\n'
                'zcode = true\n'
                'house = "cities"\n'
                '[areas.pt]\n'
                'relations = [295480]\n'
                'cells = ["B38R070R"]\n'
                'bbox = [-9.6, 36.9, -6.1, 42.2]\n',
                encoding="utf-8",
            )
            P = clarion_profile.load(str(prof_p))
            plan = dict(build.area_steps(P, str(prof_p), "/b.img", str(td_p / "o.img"), str(td_p), "pt", None))
            with mock.patch.object(qy8_extras_bridge, "find_binary", return_value=None):
                for step in ("point", "ev", "frway", "zcode", "house"):
                    plan[step]()
                # own_card must not raise when binary is absent.
                files, index = plan["files"]() if "files" in plan else ({}, {})
                self.assertEqual(files, {})
                self.assertEqual(index, {})

    def test_qy8_extras_steps_dispatch_when_binary_present(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            prof_p = td_p / "pt.toml"
            prof_p.write_text(
                'name = "pt"\n'
                'country = 620\n'
                'format = "x08-03"\n'
                '[build]\n'
                'mode = "area"\n'
                'qy8_extras = true\n'
                'point = true\n'
                'ev = true\n'
                'frway = true\n'
                'zcode = true\n'
                'house = "cities"\n'
                '[areas.pt]\n'
                'relations = [295480]\n'
                'cells = ["B38R070R"]\n'
                'bbox = [-9.6, 36.9, -6.1, 42.2]\n',
                encoding="utf-8",
            )
            base_img = td_p / "base.img"
            base_img.write_bytes(b"\x00")
            pbf = td_p / "pt.pbf"
            pbf.write_bytes(b"\x00")
            fac = td_p / "factory"
            fac.mkdir()
            st = os.stat(base_img)
            (fac / ".base").write_text(f"{base_img} {st.st_size} {st.st_mtime_ns}", encoding="utf-8")
            P = clarion_profile.load(str(prof_p))
            plan = dict(build.area_steps(P, str(prof_p), str(base_img), str(td_p / "o.img"), str(td_p), "pt", str(pbf)))
            calls = []
            with mock.patch.object(qy8_extras_bridge, "find_binary", return_value="/bin/qy8-extras"), \
                    mock.patch.object(qy8_extras_bridge, "country_ordinal", return_value=27), \
                    mock.patch.object(qy8_extras_bridge, "run_step", side_effect=lambda step, **kw: calls.append((step, kw)) or {"files": {}, "index": {}}):
                for step in ("point", "ev", "frway", "zcode", "house"):
                    plan[step]()
            self.assertEqual([c[0] for c in calls], ["poi", "ev", "frway", "zcode", "house"])
            self.assertEqual(calls[0][1]["country_num"], 27)
            self.assertEqual(calls[0][1]["bbox"], (-9.6, 36.9, -6.1, 42.2))

    def test_rust_binary_selftest_if_available(self):
        exe = qy8_extras_bridge.find_binary()
        if exe is None:
            self.skipTest("qy8-extras release binary not built")
        r = subprocess.run([exe, "--selftest"], capture_output=True, text=True, check=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_real_fat32_country_ordinal_via_extract(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "dummy.img"
            p0_lba = 64
            geom = qy8_map_pack._choose_fat32_geometry(1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8)
            with img.open("wb") as fh:
                pre = bytearray(p0_lba * qy8_sd.SECTOR)
                pre[0x1FE:0x200] = b"\x55\xaa"
                struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
                fh.write(pre)
                b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
                b.mkdir(b.root_clus, "MAPAL001")
                b.finalize()
            with self.assertRaises(FileNotFoundError):
                qy8_extras_bridge.country_ordinal(img, 620)


if __name__ == "__main__":
    unittest.main()
