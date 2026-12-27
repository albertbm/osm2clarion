#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic tests for experimental QY7 (X08-02) extras support in Rust + bridge."""

import os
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
import clarion_profile  # noqa: E402
import qy8_extras_bridge  # noqa: E402


class TestQy7ExtrasExperimental(unittest.TestCase):
    def test_build_command_passes_x08_02_format_for_house(self):
        cmd = qy8_extras_bridge.build_command(
            "house",
            exe="qy8-extras",
            stock_dir=Path("/tmp/s"),
            pbf=Path("/tmp/fi.pbf"),
            out_dir=Path("/tmp/out"),
            country_num=7,
            bbox=(19.0, 59.7, 31.6, 70.1),
            fmt="x08-02",
        )
        self.assertIn("--format", cmd)
        self.assertEqual(cmd[cmd.index("--format") + 1], "x08-02")

    def test_qy7_zcode_and_house_dispatch_only_with_qy8_extras_opt_in(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            prof_p = td_p / "fi.toml"
            prof_p.write_text(
                'name = "fi"\n'
                'country = 246\n'
                'format = "x08-02"\n'
                '[build]\n'
                'mode = "area"\n'
                'qy8_extras = true\n'
                'zcode = true\n'
                'house = "cities"\n'
                '[areas.fi]\n'
                'relations = [54224]\n'
                'cells = ["B58R050R"]\n'
                'bbox = [19.0, 59.7, 31.6, 70.1]\n',
                encoding="utf-8",
            )
            base_img = td_p / "base.img"
            base_img.write_bytes(b"\x00")
            pbf = td_p / "fi.pbf"
            pbf.write_bytes(b"\x00")
            fac = td_p / "factory"
            fac.mkdir()
            st = os.stat(base_img)
            (fac / ".base").write_text(f"{base_img} {st.st_size} {st.st_mtime_ns}", encoding="utf-8")
            P = clarion_profile.load(str(prof_p))
            plan = dict(build.area_steps(P, str(prof_p), str(base_img), str(td_p / "o.img"), str(td_p), "fi", str(pbf)))
            calls = []
            with mock.patch.object(qy8_extras_bridge, "find_binary", return_value="/bin/qy8-extras"), \
                    mock.patch.object(qy8_extras_bridge, "country_ordinal", return_value=7), \
                    mock.patch.object(qy8_extras_bridge, "run_step", side_effect=lambda step, **kw: calls.append((step, kw)) or {"files": {}, "index": {}}):
                plan["zcode"]()
                plan["house"]()
            self.assertEqual([c[0] for c in calls], ["zcode", "house"])
            self.assertEqual(calls[0][1]["fmt"], "x08-02")
            self.assertEqual(calls[1][1]["fmt"], "x08-02")

    def test_qy7_zcode_and_house_skip_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            prof_p = td_p / "fi.toml"
            prof_p.write_text(
                'name = "fi"\n'
                'country = 246\n'
                'format = "x08-02"\n'
                '[build]\n'
                'mode = "area"\n'
                'zcode = true\n'
                'house = "cities"\n'
                '[areas.fi]\n'
                'relations = [54224]\n'
                'cells = ["B58R050R"]\n'
                'bbox = [19.0, 59.7, 31.6, 70.1]\n',
                encoding="utf-8",
            )
            P = clarion_profile.load(str(prof_p))
            plan = dict(build.area_steps(P, str(prof_p), "/b.img", str(td_p / "o.img"), str(td_p), "fi", None))
            with mock.patch.object(qy8_extras_bridge, "run_step") as m_run:
                plan["zcode"]()
                plan["house"]()
                m_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
