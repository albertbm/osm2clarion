#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check that a rebuilt country's city scopes and municipality prefixes still find streets."""
import argparse
import struct
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import addre_io
import card_pack
import fatread
import icode_io
import point_io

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
    populated: set[Ladder]
    kuntas: set[Ladder]


def coverage(ladders: Iterable[Ladder], depth: int) -> Coverage:
    populated, kuntas = set(), set()
    for ladder in set(ladders):
        if 0xffff in ladder:
            ladder = ladder[:ladder.index(0xffff)]
        populated.update(ladder[:n] for n in range(1, len(ladder) + 1))
        if len(ladder) >= depth - 1:
            kuntas.add(ladder[:depth - 1])
    return Coverage(populated, kuntas)


@dataclass
class Comparison:
    base_empty: set[Ladder]
    image_empty: set[Ladder]
    lost_kuntas: set[Ladder]
    allowed: float

    def passes(self) -> bool:
        return not self.lost_kuntas and len(self.image_empty) - len(self.base_empty) <= self.allowed


def compare(base: Coverage, image: Coverage, base_scopes: set[Ladder], image_scopes: set[Ladder],
            tolerance: float) -> Comparison:
    return Comparison(base_scopes - base.populated, (base_scopes | image_scopes) - image.populated,
                      base.kuntas - image.kuntas, tolerance * len(base_scopes))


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


def read_image(path: str, iso: int):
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
    return ordinal, labels, scopes, coverage(ladders, depth), probe_ladders(a, ladders)


def dotted(ladder: Ladder) -> str:
    return '.'.join(map(str, ladder))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('image')
    ap.add_argument('--base', required=True)
    ap.add_argument('--iso', type=int, required=True)
    ap.add_argument('--tolerance', type=float, default=0.05,
                    help='allowed increase in empty scopes as a fraction of the base scope count (default 0.05)')
    args = ap.parse_args()
    if not 0 <= args.tolerance <= 1:
        ap.error('--tolerance must be between 0 and 1')
    try:
        ordinal, labels, base_scopes, base, base_probes = read_image(args.base, args.iso)
        new_ordinal, new_labels, scopes, image, probes = read_image(args.image, args.iso)
        if (ordinal, labels) != (new_ordinal, new_labels):
            raise ValueError('country ordinal or tier labels changed for ISO %d' % args.iso)
    except (KeyError, FileNotFoundError, ValueError) as exc:
        raise SystemExit('address scope check failed: %s' % exc) from None
    diff = compare(base, image, base_scopes, scopes, args.tolerance)
    print('ISO %d (ordinal %d), %d address tiers' % (args.iso, ordinal, len(labels)))
    for path, scope_count, empty, sample in (
        (args.base, len(base_scopes), diff.base_empty, base_probes),
        (args.image, len(base_scopes | scopes), diff.image_empty, probes),
    ):
        print('%s: %d of %d city scopes have no street rows' % (path, len(empty), scope_count))
        for name, counts in sample.items():
            print('  %s: %s' % (name, ', '.join('%s (%d rows)' % (dotted(k), n)
                                               for k, n in sorted(counts.items())) or 'no rows'))
    print('%d newly empty scopes, %d net increase (allowed %.2f), %d lost kunta prefixes'
          % (len(diff.image_empty - diff.base_empty), len(diff.image_empty) - len(diff.base_empty),
             diff.allowed, len(diff.lost_kuntas)))
    if diff.lost_kuntas:
        print('  lost: %s' % ', '.join(map(dotted, sorted(diff.lost_kuntas))))
    print('PASS' if diff.passes() else 'FAIL')
    return 0 if diff.passes() else 1


if __name__ == '__main__':
    raise SystemExit(main())
