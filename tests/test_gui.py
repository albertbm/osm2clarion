# SPDX-License-Identifier: GPL-3.0-or-later
"""Stdlib-only unit tests for the osm2clarion desktop GUI and Windows installer."""

from __future__ import annotations

import os
from pathlib import Path
import struct
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "gui", ROOT / "installer", ROOT / "tools"):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)

import cardinfo  # noqa: E402
import make_assets  # noqa: E402
import osm2clarion_gui as gui  # noqa: E402
import stage_windows_installer as stage  # noqa: E402
import wizard  # noqa: E402


class TestCatalogAndSelection(unittest.TestCase):
    def test_parse_filters_subregions_and_unsupported(self):
        idx = {
            "features": [
                {
                    "properties": {
                        "id": "europe/finland",
                        "name": "Finland",
                        "iso3166-1:alpha2": ["FI"],
                        "urls": {"pbf": "https://download.geofabrik.de/europe/finland-latest.osm.pbf"},
                    }
                },
                {
                    "properties": {
                        "id": "europe/portugal",
                        "name": "Portugal",
                        "iso3166-1:alpha2": ["PT"],
                        "urls": {"pbf": "https://download.geofabrik.de/europe/portugal-latest.osm.pbf"},
                    }
                },
                {
                    "properties": {
                        "id": "europe/portugal/norte",
                        "name": "Norte",
                        "parent": "europe/portugal",
                        "urls": {"pbf": "https://download.geofabrik.de/europe/portugal-latest.osm.pbf"},
                    }
                },
                {
                    "properties": {
                        "id": "europe/france/ile-de-france",
                        "name": "Ile-de-France",
                        "iso3166-2": ["FR-IDF"],
                        "urls": {"pbf": "https://download.geofabrik.de/europe/france/ile-de-france-latest.osm.pbf"},
                    }
                },
                {
                    "properties": {
                        "id": "south-america/brazil",
                        "name": "Brazil",
                        "iso3166-1:alpha2": ["BR"],
                        "urls": {"pbf": "https://download.geofabrik.de/south-america/brazil-latest.osm.pbf"},
                    }
                },
                {
                    "properties": {
                        "id": "europe/no-url",
                        "name": "No URL",
                        "iso3166-1:alpha2": ["ES"],
                        "urls": {},
                    }
                },
            ]
        }
        cat = gui.parse_geofabrik_index(idx, supported_only=True)
        self.assertEqual(cat.roots, ["europe/finland", "europe/portugal"])

    def test_fallback_catalog_uses_wizard_iso_numeric(self):
        cat = gui.build_fallback_catalog()
        self.assertGreaterEqual(len(cat.roots), 35)
        for node in cat.all_nodes():
            self.assertIn(node.iso2, wizard.ISO_NUMERIC)
            self.assertTrue(node.pbf_url.startswith("https://download.geofabrik.de/"))

    def test_selection_state(self):
        cat = gui.build_fallback_catalog()
        sel = gui.SelectionState(cat)
        self.assertEqual(sel.selected_nodes(), [])
        sel.toggle("europe/portugal")
        sel.set_checked("europe/finland", True)
        self.assertEqual([n.iso2 for n in sel.selected_nodes()], ["FI", "PT"])
        self.assertEqual(sel.filter_visible("port"), ["europe/portugal"])
        self.assertEqual(sel.filter_visible("FI"), ["europe/finland"])
        sel.toggle("europe/portugal")
        self.assertEqual([n.iso2 for n in sel.selected_nodes()], ["FI"])
        sel.clear()
        self.assertEqual(sel.selected_nodes(), [])


class TestInspectReferenceImage(unittest.TestCase):
    def _touch(self, td: str) -> Path:
        p = Path(td) / "card.img"
        p.write_bytes(b"")
        return p

    def test_qy8_and_qy7_info(self):
        with tempfile.TemporaryDirectory() as td:
            img = self._touch(td)
            ci_qy8 = cardinfo.CardInfo(
                path=str(img),
                size=15_000_000_000,
                series="QY8",
                generation=218,
                app_code="ELNI",
                app_version="062",
                market="Europe",
                db_code="GEURX-30-105-100",
                db_year=2018,
                db_release=1,
                data_version="17/09/01/01",
                tiles=52,
                free_bytes=123456,
            )
            with mock.patch.object(cardinfo, "read", return_value=ci_qy8):
                info = gui.inspect_reference_image(img)
            self.assertEqual(info["series"], "QY8")
            self.assertEqual(info["generation"], 218)
            self.assertEqual(info["app"], "G218ELNI.062")
            self.assertEqual(info["tile_count"], 52)
            self.assertEqual(info["db_code"], "GEURX-30-105-100")

            ci_qy7 = cardinfo.CardInfo(
                path=str(img),
                size=7_500_000_000,
                series="QY7",
                market="Europe",
                db_code="QSD-302-100",
                tiles=40,
            )
            with mock.patch.object(cardinfo, "read", return_value=ci_qy7):
                info7 = gui.inspect_reference_image(img)
            self.assertEqual(info7["series"], "QY7")
            self.assertEqual(info7["app"], "")
            self.assertEqual(info7["tile_count"], 40)

    def test_rejects_japanese_and_card_error(self):
        with tempfile.TemporaryDirectory() as td:
            img = self._touch(td)
            ci_jp = cardinfo.CardInfo(path=str(img), size=100, series="QY8", japanese=True, db_code="GJPNX-1")
            with mock.patch.object(cardinfo, "read", return_value=ci_jp):
                with self.assertRaisesRegex(ValueError, "Japanese"):
                    gui.inspect_reference_image(img)

            with mock.patch.object(cardinfo, "read", side_effect=cardinfo.CardError("bad image")):
                with self.assertRaisesRegex(ValueError, "bad image"):
                    gui.inspect_reference_image(img)

            ci_unk = cardinfo.CardInfo(path=str(img), size=100, series="QY9")
            with mock.patch.object(cardinfo, "read", return_value=ci_unk):
                with self.assertRaisesRegex(ValueError, "unsupported card series"):
                    gui.inspect_reference_image(img)


class TestOptionsTomlAndHelpers(unittest.TestCase):
    def test_build_options_and_local_override_toml(self):
        bad = gui.BuildOptions(cws_url="https://bad url")
        with self.assertRaises(ValueError):
            bad.validate()

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            opts = gui.BuildOptions(cameras=True, map_icons=False, point=True, ev=True, frway=False, cws_url="")
            p8 = gui.write_local_override_toml(tdp / "qy8.toml", "QY8", opts)
            d8 = tomllib.loads(p8.read_text(encoding="utf-8"))
            self.assertNotIn("cws_url", d8)
            self.assertEqual(d8["build"], {"cameras": True, "map_icons": False})

            opts_cws = gui.BuildOptions(
                cameras=False,
                map_icons=True,
                point=True,
                ev=False,
                frway=True,
                cws_url="https://cws.example.invalid",
            )
            p7 = gui.write_local_override_toml(tdp / "qy7.toml", "QY7", opts_cws)
            d7 = tomllib.loads(p7.read_text(encoding="utf-8"))
            self.assertEqual(d7["cws_url"], "https://cws.example.invalid")
            self.assertEqual(
                d7["build"],
                {"cameras": False, "map_icons": True, "point": True, "ev": False, "frway": True},
            )

    def test_generate_recipe_toml(self):
        text = gui.generate_recipe_toml(
            "/cards/base.img",
            "/cache/store",
            [
                {"profile": "/tmp/a.toml", "osm": "/pbf/a.osm.pbf", "local": "/tmp/override.toml"},
                {"profile": "/tmp/b.toml", "osm": "/pbf/b.osm.pbf", "area": "north"},
            ],
        )
        data = tomllib.loads(text)
        self.assertEqual(data["base"], "/cards/base.img")
        self.assertEqual(data["store"], "/cache/store")
        self.assertEqual(len(data["country"]), 2)
        self.assertEqual(data["country"][1]["area"], "north")

    def test_helpers(self):
        self.assertEqual(
            gui.extract_allow_neighbour_arg(["noise", "run again with --allow-neighbour ES,FR"]),
            "ES,FR",
        )
        self.assertIsNone(gui.extract_allow_neighbour_arg(["plain error"]))
        self.assertEqual(gui.win_to_wsl_path(Path(r"C:\data\my.img")), "/mnt/c/data/my.img")
        self.assertEqual(gui.win_to_wsl_path(Path("/home/user/my.img")), "/home/user/my.img")

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "base.img"
            with self.assertRaises(ValueError):
                gui.validate_output_path(f, f)
            gui.validate_output_path(f, Path(td) / "out.img")

        pt = gui.RegionNode(id="europe/portugal", name="Portugal", pbf_url="u", iso2="PT")
        fi = gui.RegionNode(id="europe/finland", name="Finland", pbf_url="u", iso2="FI")
        self.assertEqual(gui.suggest_output_filename([pt], "QY8"), "qy8_portugal.img")
        self.assertEqual(gui.suggest_output_filename([pt, fi], "QY7"), "qy7_portugal_finland.img")
        self.assertEqual(gui.estimate_pipeline_progress("===== strip", 1, 1), 22.0)
        self.assertEqual(gui.estimate_pipeline_progress("===== country.portugal", 1, 1), 5.0)
        self.assertIsNone(gui.estimate_pipeline_progress("random log line", 1, 1))

    def test_settings_and_store_cache(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            defaults = gui.load_settings(tdp)
            self.assertFalse(defaults["opt_cameras"])
            defaults["opt_cameras"] = True
            defaults["cws_url"] = "https://cws.example.invalid"
            gui.save_settings(tdp, defaults)
            loaded = gui.load_settings(tdp)
            self.assertTrue(loaded["opt_cameras"])
            self.assertEqual(loaded["cws_url"], "https://cws.example.invalid")

            (tdp / "store" / "countries" / "246").mkdir(parents=True)
            (tdp / "store" / "cells" / "B38R001R").mkdir(parents=True)
            (tdp / "store" / "cells" / "B38R001R" / "tile.bin").write_bytes(b"a" * 250)
            self.assertEqual(gui.store_cache_stats(tdp), (1, 1, 250))
            freed = gui.clear_store_cache(tdp)
            self.assertEqual(freed, 250)
            self.assertEqual(gui.store_cache_stats(tdp), (0, 0, 0))

    def test_backend_candidate_ordering(self):
        app = Path("/opt/osm2clarion")
        extra = [Path("/custom/o2c")]
        frozen_cands = gui._candidate_native_backends(app, extra_dirs=extra, is_frozen=True)
        self.assertEqual([d for d, _ in frozen_cands], [Path("/custom/o2c"), app / "osm2clarion", app])
        for _d, pys in frozen_cands:
            self.assertNotIn(Path(sys.executable), pys)

        checkout_cands = gui._candidate_native_backends(app, is_frozen=False)
        self.assertEqual([d for d, _ in checkout_cands], [app])
        self.assertIn(Path(sys.executable), checkout_cands[0][1])

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "build.py").write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("OSM2CLARION_DIR", None)
                with mock.patch.object(gui, "_probe_python_deps", return_value=True):
                    found = gui.detect_osm2clarion_backend(app_dir=repo, is_frozen=False)
            self.assertEqual(found["mode"], "native")
            self.assertEqual(found["dir"], str(repo))


class TestInstallerAndAssets(unittest.TestCase):
    def test_stage_helpers(self):
        self.assertEqual(stage.validate_version("v0.2.0-beta.1"), "0.2.0-beta.1")
        with self.assertRaises(ValueError):
            stage.validate_version("bad version!")

        deps = stage.read_pinned_deps(ROOT)
        names = {d.split("==", 1)[0] for d in deps}
        self.assertTrue({"osmium", "shapely", "numpy"}.issubset(names))

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pth = tdp / "python312._pth"
            pth.write_text("python312.zip\n.\n#import site\n", encoding="utf-8")
            stage.configure_embed_pth(pth)
            txt = pth.read_text(encoding="utf-8")
            self.assertIn(r"Lib\site-packages", txt)
            self.assertIn(r"..\osm2clarion", txt)
            self.assertIn(r"..\osm2clarion\tools", txt)
            self.assertIn("\nimport site\n", txt)

            sc = stage.write_hide_console_sitecustomize(tdp / "sp")
            sc_src = sc.read_text(encoding="utf-8")
            compile(sc_src, str(sc), "exec")
            self.assertIn("OSM2CLARION_HIDE_CONSOLE", sc_src)

            src = tdp / "src"
            dst = tdp / "dst"
            (src / "tools").mkdir(parents=True)
            (src / "tests").mkdir()
            (src / "build.py").write_text("# b\n", encoding="utf-8")
            (src / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            (src / "tools" / "a.py").write_text("# a\n", encoding="utf-8")
            copied = stage.copy_osm2clarion_tree(src, dst)
            self.assertIn("pyproject.toml", copied)
            self.assertTrue((dst / "pyproject.toml").is_file())
            self.assertFalse((dst / "tests").exists())

    def test_make_assets_roundtrip_and_files(self):
        pixels = bytes([20, 90, 150, 255] * 16)
        png = make_assets.encode_png_rgba(4, 4, pixels)
        self.assertEqual(make_assets.decode_png_rgba(png), (4, 4, pixels))

        ico_path = ROOT / "assets" / "osm2clarion.ico"
        png_path = ROOT / "assets" / "osm2clarion.png"
        lg_path = ROOT / "installer" / "wizard_large.bmp"
        sm_path = ROOT / "installer" / "wizard_small.bmp"
        for p in (ico_path, png_path, lg_path, sm_path):
            self.assertTrue(p.is_file(), str(p))

        ico_b = ico_path.read_bytes()
        self.assertEqual(struct.unpack_from("<HHH", ico_b, 0), (0, 1, len(make_assets.ICO_SIZES)))
        png_b = png_path.read_bytes()
        self.assertEqual(struct.unpack(">II", png_b[16:24]), (128, 128))
        lg_b = lg_path.read_bytes()
        self.assertEqual(struct.unpack_from("<iiHH", lg_b, 18), (164, 314, 1, 24))
        sm_b = sm_path.read_bytes()
        self.assertEqual(struct.unpack_from("<iiHH", sm_b, 18), (55, 55, 1, 24))


if __name__ == "__main__":
    unittest.main()
