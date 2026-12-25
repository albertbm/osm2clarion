# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and write the Clarion ICODE area-name frame.

`REFER001/ICODE001.DAT` and `REFER002/ICODE001.DAT` are uncompressed and hold two
structures this module touches:

* the ISO table at `0x1000` - a 4-byte header, then one 462-byte entry per country
  carrying the country's ISO 3166 number and seven `0x40` tier-label slots. The number
  of non-empty slots is the country's area ladder, and an ADDRE or ZCODE record's tier
  vector has to be the same length.
* the area-name tree - one record chain per language, 42 country rows and a terminator,
  each row pointing at its own child chain. Rows are reached by index, so a street's
  `(country, level1, ...)` vector walks straight down it.

Offsets and sizes inside the tree are halfwords relative to the start of that
language's own country chain, so a chain can be moved without touching anything
outside it as long as its parent's offset and size move with it.

Everything here was measured against `ADDRE002`/`ICODE001` on a factory card: 96,472
of the 99,455 chains in one language table round-trip byte for byte through
`read_list` and `pack_list`, and the remainder differ only in how many terminators
they carry (see `pack_list`).
"""
import struct
import unicodedata

ENTRY = 462            # one ISO table entry
SLOT = 0x40            # one tier label slot
NSLOT = 7
ISO_TABLE = 0x1000
TERM = 6               # a terminator record, in halfwords
NOSUB = 0x8000         # set in a row's size word when it has no child chain


class Row:
    """One area-name record: a name, a child-chain offset and that chain's size."""

    __slots__ = ('off', 'nosub', 'rlen', 'nlen', 'roff', 'cnt', 'idx', 'name', 'field')

    def __init__(self, off, nosub, rlen, nlen, roff, cnt, idx, field):
        self.off, self.nosub, self.rlen = off, nosub, rlen
        self.nlen, self.roff, self.cnt, self.idx = nlen, roff, cnt, idx
        self.field = field                  # the name field as stored, padding included
        self.name = field.rstrip(b'\0')

    def __repr__(self):
        return 'Row(%d, %r, roff=%d, cnt=%d)' % (self.idx, self.name, self.roff, self.cnt)


def read_row(d, off):
    rlen, nlen, roff, cnt, idx = struct.unpack_from('>HHIHH', d, off)
    field = bytes(d[off + 12:off + 12 + nlen * 2])
    return Row(off, rlen >> 15, rlen & 0x7fff, nlen, roff, cnt, idx, field)


def read_list(d, off):
    """Rows of the chain at `off`, stopping before the terminator(s)."""
    out = []
    while True:
        r = read_row(d, off)
        if r.nlen == 0:
            return out
        out.append(r)
        off += r.rlen * 2


def pack_row(name, roff, cnt, idx, leaf=False, width=None):
    """One record. A leaf carries offset ffffffff, size 0 and the no-sub bit.

    `width` pads the name field to that many halfwords, which is what a rename into an
    existing row needs: the field is fixed width and the row size must not change.
    """
    nm = name.encode('utf-8') if isinstance(name, str) else name
    nm += b'\0' * (-len(nm) % 2)
    if width is not None:
        assert len(nm) <= width * 2, (name, width)
        nm += b'\0' * (width * 2 - len(nm))
    if leaf:
        roff, cnt = 0xffffffff, 0
    return struct.pack('>HHIHH', (len(nm) // 2 + 6) | (NOSUB if leaf else 0),
                       len(nm) // 2, roff, cnt, idx) + nm


def pack_list(rows, parent_roff, deepest=False):
    """A whole chain plus its terminator(s). The parent's size field is `len(result)//2`.

    Every chain ends in `[6][0][ffffffff][parent chain's own offset]`; that back-link
    is exact on all 8,225 chains walked under Italy, Andorra, Monaco, San Marino and
    the Vatican. A chain of leaves that sits at the **deepest level its country's ISO
    entry declares** carries one more terminator ahead of that one, with the no-sub bit
    set and the row count in place of the link. Measured: every one of the 86,727
    fifth-level chains of a five-label country has it, 28 of the 40 second-level chains
    of a three-label country have it, and no chain above its country's deepest level
    does.
    """
    body = b''.join(rows)
    if deepest:
        body += struct.pack('>HHIHH', NOSUB | TERM, 0, 0xffffffff, 0, len(rows))
    return body + struct.pack('>HHII', TERM, 0, 0xffffffff, parent_roff)


def iso_ordinal(d, iso):
    """A country's ordinal in the ISO table, which is its row in every language's top chain."""
    for o in range(struct.unpack_from('>HH', d, ISO_TABLE)[1]):
        if struct.unpack_from('>HH', d, ISO_TABLE + 4 + o * ENTRY)[1] == iso:
            return o
    raise KeyError(iso)


def area_frames(d):
    """[(language, byte offset)] of the area-name frames, from the volume table slot 13 names."""
    a = struct.unpack_from('>I', d, 0x800 + 6 * 13)[0]
    p = (a >> 8) * 0x800 + (a & 0xff) * 0x100
    out = []
    while True:
        nxt, sa, _tot, _z, _flc, _f20, lang, kind = struct.unpack_from('>HIIIHHBB', d, p)
        if kind == 1:
            out.append((lang, (sa >> 8) * 0x800 + (sa & 0xff) * 0x100))
        if nxt == 0xffff:
            return out
        p += 26


GENRE_MANY = 250       # facilities from which the second mask has a country's bit


def genre_frames(d):
    """[(volume table offset, byte offset)] of the genre lists, one a language."""
    a = struct.unpack_from('>I', d, 0x800 + 6 * 13)[0]
    p = (a >> 8) * 0x800 + (a & 0xff) * 0x100
    out = []
    while True:
        nxt, sa, _tot, _z, _flc, _f20, _lang, kind = struct.unpack_from('>HIIIHHBB', d, p)
        if kind == 0:
            out.append((p, (sa >> 8) * 0x800 + (sa & 0xff) * 0x100))
        if nxt == 0xffff:
            return out
        p += 26


def genre_rows(d):
    """[(category, sub-category or None, offset of its two masks)] of every language's genre list.

    A row of the list (kind 0 in the volume table) ends in two 48-bit masks with a bit per
    country, the ISO table's first country highest: the countries with a facility of that
    category or brand, and those with GENRE_MANY or more. Both hold without exception for the
    33 countries of the 2017 card whose POINT files were counted (8,910 pairs of row and
    country; the counts nearest the limit are 247 and 250).

    The marks do not shorten the brand list on the screen. The 2017 QY8 Navi.exe counts and
    reads the rows by their length and code alone (0x45c2d4, 0x45c4a4), and a card with one
    brand marked still offered all 68: set_genre_brands is what takes a brand away."""
    out = []

    def chain(at):
        while True:
            r = read_row(d, at)
            if r.nlen == 0:
                return
            at += r.rlen * 2
            yield r, at - 12
    for _, base in genre_frames(d):
        for r, masks in chain(base):
            out.append((r.idx, None, masks))
            if not r.nosub and r.cnt:
                out += [(r.idx, s.idx, m) for s, m in chain(base + r.roff * 2)]
    return out


def genre_masks(d, at):
    return int.from_bytes(d[at:at + 6], 'big'), int.from_bytes(d[at + 6:at + 12], 'big')


def set_genre_countries(d, counts):
    """The file with its genre masks written for the countries of counts: {ordinal:
    {(category, sub-category): facilities}}. Every other country's bit is cleared."""
    out = bytearray(d)
    for cat, sub, at in genre_rows(d):
        some = many = 0
        for o, per in counts.items():
            n = sum(v for (c, s), v in per.items() if c == cat and sub in (None, s))
            some |= (n > 0) << (47 - o)
            many |= (n >= GENRE_MANY) << (47 - o)
        out[at:at + 12] = some.to_bytes(6, 'big') + many.to_bytes(6, 'big')
    return bytes(out)


def brand_order(name):
    """The sort key of a genre sub-list: by letter, an accented one after its plain one
    (EXEL, ÉCOMARCHÉ, FINA). Holds for all nine sub-lists of the three stock cards read."""
    plain = (unicodedata.normalize('NFD', c)[0] for c in name)
    return [(p, p != c) for p, c in zip(plain, name)]


def genre_brands(d, cat):
    """[[(name, sub-category)]] of a category, one list a language."""
    return [[(s.name.decode('utf-8'), s.idx) for r in read_list(d, base) if r.idx == cat for s in children(d, base, r)]
            for _, base in genre_frames(d)]


def set_genre_brands(d, cat, others, brands):
    """The file with category cat's sub-list cut to `others` (the row each language words for
    itself) and brands {name: sub-category}, unmarked: set_genre_countries comes after.

    Every language has the first one's order, as on stock. The list is the last of its frame,
    so nothing behind it moves; the frame ends sooner and the file keeps its size."""
    out = bytearray(d)
    order: list[int] = []
    for vol, base in genre_frames(d):
        top = read_list(d, base)
        row = next(r for r in top if r.idx == cat)
        start, end = base + row.roff * 2, base + (row.roff + row.cnt) * 2
        assert row.roff == max(r.roff for r in top if not r.nosub), 'the sub-list is not the last of its frame'
        word = next(s.name.decode('utf-8') for s in children(d, base, row) if s.idx == others)
        rows = [(word, others)] + list(brands.items())
        order = order or [code for _, code in sorted(rows, key=lambda r: brand_order(r[0]))]
        chain = b''
        for name, code in sorted(rows, key=lambda r: order.index(r[1])):
            r = pack_row(name, 0, 0, code, leaf=True)
            chain += struct.pack('>H', struct.unpack_from('>H', r)[0] + 6) + r[2:] + bytes(12)
        chain = pack_list([chain], 0)
        assert len(chain) <= end - start, 'category %d: %d brands do not fit' % (cat, len(brands))
        out[start:end] = chain + bytes(end - start - len(chain))
        struct.pack_into('>H', out, row.off + 8, len(chain) // 2)
        rows = read_list(out, base)
        longest = max(r.rlen for t in rows for r in [t] + children(out, base, t))
        struct.pack_into('>I', out, vol + 6, (row.roff + len(chain) // 2 + 1) // 2 * 2)
        struct.pack_into('>H', out, vol + 20, longest)
    return bytes(out)


def children(d, base, row):
    """The rows under one row of the frame at `base`."""
    return [] if row.nosub or not row.cnt else read_list(d, base + row.roff * 2)


def iso_entry(d, ordinal):
    """(ISO 3166 number, tier labels) for one country, from the ISO table at 0x1000."""
    o = ISO_TABLE + 4 + ordinal * ENTRY
    _stride, iso = struct.unpack_from('>HH', d, o)
    labels = []
    for s in range(NSLOT):
        t = bytes(d[o + 4 + s * SLOT:o + 4 + (s + 1) * SLOT]).split(b'\0')[0]
        if t:
            labels.append(t.decode('utf-8', 'replace'))
    return iso, labels


def pack_slot(label):
    """One tier-label slot: a '2=' prefix, the label in UTF-8, then NUL padding.

    Round-trips all 42 factory entries. The label is UTF-8 and the factory writes the
    tier's local-language word, so Hungary's JARAS is stored `4a c3 81 52 c3 81 53`.
    """
    if label is None:
        return b'\0' * SLOT
    b = b'2=' + label.encode('utf-8')
    assert len(b) <= SLOT, label
    return b + b'\0' * (SLOT - len(b))


def iso_slots(labels):
    """All seven slots for one country. Slots past `labels` are zeroed, which is how the
    factory marks a shorter ladder - Andorra fills three of the seven."""
    assert len(labels) <= NSLOT, labels
    return b''.join(pack_slot(labels[s] if s < len(labels) else None) for s in range(NSLOT))


def iso_slots_off(ordinal):
    """Where one country's seven slots start, for a byte patch."""
    return ISO_TABLE + 4 + ordinal * ENTRY + 4
