#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The ways osm_roads keeps to join a cut-off road to the net. No OSM extract needed."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import osm_roads

try:
    import numpy
except ImportError:
    numpy = None


def road(*nodes, m=1000.0):
    return (list(nodes), m, True)


def ferry(*nodes, m=1000.0):
    return (list(nodes), m, False)


class JoinerTags(unittest.TestCase):
    def test_service_ways_and_tracks_may_join(self):
        self.assertTrue(osm_roads.joiner({'highway': 'service'}, 'service'))
        self.assertTrue(osm_roads.joiner({'highway': 'service', 'service': 'driveway'}, 'service'))
        self.assertTrue(osm_roads.joiner({'highway': 'track'}, 'track'))

    def test_other_classes_do_not(self):
        for hw in ('path', 'footway', 'pedestrian', 'construction', 'residential'):
            self.assertFalse(osm_roads.joiner({'highway': hw}, hw), hw)

    def test_a_way_closed_to_cars_never_joins(self):
        for tags in ({'motor_vehicle': 'no'}, {'access': 'no'}, {'vehicle': 'no'},
                     {'motor_vehicle': 'agricultural'}, {'access': 'forestry'}, {'access': 'permit'},
                     {'access': 'yes', 'motor_vehicle': 'no'}):
            self.assertFalse(osm_roads.joiner(dict(tags, highway='track'), 'track'), tags)

    def test_a_private_road_joins_whatever_its_class(self):
        # the 2014 card has 180 of the 226 private ways that lead to a cut-off part in Finland as plain roads
        for hw in ('unclassified', 'residential', 'service', 'track'):
            self.assertTrue(osm_roads.joiner({'highway': hw, 'access': 'private'}, hw), hw)
            self.assertTrue(osm_roads.joiner({'highway': hw, 'motor_vehicle': 'private'}, hw), hw)
        self.assertFalse(osm_roads.joiner({'highway': 'footway', 'access': 'private'}, 'footway'))
        self.assertFalse(osm_roads.joiner({'highway': 'residential', 'access': 'private', 'area': 'yes'}, 'residential'))
        self.assertFalse(osm_roads.joiner({'highway': 'residential', 'access': 'private', 'motor_vehicle': 'no'}, 'residential'))
        self.assertFalse(osm_roads.joiner({'highway': 'residential', 'motor_vehicle': 'no'}, 'residential'))

    def test_a_way_open_to_who_goes_there_joins(self):
        for tags in ({'access': 'destination'}, {'access': 'customers'}, {'motor_vehicle': 'yes'},
                     {'access': 'no', 'motor_vehicle': 'yes'}):
            self.assertTrue(osm_roads.joiner(dict(tags, highway='service'), 'service'), tags)

    def test_an_area_does_not_join(self):
        self.assertFalse(osm_roads.joiner({'highway': 'service', 'area': 'yes'}, 'service'))


def track(*nodes, m=1000.0):
    """A left-out way of m metres, its nodes evenly spaced."""
    return (list(nodes), [m * k / (len(nodes) - 1) for k in range(len(nodes))])


@unittest.skipUnless(numpy, 'needs numpy')
class Joiners(unittest.TestCase):
    NET = [road(1, 2, m=9000), road(2, 3, m=9000)]

    def test_the_shortest_chain_is_kept_and_no_other_way(self):
        kept = self.NET + [road(10, 11)]
        spare = [track(3, 10, m=100), track(1, 20, m=100), track(20, 11, m=200), track(11, 30, m=50)]
        picked, joined, left = osm_roads.joiners(kept, spare)
        self.assertEqual((picked, joined, left), ([(0, 0, 1)], 1, []))

    def test_a_chain_runs_through_another_part(self):
        kept = self.NET + [road(10, 11), road(20, 21)]
        spare = [track(3, 10, m=2000), track(11, 20, m=2000)]
        self.assertEqual(osm_roads.joiners(kept, spare), ([(0, 0, 1), (1, 0, 1)], 2, []))

    def test_the_cap_counts_every_left_out_metre_from_the_net(self):
        kept = self.NET + [road(10, 11), road(20, 21, m=700)]
        spare = [track(3, 10, m=3000), track(11, 20, m=3000)]
        # 6000 m of left-out way lead to the second part: the cap leaves it, not the extract
        self.assertEqual(osm_roads.joiners(kept, spare), ([(0, 0, 1)], 1, [(700, 6000, [3])]))
        self.assertEqual(osm_roads.joiners(kept, spare, cap=6000), ([(0, 0, 1), (1, 0, 1)], 2, []))

    def test_a_chain_past_the_cap_is_kept_when_the_road_it_joins_is_longer(self):
        spare = [track(3, 10, m=5460)]
        self.assertEqual(osm_roads.joiners(self.NET + [road(10, 11, m=23800)], spare), ([(0, 0, 1)], 1, []))
        self.assertEqual(osm_roads.joiners(self.NET + [road(10, 11, m=5459)], spare), ([], 0, [(5459, 5460, [2])]))

    def test_a_part_a_kept_chain_runs_through_is_joined_with_it(self):
        # the hut road could not have 6 km of track for itself; the long road beyond it brings them
        kept = self.NET + [road(10, 11, m=300), road(20, 21, m=9000)]
        spare = [track(3, 10, m=6000), track(11, 20, m=100)]
        self.assertEqual(osm_roads.joiners(kept, spare), ([(0, 0, 1), (1, 0, 1)], 2, []))

    def test_only_the_stretch_between_the_part_and_the_net_is_kept(self):
        # the track leaves the net at 1, meets the part at 10 and comes back to the net at 3
        kept = self.NET + [road(10, 11)]
        picked, joined, left = osm_roads.joiners(kept, [track(1, 40, 10, 41, 42, 3, m=500)])
        self.assertEqual((picked, joined, left), ([(0, 0, 2)], 1, []))
        # its dead-end tail past the part is not kept either
        picked, _, _ = osm_roads.joiners(kept, [track(50, 10, 51, 3, 52, m=400)])
        self.assertEqual(picked, [(0, 1, 3)])

    def test_the_metres_of_a_chain_are_those_of_the_stretch(self):
        # 6 km of track, of which the part needs the first 2 km
        every = []
        osm_roads.joiners(self.NET + [road(10, 11, m=100)], [track(3, 10, 60, 61, m=6000)], every=every)
        self.assertEqual(every, [(100, 2000, [2])])

    def test_two_parts_on_one_track_do_not_link_two_places_of_the_net(self):
        # net 1 - a - b - net 3: each part takes the end of the track nearer to it, the middle is left out
        kept = self.NET + [road(10, 11), road(20, 21)]
        picked, joined, left = osm_roads.joiners(kept, [track(1, 10, 20, 3, m=3000)])
        self.assertEqual((picked, joined), ([(0, 0, 1), (0, 2, 3)], 2))
        # a third part between them hangs on one of the two, and still nothing runs through
        kept = self.NET + [road(10, 11), road(20, 21), road(30, 31)]
        picked, joined, left = osm_roads.joiners(kept, [track(1, 10, 30, 70, 20, 3, m=5000)])
        self.assertEqual((picked, joined), ([(0, 0, 2), (0, 4, 5)], 3))

    def test_two_chains_that_cross_do_not_link_two_places_of_the_net(self):
        # tracks from net nodes 1 and 3 cross at 50 on the way to their parts
        kept = self.NET + [road(10, 11), road(20, 21)]
        spare = [track(1, 50, 10, m=200), track(3, 50, 20, m=300)]
        picked, joined, left = osm_roads.joiners(kept, spare)
        self.assertEqual((picked, joined), ([(0, 0, 2), (1, 1, 2)], 2))

    def test_a_part_nothing_reaches_is_left_and_counted(self):
        kept = self.NET + [road(10, 11, m=400), road(11, 12, m=300)]
        self.assertEqual(osm_roads.joiners(kept, [track(12, 40)]), ([], 0, [(700, None, [2, 3])]))

    def test_a_kept_ferry_carries_the_chain(self):
        kept = self.NET + [ferry(50, 51, m=40000), road(60, 61)]
        spare = [track(3, 50, m=200), track(51, 60, m=300)]
        self.assertEqual(osm_roads.joiners(kept, spare), ([(0, 0, 1), (1, 0, 1)], 1, []))

    def test_a_loose_ferry_is_no_part_to_join(self):
        kept = self.NET + [ferry(50, 51, m=40000)]
        self.assertEqual(osm_roads.joiners(kept, [track(3, 50, m=200)]), ([], 0, []))

    def test_the_net_is_the_part_with_the_most_road(self):
        kept = [road(1, 2, m=100), road(2, 3, m=100), road(3, 4, m=100), road(10, 11, m=5000)]
        spare = [track(4, 10, m=50)]
        # the three short ways are the cut-off part: its metres would be listed were it left
        self.assertEqual(osm_roads.joiners(kept, [])[2], [(300, None, [0, 1, 2])])
        self.assertEqual(osm_roads.joiners(kept, spare), ([(0, 0, 1)], 1, []))

    def test_ways_meet_at_any_node_they_share(self):
        kept = [road(1, 2, 3, 4, m=9000), road(10, 11)]
        self.assertEqual(osm_roads.joiners(kept, [track(20, 3, 21, 10, m=90)]), ([(0, 1, 3)], 1, []))

    def test_every_part_is_listed_with_its_chain_whatever_was_picked(self):
        kept = self.NET + [road(10, 11, m=400), road(20, 21, m=700), road(30, 31, m=50)]
        every = []
        osm_roads.joiners(kept, [track(3, 10, m=254), track(1, 20, m=8000)], every=every)
        self.assertEqual(sorted(every), [(50, None, [4]), (400, 254, [2]), (700, 8000, [3])])

    def test_within_reach(self):
        self.assertTrue(osm_roads.within_reach(100, 5000))
        self.assertFalse(osm_roads.within_reach(100, 5001))
        self.assertTrue(osm_roads.within_reach(6000, 6000))
        self.assertFalse(osm_roads.within_reach(6000, None))

    def test_parts_left_come_longest_first(self):
        kept = self.NET + [road(10, 11, m=200), road(20, 21, m=900)]
        self.assertEqual([p[0] for p in osm_roads.joiners(kept, [])[2]], [900, 200])

    def test_a_part_left_is_written_with_its_ways_and_its_chain(self):
        ways = [(7, {'name': 'Holt'}, 'unclassified', [(-18.0, 63.0), (-18.0, 63.01), (-18.0, 63.02)]),
                (8, {}, 'unclassified', [(-18.0, 63.02), (-18.01, 63.02)])]
        part = osm_roads.cut_off_part(2700, None, ways)
        self.assertEqual((part['km'], part['chain_km'], part['ways'], part['names']), (2.7, None, [7, 8], ['Holt']))
        self.assertEqual(part['at'], [63.01, -18.0])    # on the longest way, not between ways
        self.assertEqual(part['lines'][1], [[-18.0, 63.02], [-18.01, 63.02]])
        self.assertEqual(osm_roads.cut_off_part(2700, 6400, ways)['chain_km'], 6.4)

    def test_nothing_kept_gives_nothing(self):
        self.assertEqual(osm_roads.joiners([], [track(1, 2)]), ([], 0, []))



class OwnParts(unittest.TestCase):
    def test_a_part_past_the_border_is_not_the_countrys_to_list(self):
        inside = lambda p: p[0] < 10
        self.assertTrue(osm_roads.own_part([[(12, 0), (11, 0)], [(11, 0), (9, 0)]], inside))
        self.assertFalse(osm_roads.own_part([[(12, 0), (11, 0)], []], inside))


class QuietFerries(unittest.TestCase):
    """A ferry whose tags say nothing about cars is a car ferry when it runs from road to road."""

    def test_what_says_nothing_about_cars(self):
        self.assertTrue(osm_roads.quiet_ferry({'route': 'ferry', 'fee': 'no'}))
        self.assertTrue(osm_roads.quiet_ferry({'route': 'ferry', 'bicycle': 'yes'}))
        self.assertFalse(osm_roads.quiet_ferry({'route': 'ferry', 'motor_vehicle': 'yes'}))    # kept already
        self.assertFalse(osm_roads.quiet_ferry({'route': 'ferry', 'motor_vehicle': 'no'}))
        self.assertFalse(osm_roads.quiet_ferry({'route': 'ferry', 'access': 'private'}))
        self.assertFalse(osm_roads.quiet_ferry({'highway': 'residential'}))

    def test_it_needs_a_kept_road_at_both_ends(self):
        net = [road(1, 2), road(3, 4), ferry(5, 6)]
        # road to road; road to a pier no road has; pier to pier; onto another ferry; a loop
        quiet = [(2, 3), (2, 9), (8, 9), (2, 5), (2, 2)]
        self.assertEqual(osm_roads.road_ferries(quiet, net), [0])
        self.assertEqual(osm_roads.road_ferries([], net), [])


@unittest.skipUnless(numpy, 'needs numpy')
class FerryEnds(unittest.TestCase):
    """A ferry that ends on a way the filter leaves out is landed on the nearest road."""
    NET = [road(1, 2, m=9000), road(2, 3, m=9000)]

    def test_a_ferry_across_a_fjord_lands_at_both_ends(self):
        # the road goes round, so no part is cut off; without the quays the ferry joins nothing
        kept = self.NET + [ferry(60, 61)]
        spare = [track(1, 60, m=30), track(61, 70, 3, m=40), track(70, 71, m=10)]
        self.assertEqual(osm_roads.joiners(kept, spare), ([], 0, []))
        landed = []
        picked, joined, left = osm_roads.joiners(kept, spare, landed=landed)
        self.assertEqual((picked, joined, left), ([(0, 0, 1), (1, 0, 2)], 0, []))
        self.assertEqual(sorted(landed), [30, 40])

    def test_only_as_far_as_the_first_road(self):
        kept = self.NET + [ferry(3, 60)]
        landed = []
        picked, _, _ = osm_roads.joiners(kept, [track(60, 1, 80, 2, m=300)], landed=landed)
        self.assertEqual(picked, [(0, 0, 1)])
        self.assertEqual(landed, [100])

    def test_an_end_on_a_road_or_on_another_ferry_at_sea_needs_nothing(self):
        kept = self.NET + [ferry(3, 60), ferry(60, 1)]
        landed = []
        self.assertEqual(osm_roads.joiners(kept, [track(70, 2, m=10)], landed=landed)[0], [])
        self.assertEqual(landed, [])

    def test_a_quay_where_ferries_meet_is_landed(self):
        # Eckerö: three ferry ways end on one node of the quay's service way, 200 m from the road
        kept = self.NET + [ferry(80, 60), ferry(60, 81), ferry(60, 82)]
        landed = []
        picked, _, _ = osm_roads.joiners(kept, [track(60, 70, m=120), track(70, 2, m=80)], landed=landed)
        self.assertEqual(picked, [(0, 0, 1), (1, 0, 1)])
        self.assertEqual(sorted(landed, key=str), [200, None, None, None])

    def test_no_road_within_the_cap(self):
        kept = self.NET + [ferry(3, 60), ferry(1, 80)]
        landed = []
        picked, _, _ = osm_roads.joiners(kept, [track(60, 2, m=6000)], landed=landed)
        self.assertEqual(picked, [])
        self.assertEqual(landed, [None, None])      # one too far, one that touches no way at all

    def test_an_island_behind_a_ferry_and_a_quay_is_joined_once(self):
        kept = self.NET + [ferry(3, 60), road(61, 62)]
        landed = []
        picked, joined, left = osm_roads.joiners(kept, [track(60, 61, m=40)], landed=landed)
        self.assertEqual((picked, joined, left), ([(0, 0, 1)], 1, []))
        self.assertEqual(landed, [40])


if __name__ == '__main__':
    unittest.main()
