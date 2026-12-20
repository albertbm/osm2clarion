#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check that a rebuilt country's city scopes and municipality prefixes still find streets.

With --icode (the icode step's folder) the base card's ladders go through its moves.json
first: once the area tree is written anew from OSM, a factory ladder names another row."""
import argparse
import os
import struct
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import addre_io
import card_pack
import fatread
import icode_io
import point_io

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'addr'))
import icode_remap  # noqa: E402

Ladder = tuple[int, ...]
PROBES = ('FONSEENINTIE', 'EMELEUKSENKUJA', 'AAMITIE', 'MANNERHEIMINTIE')


def street_ladders(a: addre_io.Addre, depth: int) -> Iterator[Ladder]:
    read = struct.Struct('>%dH' % depth).unpack_from
    if a.fmt.refer_v5:
        data, start = a.srec_pre + a.rows, 0
    else:
        # The ladder belongs to the following street body on X08-03.
        data, start = a.d, a.srec_off - addre_io.SREC_PRE
    for i in range(a.nsrec):
        yield read(data, start + i * addre_io.SREC)


@dataclass
class Coverage:
    rows: Counter[Ladder]
    kuntas: set[Ladder]
    total: int

    @property
    def populated(self) -> set[Ladder]:
        return set(self.rows)


def coverage(ladders: Iterable[Ladder], depth: int) -> Coverage:
    rows: Counter[Ladder] = Counter()
    kuntas: set[Ladder] = set()
    total = 0
    for ladder in ladders:
        total += 1
        if 0xffff in ladder:
            ladder = ladder[:ladder.index(0xffff)]
        rows.update(ladder[:n] for n in range(1, len(ladder) + 1))
        if len(ladder) >= depth - 1:
            kuntas.add(ladder[:depth - 1])
    return Coverage(rows, kuntas, total)


@dataclass
class Comparison:
    base_empty: set[Ladder]
    image_empty: set[Ladder]
    lost_kuntas: set[Ladder]
    newly_empty: dict[Ladder, int]
    base_total: int
    row_share: float
    big_scope: int

    @property
    def lost_rows(self) -> int:
        return sum(self.newly_empty.values())

    @property
    def share(self) -> float:
        return self.lost_rows / self.base_total if self.base_total else 0.0

    @property
    def big(self) -> dict[Ladder, int]:
        return {k: n for k, n in self.newly_empty.items() if n >= self.big_scope}

    def passes(self) -> bool:
        return not self.lost_kuntas and self.share <= self.row_share and not self.big


def compare(base: Coverage, image: Coverage, base_scopes: set[Ladder], image_scopes: set[Ladder],
            row_share: float, big_scope: int) -> Comparison:
    base_empty = base_scopes - base.populated
    image_empty = (base_scopes | image_scopes) - image.populated
    scopes = base_scopes | image_scopes
    parents = {k[:n] for k in scopes for n in range(1, len(k))}
    newly = {k: base.rows[k] for k in image_empty - base_empty - parents}
    return Comparison(base_empty, image_empty, base.kuntas - image.kuntas, newly, base.total,
                      row_share, big_scope)


def probe_ladders(a: addre_io.Addre, ladders: list[Ladder]) -> dict[str, Counter[Ladder]]:
    probes: dict[str, Counter[Ladder]] = {}
    for name in PROBES:
        result: Counter[Ladder] = Counter()
        probe_key = b''.join(c.encode().ljust(a.kw, b'\0') for c in name)
        for key, first, count in a.keys:
            if not probe_key.startswith(key):
                continue
            matched = False
            for i in range(first, first + count):
                _, flags, _, _, name_idx = struct.unpack_from('>HHHHI', a.srec(i))
                if flags & 0x4000:
                    continue
                if not (flags & 0x8000):
                    street = addre_io.parse_name_record(a.names[name_idx], a.fmt)['name']
                    matched = bool(street and addre_io.fold_key(street).upper() == name)
                if matched:
                    result[ladders[i]] += 1
        probes[name] = result
    return probes


def read_refer(card: fatread.Fat32, name: str) -> bytes:
    path = '/REFER001/' + name
    try:
        return card.read(path)
    except FileNotFoundError:
        return card_pack.unwrap(card.read(path + '.cmp'), card.read(path + '.ind'))


def settlement_scopes(ic: bytes, ordinal: int, depth: int) -> set[Ladder]:
    _, base = icode_io.area_frames(ic)[0]
    root = icode_io.read_list(ic, base)[ordinal]

    def walk(row: icode_io.Row, path: Ladder) -> Iterator[Ladder]:
        if len(path) == depth:
            yield path
        else:
            for child in icode_io.children(ic, base, row):
                yield from walk(child, path + (child.idx,))

    return set(walk(root, (ordinal,)))


def child_counts(ic: bytes, ordinal: int, depth: int) -> dict[Ladder, int]:
    """{ladder: rows under it} for the country's tree in ICODE."""
    _, base = icode_io.area_frames(ic)[0]
    out: dict[Ladder, int] = {}

    def walk(row: icode_io.Row, path: Ladder):
        kids = icode_io.children(ic, base, row) if len(path) < depth else []
        out[path] = len(kids)
        for child in kids:
            walk(child, path + (child.idx,))

    walk(icode_io.read_list(ic, base)[ordinal], (ordinal,))
    return out


def tree_counts(remap) -> dict[Ladder, int]:
    """{ladder: rows under it} for the tree the icode step wrote."""
    out: Counter[Ladder] = Counter()
    for lad, _name, _at in remap.tree or ():
        out[lad[:-1]] += 1
    return out


def remap_ladder(remap, ladder: Ladder, old_counts=None, new_counts=None) -> Ladder:
    """The ladder in the new tree, its 0xffff tail kept as it was. A street of a municipality
    as a whole has the row count of its parent as its last index (the list's nameless entry,
    one past its rows: 209,008 of the 1,476,259 Polish street rows of the EU 2011 card); it
    keeps that meaning in the new tree, past the new parent's rows."""
    n = ladder.index(0xffff) if 0xffff in ladder else len(ladder)
    lad, tail = ladder[:n], ladder[n:]
    if old_counts is not None and new_counts is not None and len(lad) >= 2 and old_counts.get(lad[:-1]) == lad[-1]:
        parent = tuple(remap(lad[:-1]))
        return parent + (new_counts.get(parent, 0),) + tail
    return tuple(remap(lad)) + tail


def read_image(path: str, iso: int, remap=None):
    with fatread.Fat32(path) as card:
        ic = read_refer(card, 'ICODE001.DAT')
        ordinal = icode_io.iso_ordinal(ic, iso)
        _, labels = icode_io.iso_entry(ic, ordinal)
        depth = len(labels)
        a = addre_io.Addre(read_refer(card, 'ADDRE%03d.DAT' % (ordinal + 1)))
        if a.area != ordinal or a.ntier + 2 != depth or not 2 <= depth <= 5:
            raise ValueError('%s has an unexpected ADDRE area or tier count for ISO %d' % (path, iso))
        try:
            point = read_refer(card, 'POINT%03d.DAT' % (ordinal + 1))
        except FileNotFoundError:
            scopes = set()
        else:
            scopes = point_io.adm_scopes(point)
        if not scopes:
            scopes = settlement_scopes(ic, ordinal, depth)
    if not scopes:
        raise ValueError('%s has no city scopes for ISO %d' % (path, iso))
    ladders = list(street_ladders(a, depth))
    if remap:
        old, new = child_counts(ic, ordinal, depth), tree_counts(remap)
        ladders = [remap_ladder(remap, k, old, new) for k in ladders]
        scopes = {remap_ladder(remap, k, old, new) for k in scopes}
    return ordinal, labels, scopes, coverage(ladders, depth), probe_ladders(a, ladders)


def dotted(ladder: Ladder) -> str:
    return '.'.join(map(str, ladder))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('image')
    ap.add_argument('--base', required=True)
    ap.add_argument('--iso', type=int, required=True)
    ap.add_argument('--row-share', type=float, default=0.01,
                    help='most base street rows allowed in newly empty scopes, as a share of all base rows (default 0.01)')
    ap.add_argument('--big-scope', type=int, default=100,
                    help='fail if any newly empty scope held at least this many base rows (default 100)')
    ap.add_argument('--icode', help="the icode step's folder: send the base card's ladders through its moves.json")
    args = ap.parse_args()
    if not 0 <= args.row_share <= 1:
        ap.error('--row-share must be between 0 and 1')
    if args.big_scope < 1:
        ap.error('--big-scope must be at least 1')
    try:
        remap = icode_remap.Remap.load(args.icode)
        ordinal, labels, base_scopes, base, base_probes = read_image(args.base, args.iso, remap)
        new_ordinal, new_labels, scopes, image, probes = read_image(args.image, args.iso)
        if (ordinal, labels) != (new_ordinal, new_labels):
            raise ValueError('country ordinal or tier labels changed for ISO %d' % args.iso)
    except (KeyError, FileNotFoundError, ValueError) as exc:
        raise SystemExit('address scope check failed: %s' % exc) from None
    diff = compare(base, image, base_scopes, scopes, args.row_share, args.big_scope)
    print('ISO %d (ordinal %d), %d address tiers' % (args.iso, ordinal, len(labels)))
    for path, scope_count, empty, sample in (
        (args.base, len(base_scopes), diff.base_empty, base_probes),
        (args.image, len(base_scopes | scopes), diff.image_empty, probes),
    ):
        print('%s: %d of %d city scopes have no street rows' % (path, len(empty), scope_count))
        for name, counts in sample.items():
            print('  %s: %s' % (name, ', '.join('%s (%d rows)' % (dotted(k), n)
                                               for k, n in sorted(counts.items())) or 'no rows'))
    print('%d newly empty scopes, holding %d of %d base street rows (%.2f%%, allowed %.2f%%), %d lost kunta prefixes'
          % (len(diff.newly_empty), diff.lost_rows, diff.base_total, 100 * diff.share,
             100 * diff.row_share, len(diff.lost_kuntas)))
    if diff.lost_kuntas:
        print('  lost: %s' % ', '.join(map(dotted, sorted(diff.lost_kuntas))))
    for k, n in sorted(diff.newly_empty.items(), key=lambda kv: (-kv[1], kv[0]))[:5]:
        print('  largest newly empty: %s (%d base rows)%s' % (dotted(k), n, ' [big]' if n >= diff.big_scope else ''))
    print('PASS' if diff.passes() else 'FAIL')
    return 0 if diff.passes() else 1


if __name__ == '__main__':
    raise SystemExit(main())
