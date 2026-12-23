#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""build.py turns a profile and a local file into the JSON config the generator tools read,
with no personal path in the profile."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import build
import clarion_profile


LOCAL = {'poicap': {'addr_only_default': 'LAUGAVEGUR'}, 'addr': {'poc_streets': {'Laugavegur': 101},
                                                                  'poc_anchor': {'Laugavegur': 1}}}


def config(local=None):
    P = clarion_profile.load('iceland')
    return build.make_config(P, build.merge(LOCAL, local or {}), P.cells, '/cards/bases/base.img', None, '/work')


class TestBuildMode(unittest.TestCase):
    @staticmethod
    def profile(fmt, mode):
        return clarion_profile.Profile(dict(name='x', format=fmt, build=dict(mode=mode)))

    def test_each_format_has_its_mode(self):
        self.assertEqual(build.build_mode(self.profile('x08-03', 'generate')), 'generate')
        self.assertEqual(build.build_mode(self.profile('x08-02', 'area')), 'area')
        self.assertEqual(build.build_mode(self.profile('x08-03', 'area')), 'area')

    def test_generate_mode_refuses_a_qy7_profile(self):
        with self.assertRaises(SystemExit):
            build.build_mode(self.profile('x08-02', 'generate'))

    def test_no_mode_is_refused(self):
        with self.assertRaises(SystemExit):
            build.build_mode(self.profile('x08-03', None))


class TestInterpreters(unittest.TestCase):
    def test_plain_steps_use_this_interpreter(self):
        text = (ROOT / 'tools' / 'build_gen_lev.py').read_text(encoding='utf-8')
        self.assertNotIn("['python3'", text)

    def test_poi_python_is_refused(self):
        with self.assertRaises(SystemExit):
            config({'build': {'poi_python': '/x/python3'}})

    def test_a_library_off_its_pin_is_refused(self):
        from unittest import mock
        with mock.patch.object(build, 'pins', return_value={'shapely': '0.0.1'}):
            with self.assertRaises(SystemExit) as e:
                build.need_deps()
        self.assertIn('shapely', str(e.exception))

    def test_this_environment_has_the_pins(self):
        build.need_deps()


class TestLevel2Graph(unittest.TestCase):
    def test_the_profile_decides(self):
        """The road step passes no --l2-graph, so [roads] l2_graph is what rd_build goes by."""
        for name in ('iceland', 'finland'):
            self.assertTrue(clarion_profile.load(str(ROOT / 'profiles' / (name + '.toml'))).l2_graph, name)
        self.assertNotIn("'--l2-graph'", (ROOT / 'tools' / 'build_gen_lev.py').read_text())

    def test_off_when_the_profile_says_so(self):
        raw = (ROOT / 'profiles' / 'iceland.toml').read_text()
        with tempfile.TemporaryDirectory() as d:
            for text, want in ((raw.replace('l2_graph = true', 'l2_graph = false'), False),
                               ('\n'.join(l for l in raw.splitlines() if not l.startswith('l2_graph')), True)):
                Path(d, 'p.toml').write_text(text)
                self.assertIs(clarion_profile.load(str(Path(d, 'p.toml'))).l2_graph, want)


class TestAddrScriptPaths(unittest.TestCase):
    def test_tools_are_found_without_the_variable(self):
        """With OSM2CLARION unset the two scripts fall back to this checkout's tools/."""
        env = {k: v for k, v in os.environ.items() if k not in ('OSM2CLARION', 'O2C_CONFIG')}
        for name in ('build_icode_clean', 'build_addr_area0'):
            code = "import sys; sys.path.insert(0, %r); sys.argv = ['x']; import %s" % (str(ROOT / 'tools' / 'addr'), name)
            with tempfile.TemporaryDirectory() as d:
                r = subprocess.run([sys.executable, '-c', code], cwd=d, env=env, capture_output=True, text=True)
            self.assertNotRegex(r.stderr, r"No module named '(icode_io|addre_io|frames|point_io|refer_header|addr_csv)'", name)


class TestConfig(unittest.TestCase):
    def test_profile_has_no_machine_paths(self):
        for name in ('iceland', 'finland'):
            text = (ROOT / 'profiles' / (name + '.toml')).read_text(encoding='utf-8')
            for bad in ('/Users', '/Volumes', 'albert'):
                self.assertNotIn(bad, text)

    def test_config_is_json_with_the_tools_keys(self):
        cfg = json.loads(json.dumps(config()))
        for key in ('units', 'cells', 'sec4_cells', 'areas', 'road_tiles', 'data', 'card_naming',
                    'cards_log', 'poicap', 'roads_poc', 'addr'):
            self.assertIn(key, cfg)
        self.assertEqual(cfg['cells'], ['B58R078R', 'B58R080R', 'B60R078R', 'B60R080R'])

    def test_the_profile_alone_is_enough(self):
        P = clarion_profile.load('iceland')
        cfg = build.make_config(P, {}, P.cells, '/b.img', None, '/work')
        self.assertNotIn('poc_streets', cfg['addr'])

    def test_a_missing_table_is_named(self):
        P = clarion_profile.load('iceland')
        P.raw = {k: v for k, v in P.raw.items() if k != 'poicap'}
        with self.assertRaises(SystemExit) as e:
            build.make_config(P, {}, P.cells, '/b.img', None, '/work')
        self.assertIn('[poicap]', str(e.exception))

    def test_the_dealer_is_optional(self):
        self.assertIsNone(config()['dealer'])

    def test_icode_defaults_to_the_base_card_and_local_wins(self):
        self.assertEqual(config()['units']['ZE1']['icode'], '/cards/bases/base.img')
        local = {'units': {'ZE1': {'icode': '/x/service.img'}}}
        self.assertEqual(config(local)['units']['ZE1']['icode'], '/x/service.img')

    def test_relative_data_paths_start_at_the_repository_root(self):
        self.assertEqual(config()['data']['pbf'], str(ROOT / 'build' / 'iceland-latest.osm.pbf'))
        local = {'data': {'pbf': '/data/is.pbf'}}
        self.assertEqual(config(local)['data']['pbf'], '/data/is.pbf')

    def test_area_bbox_is_a_list_the_tools_unpack(self):
        for a in config()['areas'].values():
            self.assertEqual(len(a['bbox']), 4)

    def test_build_gen_lev_loads_the_written_config(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config' / 'iceland.json'
            path.parent.mkdir()
            path.write_text(json.dumps(config()), encoding='utf-8')
            out = subprocess.run([sys.executable, str(ROOT / 'tools' / 'build_gen_lev.py'),
                                  '--config', str(path), '--help'], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('--config', out.stdout)

    def test_card_naming_pattern_round_trips(self):
        naming = config()['card_naming']
        name = naming['build_pattern'].format(prefix=naming['prefix'], number=1, unit='ZE1', slug='test')
        self.assertEqual(name, 'IS-001-ZE1-test.img')


class TestCells(unittest.TestCase):
    def test_finland_cells_come_from_the_boxes_and_the_card(self):
        P = clarion_profile.load('finland')
        self.assertEqual(P.cells, [])
        tiles = ['B%02XR%03XR' % (b, r) for b in range(0x28, 0x70, 8) for r in range(0x38, 0x78, 8)]
        want = ['B58R048R', 'B58R050R', 'B58R058R', 'B60R048R', 'B60R050R', 'B68R048R', 'B68R050R']
        self.assertEqual(clarion_profile.cells_for(P.boxes, tiles), want)

    def test_only_cells_the_card_ships_are_used(self):
        P = clarion_profile.load('finland')
        self.assertEqual(clarion_profile.cells_for(P.boxes, ['B58R050R', 'B10R010R']), ['B58R050R'])

    def test_cell_box(self):
        self.assertEqual(clarion_profile.cell_box('B58R050R'), (20, 88 * 2 / 3, 28, 88 * 2 / 3 + 16 / 3))


class TestCameras(unittest.TestCase):
    def test_cameras_are_on_unless_switched_off(self):
        self.assertTrue(config()['cameras'])
        self.assertFalse(config({'build': {'cameras': False}})['cameras'])

    def test_the_old_camera_settings_are_refused(self):
        for local in ({'data': {'cameras': '/x/cameras.json'}}, {'camera_speed_fallback': {'a': 60}},
                      {'build': {'allow_missing_speed': True}}):
            with self.assertRaises(SystemExit):
                config(local)

    def test_a_camera_with_no_speed_takes_its_roads(self):
        import camera_write
        roads = [dict(id=1, hw='trunk', name='A', maxspeed='60', nodes=[[-21.0, 64.0], [-21.0, 64.01]]),
                 dict(id=2, hw='residential', name='B', maxspeed=None, nodes=[[-20.9, 64.0], [-20.9, 64.01]])]
        cams = [dict(id='a', lon=-21.0001, lat=64.005, speed_limit_kmh=None),
                dict(id='b', lon=-20.9001, lat=64.005, speed_limit_kmh=None),
                dict(id='c', lon=-20.9001, lat=64.005, speed_limit_kmh=90)]
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(cams, f)
        try:
            got, filled = camera_write.load_cameras(f.name, roads)
        finally:
            os.remove(f.name)
        self.assertEqual([c['speed_limit_kmh'] for c in got], [60, 30, 90])
        self.assertEqual({k: (v['way'], v['source']) for k, v in filled.items()},
                         {'a': (1, 'posted'), 'b': (2, 'class default')})


class TestAreaTree(unittest.TestCase):
    def test_tree_needs_every_step_that_names_rows(self):
        on = {'inter': True, 'point': True, 'ev': True, 'frway': True}
        self.assertIsNone(build.tree_refusal(on, {}, 'poland'))
        why = build.tree_refusal(dict(on, ev=False, frway=False), {}, 'poland')
        self.assertIn('ev, frway', why)
        self.assertIn('set [build] ev = true, frway = true', why)

    def test_tree_needs_the_whole_country(self):
        on = {'inter': True, 'point': True, 'ev': True, 'frway': True}
        self.assertIn('one municipality', build.tree_refusal(on, {'municipality': 'X'}, 'x'))


class TestKeepOrWrite(unittest.TestCase):
    def test_a_file_that_holds_the_data_is_touched_not_replaced(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'x.wkb')
            build.keep_or_write(path, b'one')
            os.utime(path, (1, 1))
            with mock.patch.object(os, 'replace', side_effect=OSError(16, 'Resource busy')):
                build.keep_or_write(path, b'one')
            self.assertGreater(os.path.getmtime(path), 1)
            build.keep_or_write(path, b'two')
            with open(path, 'rb') as f:
                self.assertEqual(f.read(), b'two')
            self.assertEqual(os.listdir(d), ['x.wkb'])


class TestScopeLimits(unittest.TestCase):
    def test_a_profile_sets_the_scope_check_limits(self):
        self.assertEqual(build.scope_limits({'addr': {'scope_row_share': 0.03, 'scope_big': 1200}}),
                         ['--row-share', '0.03', '--big-scope', '1200'])
        self.assertEqual(build.scope_limits({'addr': {'scope_big': 300}}), ['--big-scope', '300'])
        self.assertEqual(build.scope_limits({'addr': {'scope_lost_rows': 2}}), ['--lost-rows', '2'])

    def test_the_defaults_stand_where_a_profile_sets_none(self):
        self.assertEqual(build.scope_limits({}), [])
        self.assertEqual(build.scope_limits(clarion_profile.load('finland').raw), [])
        self.assertEqual(build.scope_limits(clarion_profile.load('sweden').raw), ['--row-share', '0.03', '--big-scope', '1200'])


if __name__ == '__main__':
    unittest.main()
