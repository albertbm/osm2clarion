# SPDX-License-Identifier: GPL-3.0-or-later
"""icode_tree: an area frame as a tree of lists, written back depth-first. The factory case
skips without a file:

    OSM2CLARION_FACTORY_ICODE=ICODE001.DAT python3 -m unittest tests.test_icode_tree
"""
import os
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools' / 'addr'))
import icode_io as ic
import icode_tree
from icode_tree import Node

ICODE_ENV = 'OSM2CLARION_FACTORY_ICODE'


def row(name, leaf=False, idx=0):
    return ic.pack_row(name, 0, 0, idx, leaf=leaf)


def small():
    """A top list with one country, a tier of two rows, the first with two leaves."""
    leaves = Node(ic.pack_list([row('A1', True), row('A2', True, 1)], 0, True), [[0, None], [len(row('A1', True)), None]])
    tier = Node(ic.pack_list([row('A'), row('B', True, 1)], 0), [[0, leaves], [len(row('A')), None]])
    return Node(ic.pack_list([row('X')], 0), [[0, tier]]), tier, leaves


def reread(top):
    return icode_tree.frame_tree(bytearray(0x200) + icode_tree.serialize(top), 0x200)


def sub_of(node, i):
    sub = node.kids[i][1]
    assert sub is not None
    return sub


class TestTree(unittest.TestCase):
    def test_a_frame_reads_back_as_written(self):
        top, tier, _leaves = small()
        blob = icode_tree.serialize(top)
        back = reread(top)
        self.assertEqual(icode_tree.serialize(back), blob)
        self.assertEqual(back.name(0), 'X')
        self.assertEqual([tier.name(i) for i in range(2)], ['A', 'B'])

    def test_lists_lie_depth_first_on_four_byte_boundaries(self):
        top, tier, leaves = small()
        blob = icode_tree.serialize(top)
        r = ic.read_list(blob, 0)[0]
        tier_at = r.roff * 2
        self.assertEqual(tier_at % 4, 0)
        a = ic.read_list(blob, tier_at)[0]
        self.assertGreater(a.roff * 2, tier_at, "the first row's list follows its own list")
        self.assertEqual((a.roff * 2) % 4, 0)
        self.assertEqual(a.cnt, len(leaves.raw) // 2)
        # a list's last terminator links to the list its parent row sits in; the top to none
        self.assertEqual(struct.unpack_from('>I', blob, len(top.raw) - 4)[0], icode_tree.TOP_LINK)
        self.assertEqual(struct.unpack_from('>I', blob, tier_at + len(tier.raw) - 4)[0], 0)

    def test_a_changed_tree_is_still_linked(self):
        """A leaf gets a list, a list gets a row, a row a longer name."""
        back = reread(small()[0])
        sub = icode_tree.empty_list(True)
        sub.append(row('B1', True))
        t2 = sub_of(back, 0)
        t2.set_sub(1, sub)
        t2.append(row('C', True))
        t2.rename(0, b'AAAAAAAA')
        t3 = sub_of(reread(back), 0)
        self.assertEqual([t3.name(i) for i in range(3)], ['AAAAAAAA', 'B', 'C'])
        self.assertEqual([r.idx for r in t3.rows()], [0, 1, 2])
        self.assertEqual(sub_of(t3, 1).name(0), 'B1')
        self.assertTrue(sub_of(t3, 1).deepest())
        self.assertIsNone(t3.kids[2][1])
        self.assertEqual([sub_of(t3, 0).name(i) for i in range(2)], ['A1', 'A2'])

    def test_rename_keeps_or_sets_the_field_width(self):
        top, tier, _leaves = small()
        before = len(tier.raw)
        tier.rename(0, b'Z')
        self.assertEqual((len(tier.raw), tier.name(0)), (before, 'Z'), 'a name that fits keeps the field')
        tier.rename(0, b'Z', width=8)
        self.assertEqual(len(tier.raw), before + 6)
        self.assertEqual([sub_of(reread(top), 0).name(i) for i in range(2)], ['Z', 'B'])

    def test_a_nameless_entry_moves_with_the_tree(self):
        """Between its rows and its last terminator a list may carry a nameless entry that points
        at a list of its own (UNITED KINGDOM's county list on the EU 2011 card): it stays after
        the rows, counts them, and its list follows the subtrees before it."""
        _top, _tier, leaves = small()
        rows_b = row('A') + row('B', True, 1)
        raw = bytearray(ic.pack_list([row('A'), row('B', True, 1)], 0))
        raw[len(rows_b):len(rows_b)] = struct.pack('>HHIHH', 6, 0, 0, 0, 2)
        own = Node(ic.pack_list([row('G1', True)], 0, True), [[0, None]])
        tier = Node(raw, [[0, Node(leaves.raw, [list(k) for k in leaves.kids])], [len(row('A')), None]], [[len(rows_b), own]])
        back = reread(Node(ic.pack_list([row('X')], 0), [[0, tier]]))
        t = sub_of(back, 0)
        self.assertEqual(t.extra[0][1].name(0), 'G1')
        sub_of(t, 0).append(row('A3', True))
        t.append(row('C', True))
        t4 = sub_of(reread(back), 0)
        self.assertEqual(t4.extra[0][1].name(0), 'G1')
        self.assertEqual([t4.name(i) for i in range(3)], ['A', 'B', 'C'])
        self.assertEqual(struct.unpack_from('>H', t4.raw, t4.extra[0][0] + 10)[0], 3)


class TestFile(unittest.TestCase):
    def file(self):
        """Two area frames back to back, German (5) and local (20), each the small tree."""
        blob = icode_tree.serialize(small()[0])
        f = bytearray(0x1000)
        struct.pack_into('>I', f, icode_tree.VOLUME, (0x400 // 0x800) << 8 | (0x400 % 0x800) // 0x100)
        for n, (lang, b) in enumerate([(5, 0xa00), (20, 0xb00)]):
            f[b:b + len(blob)] = blob
            struct.pack_into('>HIIIHHBB', f, 0x400 + 26 * n, 0xffff if n else 1, (b // 0x800) << 8 | (b % 0x800) // 0x100,
                             len(blob) // 2, 0, 0, 0, lang, 1)
        return bytes(f)

    def test_no_edit_gives_the_bytes_back(self):
        f = self.file()
        self.assertEqual(icode_tree.edit_frames(f, lambda top, lang: None), f)
        self.assertEqual([(lang, base) for _e, lang, base, _tot in icode_tree.area_frames(f)], [(5, 0xa00), (20, 0xb00)])

    def test_a_frame_that_grows_moves_the_next_by_whole_sectors(self):
        f = self.file()
        g = icode_tree.edit_frames(f, lambda top, lang: sub_of(top, 0).rename(0, b'A' * 300))
        self.assertEqual(len(g), len(f) + 0x800)
        self.assertEqual([base for _e, _lang, base, _tot in icode_tree.area_frames(g)], [0xa00, 0x1300])
        for _e, _lang, base, _tot in icode_tree.area_frames(g):
            self.assertEqual(sub_of(icode_tree.frame_tree(g, base), 0).name(0), 'A' * 300)

    def test_an_edit_of_one_language_leaves_the_other_frame(self):
        f = self.file()
        g = icode_tree.edit_frames(f, lambda top, lang: sub_of(top, 0).rename(1, b'C') if lang == 20 else None)
        (_e1, _l1, b1, t1), (_e2, _l2, b2, t2) = icode_tree.area_frames(g)
        self.assertEqual(g[b1:b1 + 2 * t1], f[0xa00:0xa00 + 2 * t1])
        self.assertEqual(sub_of(icode_tree.frame_tree(g, b2), 0).name(1), 'C')


@unittest.skipUnless(os.environ.get(ICODE_ENV), 'set %s to a factory ICODE001.DAT or ICADMnnn.DAT' % ICODE_ENV)
class TestFactory(unittest.TestCase):
    def test_every_frame_writes_back_byte_for_byte(self):
        d = Path(os.environ[ICODE_ENV]).read_bytes()
        frames = icode_tree.area_frames(d)
        self.assertTrue(frames)
        for _e, lang, base, tot in frames:
            blob = icode_tree.serialize(icode_tree.frame_tree(d, base))
            self.assertEqual(blob, d[base:base + len(blob)], 'language %d' % lang)
            self.assertLessEqual(len(blob), 2 * tot)
        self.assertEqual(icode_tree.edit_frames(d, lambda top, lang: None), d)


if __name__ == '__main__':
    unittest.main()
