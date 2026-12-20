#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""An ICODE / ICADM area frame as a tree of lists, and the frame written back from it.

A language frame holds every list of the area tree (country, voivodeship, county, ... each
list one record chain with its terminators) in depth-first order: a list, then the list
under its first row and everything below that, then the list under its second row, and so
on, each list starting on a 4-byte boundary (2 zero bytes where a list ends on an odd
halfword). The unit relies on that order: with one voivodeship's county list moved to the
end of the frame, picking Poland restarts it (a read sized from the gap between two
siblings' lists). So a changed tree is written back whole, in that order.

    frame_tree(d, base) -> Node           the frame's top list and everything under it
    serialize(top) -> bytes               the frame in depth-first order
    write_frames(d, {k: bytes})           frames put back, the frames after one that grew
                                          moved down by whole 0x800 sectors

serialize(frame_tree(...)) gives every one of the 8 language frames of the EU 2011 card's
ICODE001.DAT and ICADM021.DAT back byte for byte (with the frame's unreferenced tail, e.g.
an orphan GIBRALTAR list after the German frame's tree, kept by write-back as it was).

A list keeps its own bytes as stored (its terminators may be one more than icode_io.pack_list
writes); offsets in it (a row's child list and size, the last terminator's link to the list
its parent sits in) are filled in when the frame is written.
"""
import copy
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import icode_io as ic

VOLUME = 0x800 + 6 * 13
TOP_LINK = 0xffffffff        # the top list links to no list


class Node:
    """One list: its stored bytes (rows, then terminators) and, per row in order, the list
    under it (None for a row with none).

    Some lists carry, between their rows and their last terminator, a nameless entry that
    points at a list of its own (the country list of UNITED KINGDOM ends with one, 6
    halfwords, idx = the row count, its list right after the last county's subtree). The
    unit reads a subtree up to the next list a row or such an entry points at, so these lists
    move with the tree like any other ("extra")."""

    __slots__ = ('raw', 'kids', 'extra')

    def __init__(self, raw, kids, extra=None):
        self.raw = bytearray(raw)
        self.kids = kids             # [[row offset in raw, Node | None], ...]
        self.extra = extra or []     # [[nameless entry offset in raw, Node], ...]

    def rows(self):
        return ic.read_list(self.raw, 0)

    def rows_end(self):
        return sum(r.rlen * 2 for r in self.rows())

    def deepest(self):
        """Whether the list carries the deepest-level terminator (its row count)."""
        return bool(struct.unpack_from('>H', self.raw, self.rows_end())[0] & ic.NOSUB)

    def name(self, i):
        r = ic.read_row(self.raw, self.kids[i][0])
        return r.field.split(b'\0')[0].decode('latin-1')

    def row_bytes(self, i):
        p = self.kids[i][0]
        return bytes(self.raw[p:p + ic.read_row(self.raw, p).rlen * 2])

    def append(self, row, sub=None):
        """Add a row (its bytes; idx is set here) at the end of the list, with the list under it."""
        row = bytearray(row)
        at = self.rows_end()
        struct.pack_into('>H', row, 10, len(self.kids))
        if sub is not None:
            struct.pack_into('>H', row, 0, struct.unpack_from('>H', row, 0)[0] & 0x7fff)
        deepest = self.deepest()
        self.raw[at:at] = row
        if deepest:          # the row count in the deepest-level terminator
            struct.pack_into('>H', self.raw, at + len(row) + 10, len(self.kids) + 1)
        for x in self.extra:  # a nameless entry stays after the rows, its idx the row count
            x[0] += len(row)
            struct.pack_into('>H', self.raw, x[0] + 10, len(self.kids) + 1)
        self.kids.append([at, sub])

    def set_sub(self, i, sub):
        """Give row i a list under it (it may have been a leaf)."""
        p = self.kids[i][0]
        struct.pack_into('>H', self.raw, p, struct.unpack_from('>H', self.raw, p)[0] & 0x7fff)
        self.kids[i][1] = sub

    def rename(self, i, name, width=None):
        """Row i under another name; a longer one makes the row (and the list) longer.
        width: the field's bytes (at least the name's), else it keeps its own."""
        p = self.kids[i][0]
        r = ic.read_row(self.raw, p)
        nm = name + b'\0' * (-len(name) % 2)
        if width is not None:
            assert width % 2 == 0 and width >= len(nm), (name, width)
            nm = nm.ljust(width, b'\0')
        elif len(nm) <= r.nlen * 2:
            nm = nm.ljust(r.nlen * 2, b'\0')     # the field keeps its width, as the card has it
        head = struct.pack('>HHIHH', (len(nm) // 2 + 6) | (ic.NOSUB if r.nosub else 0), len(nm) // 2, r.roff, r.cnt, r.idx)
        old = r.rlen * 2
        self.raw[p:p + old] = head + nm
        delta = 12 + len(nm) - old
        for k in self.kids[i + 1:] + self.extra:
            k[0] += delta


def empty_list(deepest):
    return Node(ic.pack_list([], 0, deepest), [])


def list_len(d, off):
    """Bytes of the list at off up to its last terminator (the one without the no-sub bit)."""
    rows = ic.read_list(d, off)
    q = off + sum(r.rlen * 2 for r in rows)
    while True:
        rlen = struct.unpack_from('>H', d, q)[0]
        q += (rlen & 0x7fff) * 2
        if not rlen & ic.NOSUB:
            return q - off


def parse(d, base, off, size):
    """The list at halfword offset off of the frame at base (size halfwords, its last
    terminator included) and everything under it, as Nodes. Reads the row heads straight
    from the bytes: the whole European file has 6.5 million rows."""
    unpack = struct.unpack_from
    start = base + off * 2
    raw = bytes(d[start:start + size * 2])
    kids, p = [], 0
    while True:
        rlen, nlen, roff, cnt = unpack('>HHIH', raw, p)
        if nlen == 0:
            break
        kids.append([p, parse(d, base, roff, cnt) if not rlen & 0x8000 and cnt else None])
        p += (rlen & 0x7fff) * 2
    extra = []
    while p + 12 <= len(raw):
        rlen, _nlen, roff, cnt = unpack('>HHIH', raw, p)
        if rlen & ic.NOSUB:
            p += (rlen & 0x7fff) * 2
            continue
        if roff == 0xffffffff or not cnt:
            break
        extra.append([p, parse(d, base, roff, cnt)])
        p += (rlen & 0x7fff) * 2
    return Node(raw, kids, extra)


def frame_tree(d, base):
    return parse(d, base, 0, list_len(d, base) // 2)


def serialize(top):
    out = bytearray()

    def lay(node, link):
        if len(out) % 4:
            out.extend(bytes(4 - len(out) % 4))
        at = len(out)
        out.extend(node.raw)
        struct.pack_into('>I', out, at + len(node.raw) - 4, link)
        for p, sub in node.kids + node.extra:
            if sub is not None:
                so = lay(sub, at // 2)
                struct.pack_into('>IH', out, at + p + 4, so, len(sub.raw) // 2)
        return at // 2
    lay(top, TOP_LINK)
    return bytes(out)


def all_frames(d):
    """[(table entry offset, kind, language, frame byte offset, size in halfwords)] of every frame."""
    a = struct.unpack_from('>I', d, VOLUME)[0]
    p = (a >> 8) * 0x800 + (a & 0xff) * 0x100
    out = []
    while True:
        nxt, sa, tot, _z, _flc, _f20, lang, kind = struct.unpack_from('>HIIIHHBB', d, p)
        out.append((p, kind, lang, (sa >> 8) * 0x800 + (sa & 0xff) * 0x100, tot))
        if nxt == 0xffff:
            return out
        p += 26


def area_frames(d):
    """[(table entry offset, language, frame byte offset, size in halfwords)] of the area frames."""
    return [(e, lang, base, tot) for e, kind, lang, base, tot in all_frames(d) if kind == 1]


def edit_frames(d, edit):
    """New bytes with every area frame rebuilt: edit(top Node, language) changes the tree in
    place. The frame's unreferenced tail (bytes after its tree) stays after the new tree; the
    frames after one that grew past the next frame's start move down by whole 0x800 sectors.
    An edit that changes nothing gives the bytes back as they were."""
    d = bytearray(d)
    news, same = [], True
    for e, lang, base, tot in area_frames(d):
        top = frame_tree(d, base)
        rest = bytes(d[base + len(serialize(top)):base + tot * 2])
        edit(top, lang)
        news.append(serialize(top) + rest)
        same = same and news[-1] == bytes(d[base:base + tot * 2])
    if same:
        return bytes(d)
    for k, new in enumerate(news):
        e, lang, base, tot = area_frames(d)[k]
        limit = min((f[3] for f in all_frames(d) if f[3] > base), default=len(d))
        if base + len(new) > limit:
            pad = -(-(base + len(new) - limit) // 0x800) * 0x800
            d[limit:limit] = bytes(pad)
            for e2, _k2, _l2, b2, _t2 in all_frames(d):
                if b2 >= limit:
                    nb = b2 + pad
                    struct.pack_into('>I', d, e2 + 2, ((nb // 0x800) << 8) | ((nb % 0x800) // 0x100))
        old_end = base + tot * 2
        d[base:base + len(new)] = new
        if base + len(new) < old_end:
            d[base + len(new):old_end] = bytes(old_end - base - len(new))
        struct.pack_into('>I', d, e + 6, len(new) // 2)
    return bytes(d)


def country(top, ordinal):
    """(the list holding the country's row, its index there): ICODE lists every country, ICADM only its own."""
    i = next(i for i, r in enumerate(top.rows()) if r.idx == ordinal)
    return top, i


def at(top, ordinal, ladder):
    """(list, index) of the row at a ladder (country ordinal first, then places among siblings)."""
    node, i = country(top, ordinal)
    for k in ladder[1:]:
        node, i = node.kids[i][1], k
    return node, i


def deep_copy(node):
    return copy.deepcopy(node)


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('icode', help='ICODE001.DAT or ICADMnnn.DAT: says whether each frame writes back byte for byte')
    a = ap.parse_args()
    dd = open(a.icode, 'rb').read()
    same = edit_frames(dd, lambda top, lang: None) == dd
    print('%s: every frame written back byte for byte: %s' % (a.icode, same))
    sys.exit(0 if same else 1)
