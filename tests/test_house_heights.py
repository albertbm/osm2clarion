#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-building OSM heights in house_encode/extract_landuse and area-mode HOUSE001 wiring."""
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import build
import clarion_format
import clarion_profile
import extract_landuse
import fakecard
import house_badge
import house_encode
import make_mmain


def _square_geojson(lon, lat, size=0.0005):
    return {
        'type': 'Polygon',
        'coordinates': [[
            [lon, lat],
            [lon + size, lat],
            [lon + size, lat + size],
            [lon, lat + size],
            [lon, lat],
        ]],
    }


def _decode_layer6_buildings(raw):
    """Return list of (nsub, floors_list) for every parcel carrying layer 6."""
    _doff, rows = house_badge.read_rows(raw)
    out = []
    for _s, cols in sorted(rows.items()):
        for k, plain in sorted(cols.items()):
            if k % 2 != 0:
                continue
            w7 = struct.unpack_from('>H', plain, 14)[0]
            if w7 == 0xffff or w7 * 8 + 48 > len(plain):
                continue
            _w, layers = house_badge.layers_of(plain)
            if 6 not in layers:
                continue
            g = layers[6]
            nsub, hw = struct.unpack_from('>HH', g, 0)
            cnt = struct.unpack_from('>H', g, 4)[0] & 0xfff
            p = hw * 2
            floors = []
            for _ in range(cnt):
                npts, cls, fl = struct.unpack_from('>HHH', g, p)
                assert cls == 0x4064, hex(cls)
                floors.append(fl)
                p += 14 + 2 * (npts - 1)
            out.append((nsub, floors))
    return out


class TestParseBuildingFloors(unittest.TestCase):
    def test_levels_and_priority(self):
        self.assertEqual(house_encode.parse_building_floors({'building:levels': '4'}), 4)
        self.assertEqual(house_encode.parse_building_floors({'levels': '3,5'}), 4)
        self.assertEqual(house_encode.parse_building_floors({'building:levels': '7', 'height': '6 m'}), 7)

    def test_height_units(self):
        self.assertEqual(house_encode.parse_building_floors({'height': '12'}), 4)
        self.assertEqual(house_encode.parse_building_floors({'height': '15 m'}), 5)
        self.assertEqual(house_encode.parse_building_floors({'height': '30 ft'}), 3)
        self.assertEqual(house_encode.parse_building_floors({'height': "20'"}), 2)
        self.assertEqual(house_encode.parse_building_floors({'height': '900 cm'}), 3)
        self.assertEqual(house_encode.parse_building_floors({'height': '0.5 m'}), 1)

    def test_clamp_and_invalid(self):
        self.assertEqual(house_encode.parse_building_floors({'building:levels': '120'}), house_encode.MAX_BUILDING_FLOORS)
        self.assertEqual(house_encode.parse_building_floors({'height': '500 m'}), house_encode.MAX_BUILDING_FLOORS)
        self.assertIsNone(house_encode.parse_building_floors({}))
        self.assertIsNone(house_encode.parse_building_floors({'building:levels': '0'}))
        self.assertIsNone(house_encode.parse_building_floors({'building:levels': '-2'}))
        self.assertIsNone(house_encode.parse_building_floors({'height': 'abc'}))
        self.assertIsNone(house_encode.parse_building_floors({'height': 'NaN'}))


class TestExtractLanduseProps(unittest.TestCase):
    def test_keeps_only_height_and_level_tags(self):
        tags = {
            'building': 'yes',
            'building:levels': '5',
            'levels': '5',
            'height': '15.2 m',
            'name': 'Torre',
            'amenity': 'office',
        }
        self.assertEqual(
            extract_landuse.building_props(tags),
            {'building:levels': '5', 'levels': '5', 'height': '15.2 m'},
        )
        self.assertEqual(extract_landuse.building_props({'building': 'yes', 'height': ''}), {})


class TestLoadAndEncodeMultiFloor(unittest.TestCase):
    def test_load_with_floors_groups_and_fallback(self):
        fc = {
            'type': 'FeatureCollection',
            'features': [
                {'type': 'Feature', 'properties': {'kind': 'building', 'building:levels': '4'},
                 'geometry': _square_geojson(-9.14, 38.72)},
                {'type': 'Feature', 'properties': {'kind': 'building', 'height': '9 m'},
                 'geometry': _square_geojson(-9.138, 38.72)},
                {'type': 'Feature', 'properties': {'kind': 'building', 'floors': 10},
                 'geometry': _square_geojson(-9.136, 38.72)},
                {'type': 'Feature', 'properties': {'kind': 'building'},
                 'geometry': _square_geojson(-9.134, 38.72)},
                {'type': 'Feature', 'properties': {'kind': 'park'},
                 'geometry': _square_geojson(-9.132, 38.72)},
            ],
        }
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'lu.json')
            with open(p, 'w') as f:
                json.dump(fc, f)
            by, by_floors = house_encode.load_with_floors(p, default_floors=2)
        self.assertEqual(len(by['building']), 4)
        self.assertEqual(len(by['park']), 1)
        self.assertEqual({k: len(v) for k, v in by_floors.items()}, {2: 1, 3: 1, 4: 1, 10: 1})

    def test_multi_floor_encodes_single_subgroup_and_dense_and_no_empty(self):
        # Put 3 separated buildings of distinct heights inside the same parcel of Lisbon cell
        lon, lat = -9.140, 38.720
        fc = {
            'type': 'FeatureCollection',
            'features': [
                {'type': 'Feature', 'properties': {'kind': 'building', 'building:levels': '2'},
                 'geometry': _square_geojson(lon + 0.0005, lat + 0.0005, 0.0004)},
                {'type': 'Feature', 'properties': {'kind': 'building', 'height': '15 m'},
                 'geometry': _square_geojson(lon + 0.0015, lat + 0.0005, 0.0004)},
                {'type': 'Feature', 'properties': {'kind': 'building', 'building:levels': '9'},
                 'geometry': _square_geojson(lon + 0.0025, lat + 0.0005, 0.0004)},
            ],
        }
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, 'lu.json')
            out_normal = os.path.join(d, 'out_normal')
            out_dense = os.path.join(d, 'out_dense')
            with open(src, 'w') as f:
                json.dump(fc, f)
            # Bbox spanning two cells, one empty; --no-empty must emit only the populated cell
            bbox = '-9.20,38.70,-9.05,38.74'
            # Without --heights, building:levels/height tags are ignored (uniform --floors)
            out_uniform = os.path.join(d, 'out_uniform')
            house_encode.main([src, out_uniform, '--kinds', 'building', '--bbox', bbox, '--no-empty', '--jobs', '1'])
            ufiles = sorted(n for n in os.listdir(out_uniform) if n.endswith('.DAT'))
            self.assertEqual(len(ufiles), 1)
            udecoded = _decode_layer6_buildings(Path(out_uniform, ufiles[0]).read_bytes())
            self.assertTrue(udecoded)
            self.assertEqual(sorted(fl for _nsub, fls in udecoded for fl in fls), [1, 1, 1])

            house_encode.main([src, out_normal, '--kinds', 'building', '--bbox', bbox, '--no-empty', '--heights', '--jobs', '1'])
            files = sorted(n for n in os.listdir(out_normal) if n.endswith('.DAT'))
            self.assertEqual(len(files), 1)
            decoded = _decode_layer6_buildings(Path(out_normal, files[0]).read_bytes())
            self.assertTrue(decoded)
            self.assertTrue(all(nsub == 1 for nsub, _ in decoded))
            all_floors = sorted(fl for _nsub, fls in decoded for fl in fls)
            self.assertEqual(all_floors, [2, 5, 9])

            # Force dense fallback (--dense 1): per-building floor counts must still survive
            house_encode.main([src, out_dense, '--kinds', 'building', '--bbox', bbox, '--no-empty', '--heights',
                               '--dense', '1', '--jobs', '1'])
            dfiles = sorted(n for n in os.listdir(out_dense) if n.endswith('.DAT'))
            self.assertEqual(dfiles, files)
            ddecoded = _decode_layer6_buildings(Path(out_dense, dfiles[0]).read_bytes())
            self.assertTrue(all(nsub == 1 for nsub, _ in ddecoded))
            self.assertEqual(sorted(fl for _nsub, fls in ddecoded for fl in fls), [2, 5, 9])


class TestMakeMmainHouseCount(unittest.TestCase):
    def test_house_count_updates_only_section_5_level_0(self):
        with tempfile.TemporaryDirectory() as d:
            card_path = os.path.join(d, 'card.DAT')
            out_path = os.path.join(d, 'MMAIN001.DAT')
            raw = bytearray(0x600)
            # section 1 level 1 type 0x92 count 10, section 5 level 0 type 0x91 count 3
            raw[0x1ac:0x1ac + 14] = struct.pack('>HBBHBBH', 2, 1, 1, 0x0192, 0x000a, 0, 0)[:14]
            struct.pack_into('>HBB BBH BB BBH', raw, 0x1ac,
                             2,
                             1, 1, 1, 0x92, 10,
                             5, 1, 0, 0x91, 3)
            struct.pack_into('>HBB', raw, 0x1ac + 10, 0x01, 0x92, 0)
            # Write clean table: 2 sections
            raw[0x1ac:0x1c0] = b'\0' * (0x1c0 - 0x1ac)
            struct.pack_into('>H', raw, 0x1ac, 2)
            struct.pack_into('>BBBBH', raw, 0x1ae, 1, 1, 1, 0x92, 10)
            struct.pack_into('>BBBBH', raw, 0x1b4, 5, 1, 0, 0x91, 3)
            Path(card_path).write_bytes(raw)
            with mock.patch.object(sys, 'argv', ['make_mmain.py', '--profile', 'finland', '--house-count', '42',
                                                 card_path, out_path]):
                make_mmain.main()
            out = Path(out_path).read_bytes()
            self.assertEqual(struct.unpack_from('>H', out, 0x1b2)[0], 10)
            self.assertEqual(struct.unpack_from('>H', out, 0x1b8)[0], 42)


class TestAreaHouseWiring(unittest.TestCase):
    def test_area_steps_and_kind_keys(self):
        self.assertIn('house', build.AREA_STEPS)
        self.assertLess(build.AREA_STEPS.index('frway'), build.AREA_STEPS.index('house'))
        self.assertLess(build.AREA_STEPS.index('house'), build.AREA_STEPS.index('master'))
        self.assertEqual(build.AREA_STEPS[-5:], ['card', 'neighbours', 'font', 'cws', 'check'])
        self.assertNotIn('house', build.KIND_KEYS['generate'])

    def test_setting_notes_accepts_house_in_area_mode(self):
        P = clarion_profile.load('finland')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            build.setting_notes('area', P, {'build': {'house': True}}, True, [])
        self.assertNotIn('house', buf.getvalue())

    def _make_area_profile(self, d, fmt='x08-03', house=True, house_heights=False):
        bconf = {'mode': 'area', 'house': house}
        if house_heights:
            bconf['house_heights'] = True
        P = clarion_profile.Profile({
            'name': 'demo',
            'country': 620,
            'format': fmt,
            'build': bconf,
            'areas': {'demo': {'relations': [1], 'cells': ['B58R050R'], 'bbox': [-9.2, 38.7, -9.05, 38.75]}},
            'grid': {'cells': ['B58R050R']},
        })
        P.fmt = clarion_format.get(fmt)
        P.path = os.path.join(d, 'demo.toml')
        return P

    def test_house_skips_when_off_or_x0802(self):
        with tempfile.TemporaryDirectory() as d:
            for fmt, flag in (('x08-03', False), ('x08-02', True)):
                P = self._make_area_profile(d, fmt=fmt, house=flag)
                plan = dict(build.area_steps(P, P.path, '/b.img', os.path.join(d, 'o.img'), d, 'demo', None))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    plan['house']()
                self.assertFalse(os.path.exists(os.path.join(d, 'house', 'card.json')))

    def test_house_runs_writes_card_json_and_passes_house_count(self):
        with tempfile.TemporaryDirectory() as d:
            base = os.path.join(d, 'base.img')
            tree = fakecard.qy8()
            tree['HOUSE001'] = {'B2940743.DAT': b'\0' * 16}
            fakecard.make(base, tree)
            osm = os.path.join(d, 'pt.osm.pbf')
            Path(osm).write_bytes(b'')
            work = os.path.join(d, 'w')
            fac = os.path.join(work, 'factory')
            os.makedirs(fac)
            os.makedirs(os.path.join(work, 'MAPAL001'))
            st = os.stat(base)
            Path(fac, '.base').write_text('%s %d %d' % (base, st.st_size, st.st_mtime_ns))
            P = self._make_area_profile(d, fmt='x08-03', house=True)
            plan = dict(build.area_steps(P, P.path, base, os.path.join(d, 'o.img'), work, 'demo', osm))
            calls = []

            def fake_run(*cmd):
                calls.append(cmd)
                if os.path.basename(str(cmd[0])) == 'house_encode.py':
                    outdir = cmd[2]
                    Path(outdir, 'B3A006E6.DAT').write_bytes(b'x' * 128)

            with mock.patch.object(build, 'run', side_effect=fake_run), \
                 mock.patch.object(house_encode, 'populated_cells', return_value={(58, 0, 914, 6)}):
                plan['house']()
            card_meta = json.loads(Path(work, 'house', 'card.json').read_text())
            self.assertEqual(card_meta['files'], {'HOUSE001/B3A006E6.DAT': 'B3A006E6.DAT'})
            self.assertEqual(card_meta['index'], {'HOUSE001:B3A006E6.DAT': 128})
            self.assertEqual(calls[0][1:], (osm, os.path.join(work, 'house', 'populated.json'),
                                            '--bbox', '-9.2,38.7,-9.05,38.75', '--populated',
                                            '--kinds', 'populated_landuse,place'))
            x0, y0, w0, h0 = house_encode.cell_geo(58, 0, 914, 6)
            want_cell_bbox = ','.join(map(str, (x0, y0, x0 + w0, y0 + h0)))
            self.assertEqual(calls[1][calls[1].index('--bbox') + 1], want_cell_bbox)
            self.assertEqual(calls[2][calls[2].index('--bbox') + 1], want_cell_bbox)
            self.assertNotIn('--heights', calls[2])
            self.assertIn('--no-empty', calls[2])
            self.assertNotIn('--coast', calls[2])

            # With house_heights = true, --heights is passed to house_encode.py
            P_h = self._make_area_profile(d, fmt='x08-03', house=True, house_heights=True)
            plan_h = dict(build.area_steps(P_h, P_h.path, base, os.path.join(d, 'o.img'), work, 'demo', osm))
            calls.clear()
            with mock.patch.object(build, 'run', side_effect=fake_run), \
                 mock.patch.object(house_encode, 'populated_cells', return_value={(58, 0, 914, 6)}):
                plan_h['house']()
            self.assertIn('--heights', calls[2])

            calls.clear()
            with mock.patch.object(build, 'run', side_effect=fake_run):
                plan['master']()
            self.assertEqual(len(calls), 1)
            self.assertIn('--house-count', calls[0])
            idx = calls[0].index('--house-count')
            self.assertEqual(calls[0][idx + 1], '2')

    def test_build_gen_lev_house_step_gates_heights(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            P = clarion_profile.load('iceland')
            cfg_path = os.path.join(d, 'config', 'iceland.json')
            os.makedirs(os.path.dirname(cfg_path))
            Path(cfg_path).write_text(json.dumps(build.make_config(P, {}, P.cells, '/b.img', None, d)))
            os.makedirs(os.path.join(d, 'osm'))
            Path(d, 'osm', 'house_cells.json').write_text('[[58, 0, 914, 6]]')
            code = (
                "import json, sys; sys.path.insert(0, %r); import build_gen_lev as g; "
                "off = g.house_step(%r, '-9.2,38.7,-9.05,38.75', 'coast.json')[0]['cmds'][-1]; "
                "on = g.house_step(%r, '-9.2,38.7,-9.05,38.75', 'coast.json', heights=True)[0]['cmds'][-1]; "
                "print(json.dumps([('--heights' in off), ('--heights' in on)]))"
                % (str(ROOT / 'tools'), d, d)
            )
            env = dict(os.environ, O2C_CONFIG=cfg_path)
            out = subprocess.check_output([sys.executable, '-c', code], env=env, text=True).strip()
            self.assertEqual(json.loads(out), [False, True])


if __name__ == '__main__':
    unittest.main()
