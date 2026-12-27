#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The ways rd_build puts on level 4 and level 5 so that each is one net. No card needed."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import clarion_format, fa_encode, rd_build

try:
    import numpy
except ImportError:
    numpy = None

L2 = {'primary', 'secondary', 'tertiary', 'ferry'}


def way(wid, hw, *pts, **tags):
    """A way along the given (x, y) points, in units of about 100 m."""
    return dict(id=wid, hw=hw, nodes=[[-20 + x / 500, 64 + y / 1000] for x, y in pts], **tags)


def levels(w):
    return fa_encode.coarse_levels(w['hw'], w.get('ref'), w.get('junction'), w['id'])


@unittest.skipUnless(numpy, 'needs numpy')
class JoinLevels(unittest.TestCase):
    def setUp(self):
        self.fmt = rd_build.FMT

    def tearDown(self):
        rd_build.FMT = self.fmt
        fa_encode.pick_level5([])
        fa_encode.LEVEL5_ROUTES = fa_encode.PIECES = None

    def pick(self, ways, fmt=clarion_format.X08_02):
        rd_build.FMT = fmt
        fa_encode.pick_level5(ways, 1.0)
        return rd_build.join_levels(ways, L2)

    def test_the_street_between_two_numbered_roads_goes_on_level_4(self):
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'primary', (130, 0), (400, 0), ref='2'),
                way(3, 'tertiary', (100, 0), (130, 0)), way(4, 'tertiary', (100, 0), (100, 40))]
        out = self.pick(ways)
        self.assertEqual(out[4][:2], (1, 1))
        self.assertEqual(out[4][2], [])
        self.assertEqual(out[5][:2], (1, 1))       # both roads are level-5 routes here, so level 5 takes it too
        self.assertEqual([levels(w) for w in ways[2:]], [(5, 4), ()])
        self.assertTrue(rd_build.joined_minor(ways[2]))
        self.assertFalse(rd_build.joined_minor(ways[3]))

    def test_a_joined_street_is_class_6_on_every_level(self):
        for hw in ('tertiary', 'residential', 'service'):
            self.assertEqual(fa_encode.layer_class('lift6:' + hw, 1), (6, 6))
            self.assertEqual(fa_encode.layer_class('lift6:' + hw, 2), (6, 6))

    def test_a_way_below_level_2_is_never_taken(self):
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'primary', (130, 0), (400, 0), ref='2'),
                way(3, 'residential', (100, 0), (130, 0))]
        out = self.pick(ways)
        self.assertEqual(out[4][:2], (0, 0))
        self.assertEqual(len(out[4][2]), 1)
        ways[2]['lift'] = True          # lift_ways put it on level 2
        self.assertEqual(self.pick(ways)[4][:2], (1, 1))

    def test_a_way_in_two_pieces_is_not_taken(self):
        # the levels go by way id: the far piece would be on level 4 with nothing beside it
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'primary', (130, 0), (400, 0), ref='2'),
                way(3, 'tertiary', (100, 0), (130, 0)), way(3, 'tertiary', (500, 50), (520, 50))]
        out = self.pick(ways)
        self.assertEqual(out[4][0], 0)
        self.assertEqual(levels(ways[2]), ())

    def test_a_small_part_nothing_reaches_comes_off_the_level(self):
        ways = [way(1, 'primary', (0, 0), (400, 0), ref='1'), way(2, 'primary', (0, 30), (20, 30), ref='2'),
                way(3, 'primary', (0, 300), (400, 300), ref='3')]
        out = self.pick(ways)
        self.assertEqual(out[4][5], 1)
        self.assertEqual(len(out[4][2]), 1)             # the long one stays and is counted
        self.assertEqual([levels(w) for w in ways], [(5, 4), (), (5, 4)])

    def test_a_ferry_end_is_landed_where_the_stock_card_lands_them(self):
        ways = [way(1, 'primary', (0, 0), (50, 0), (100, 0), ref='1'), way(2, 'tertiary', (50, 0), (50, 10)),
                way(3, 'ferry', (50, 10), (50, 300))]
        self.assertEqual(self.pick(ways, clarion_format.X08_03)[4], (0, 0, [], 0, 0, 0, 0))
        self.assertEqual(levels(ways[1]), ())
        out = self.pick(ways, clarion_format.X08_02)
        self.assertEqual((out[4][0], out[4][3]), (1, 1))
        self.assertEqual(levels(ways[1]), (4,))

    def test_a_ferry_between_roads_off_level_4_comes_off_it(self):
        # Finland's 180 in the Turku archipelago: a secondary road, level 2 only, over two ferries
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'secondary', (100, 0), (100, 80), ref='180'),
                way(3, 'ferry', (100, 80), (100, 90), ref='180'), way(4, 'secondary', (100, 90), (100, 200), ref='180'),
                way(5, 'ferry', (100, 200), (100, 205), ref='180'), way(6, 'secondary', (100, 205), (100, 300), ref='180')]
        out = self.pick(ways)
        self.assertEqual(out[4][6], 2)
        self.assertEqual([levels(w) for w in ways], [(5, 4), (), (), (), (), ()])
        # the QY8 stock card was not measured: there every ferry stays
        self.assertEqual(self.pick(ways, clarion_format.X08_03)[4][6], 0)
        self.assertEqual(levels(ways[2]), (4,))

    def test_a_ferry_between_two_level_4_roads_stays(self):
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(3, 'ferry', (100, 0), (100, 50)),
                way(2, 'primary', (100, 50), (100, 400), ref='2')]
        out = self.pick(ways)
        self.assertEqual(out[4][6], 0)
        self.assertIn(4, levels(ways[1]))

    def test_ferry_ways_that_meet_at_sea_are_one_line(self):
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(3, 'ferry', (100, 0), (100, 50)),
                way(4, 'ferry', (100, 50), (100, 90)), way(2, 'primary', (100, 90), (100, 400), ref='2')]
        self.assertEqual(self.pick(ways)[4][6], 0)
        # with a street at the far end it is a ferry to an island, in two ways
        ways[3] = way(2, 'tertiary', (100, 90), (100, 400))
        self.assertEqual(self.pick(ways)[4][6], 2)
        self.assertEqual([levels(w) for w in ways[1:3]], [(), ()])

    def test_a_ferry_that_leaves_the_set_stays(self):
        # one end abroad, or in water past the border: nothing says what road it lands on there
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'tertiary', (100, 0), (100, 900)),
                way(3, 'ferry', (100, 900), (100, 990)), way(4, 'ferry', (100, 990), (100, 1500))]
        out = self.pick(ways)
        self.assertEqual(out[4][6], 0)
        self.assertEqual([4 in levels(w) for w in ways[2:]], [True, True])

    def test_no_road_is_put_on_level_4_to_land_a_ferry_that_comes_off_it(self):
        # the quay at (100, 10) is 1 km from road 1, the far quay lands on a street with no level-4 road near
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'tertiary', (100, 0), (100, 10)),
                way(3, 'ferry', (100, 10), (100, 300)), way(4, 'tertiary', (100, 300), (100, 900))]
        out = self.pick(ways)
        self.assertEqual((out[4][0], out[4][3], out[4][6]), (0, 0, 1))
        self.assertEqual([levels(w) for w in ways], [(5, 4), (), (), ()])

    def test_a_one_way_joiner_takes_the_way_back_with_it(self):
        # Finland's 180 through Parainen: the two arms of a divided stretch, one way each
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'primary', (130, 0), (400, 0), ref='2'),
                way(3, 'tertiary', (100, 0), (115, 1), (130, 0), dir=1), way(4, 'tertiary', (130, 0), (115, -2), (100, 0), dir=1),
                way(5, 'tertiary', (130, 0), (130, 40))]
        out = self.pick(ways)
        self.assertEqual(out[4][:2], (2, 1))
        self.assertEqual([levels(w) for w in ways[2:]], [(5, 4), (5, 4), ()])

    def test_a_landing_on_the_end_of_a_one_way_arm_gets_the_way_on(self):
        # Stockholm's Stadsgården: the joiner meets road 222 where its arm towards the quay ends
        road = way(1, 'primary', (0, 0), (50, 0), (100, 0), ref='1')
        arm = way(2, 'primary', (100, 0), (100, 10), ref='1', dir=1)
        joiner = way(3, 'tertiary', (100, 10), (101, 11), dir=1)
        landing = way(4, 'tertiary', (101, 11), (130, 20))
        link = way(5, 'tertiary', (101, 11), (98, 12), dir=1)
        away = way(6, 'primary', (98, 12), (98, 2), (100, 0), ref='1', dir=1)
        street = way(7, 'tertiary', (100, 10), (100, 50))
        lower = [joiner, landing, link, away, street]
        self.assertEqual(rd_build.ways_on([road, arm], lower, {0, 1}), {2, 3})
        # the way on is only taken within the cap
        self.assertEqual(rd_build.ways_on([road, arm], lower, {0, 1}, cap=1000), set())
        # a way the net reaches both ways needs nothing
        both = [dict(joiner, dir=0), landing, link, away, street]
        self.assertEqual(rd_build.ways_on([road, dict(arm, dir=0)], both, {0, 1}), set())

    def test_the_net_is_the_largest_set_a_drive_joins_both_ways(self):
        out = {1: [2], 2: [3], 3: [1, 4], 4: [5], 5: [4], 6: [1]}
        self.assertEqual(rd_build.largest_loop(out), {1, 2, 3})

    def test_a_way_back_that_is_too_long_stays_off(self):
        far = [(130, 0), (130, 300), (100, 300), (100, 0)]          # 60 km round, the way out is 3 km
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'primary', (130, 0), (400, 0), ref='2'),
                way(3, 'tertiary', (100, 0), (130, 0), dir=1), way(4, 'tertiary', *far, dir=1)]
        self.pick(ways)
        self.assertEqual([levels(w) for w in ways[2:]], [(5, 4), ()])

    def test_the_pick_keeps_the_joined_ways(self):
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'primary', (130, 0), (400, 0), ref='2'),
                way(3, 'tertiary', (100, 0), (130, 0))]
        self.pick(ways)
        self.assertIn([3, [5, 4]], fa_encode.way_levels(ways))
        state = fa_encode.level5_state()
        fa_encode.JOINED = {}
        fa_encode.level5_state(state)
        self.assertEqual(fa_encode.JOINED, {3: (5, 4)})

    def test_a_level_5_part_takes_the_level_4_road_between(self):
        ways = [way(1, 'trunk', (0, 0), (2000, 0), ref='E 1'), way(2, 'trunk', (2030, 0), (3000, 0), ref='E 2'),
                way(3, 'primary', (2000, 0), (2030, 0), ref='30'), way(4, 'primary', (2000, 0), (2000, 900), ref='31')]
        rd_build.FMT = clarion_format.X08_02
        fa_encode.pick_level5(ways, 0.5)
        if levels(ways[2]) != (4,) or levels(ways[0]) != (5, 4) or levels(ways[1]) != (5, 4):
            self.skipTest('the pick put the roads elsewhere: %r' % [levels(w) for w in ways])
        out = rd_build.join_levels(ways, L2 | {'trunk'})
        self.assertEqual(out[5][:2], (1, 1))
        self.assertEqual(levels(ways[2]), (5, 4))
        self.assertEqual(levels(ways[3]), (4,))


class WholeSet(unittest.TestCase):
    def test_ferry_water_that_leaves_the_country_is_not_read(self):
        # Helsinki to Tallinn: the stretches past the border met other ferries in Tallinn, and
        # Finland's pick took two lines that land on no level-5 road for landed
        import json, tempfile
        ways = [way(1, 'primary', (0, 0), (100, 0), ref='1', country=246), way(2, 'ferry', (100, 0), (100, 50), country=246),
                way(2, 'ferry', (100, 50), (100, 900), water=True),
                # Køge to Rønne: out of the country's waters and back in
                way(3, 'ferry', (0, 0), (0, 50), country=246), way(3, 'ferry', (0, 50), (0, 500), water=True),
                way(3, 'ferry', (0, 500), (0, 550), country=246)]
        with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
            json.dump(ways, f); f.flush()
            got = rd_build.whole_set(f.name, set(), False, None, [])
        self.assertEqual([(w['id'], bool(w.get('water'))) for w in got], [(1, False), (2, False), (3, False), (3, True), (3, False)])


if __name__ == '__main__':
    unittest.main()
