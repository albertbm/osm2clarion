#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check section-2 road records against what their own bodies say the header must hold.

    ./rd_check.py [--country 352] [--card IMAGE] TILE...
    --graph [SHAPES.json ...]   connected pieces of the level-1 graph, and unanswered edges

Words 2-5 are zero; unit 0 (word 27, or 28 across a border) holds u32 nodes, u32 link
ends, then eleven (nodes, link ends) pairs at u4..u25, one per class group (slot), from
the per-node class and entry counts (parcel-edge entries excluded). A node's class is
the lowest of its link classes; an entry's high byte is the far node's class. One-way
(oneway_links): w5 0x4000/0x8000 sit at opposite link ends, 0xc000 both means closed
both ways. link_pairing ties a record to its parcel's shapes: per class the shape link
ids are 1..n, and a link's two section-2 entries sit at its drawn first and last point,
0x2000 on the id word at the last.
"""
import collections, os, struct, sys
from dataclasses import dataclass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_rd, fa_encode
from tile_scan import TileScan


@dataclass
class Counts:
    oneway: int = 0
    no_entry: int = 0
    beside: int = 0
    barred: int = 0

    def clear(self):
        self.oneway = self.no_entry = self.beside = self.barred = 0


@dataclass
class Piece:
    links: set[tuple[int, ...]]
    nodes: int = 0


@dataclass
class Pairing:
    flag_off: int = 0


# counts of the last oneway_links, the last check and the last link_pairing call
oneway_counts = Counts()
check_counts = Counts()
pairing_counts = Pairing()


def slot(cls):
    """Pair index in u4..u25 for a node class: 0-2 at u6, 3-7 at u8, 8 at u10, 9 at u12, 10 and up (ferries) at u24."""
    return 1 if cls <= 2 else 2 if cls <= 7 else 3 if cls == 8 else 4 if cls == 9 else 10

SLOTS = 11


def real_entries(node: clarion_rd.Node) -> list[clarion_rd.Entry]:
    return [e for e in node['entries'] if not e['cls'] & 0x8000]


def expected(rec: clarion_rd.RdRecord) -> tuple[int, int, list[tuple[int, int]]]:
    """(nodes, link ends, [(nodes, link ends)] * 11) as the body of a parsed record implies."""
    pairs = [[0, 0] for _ in range(SLOTS)]
    for nd in rec['nodes']:
        ents = real_entries(nd)
        if not ents: continue
        g = slot(nd['ncls'])
        pairs[g][0] += 1; pairs[g][1] += len(ents)
    return sum(p[0] for p in pairs), sum(p[1] for p in pairs), [(p[0], p[1]) for p in pairs]


NO_ENTRY = 0xf0ff      # regulation word: prohibited from every entry at the node


def oneway_links(rec: clarion_rd.RdRecord) -> tuple[list[tuple[int, int, int]], list[str]]:
    """([(from node, to node, link id)] for one-way links, [problems]) of a parsed record.
    Sets oneway_counts.no_entry/beside/barred for the regulation records around them."""
    ends: dict[tuple[int, int, int, int], list[tuple[int, int]]] = {}; out: list[tuple[int, int, int]] = []; bad: list[str] = []
    oneway_counts.clear()
    for i, nd in enumerate(rec['nodes']):
        ents = nd['entries']
        leaving = [k << 12 | 0xff for k, e in enumerate(ents) if not e['cls'] & 0x8000 and e['w5'] & 0xc000 == 0x4000]
        for k, e in enumerate(ents):
            if e['cls'] & 0x8000:
                if e['w5'] & 0xc000: bad.append('node %d edge entry with one-way bits %04x' % (i, e['w5']))
                continue
            if e['other'] & 0x4000: continue
            regs = [x & 0xf0ff for x in e['extra'][:clarion_rd.reg_count(e['w5'])]]   # X08-02 sets bits 8-11
            if e['w5'] & 0xc000 == 0x8000:
                if NO_ENTRY in regs: oneway_counts.no_entry += 1
            elif leaving:
                oneway_counts.beside += 1
                if set(leaving) <= set(regs): oneway_counts.barred += 1
            ends.setdefault((e['cls'] & 0xf, e['id'] & 0x1fff, min(i, e['other']), max(i, e['other'])), []).append((i, e['w5'] & 0xc000))
    for (_, lid, _, _), l in ends.items():
        if len(l) != 2: continue
        (i, a), (j, b) = l
        if (a, b) == (0x4000, 0x8000): out.append((i, j, lid))
        elif (a, b) == (0x8000, 0x4000): out.append((j, i, lid))
        elif a != b: bad.append('link %d ends carry %04x and %04x' % (lid, a, b))
    return out, bad


END_FLAG = 0x2000


def link_pairing(shapes, rec: clarion_rd.RdRecord, strict_flag=True):
    """(links paired, [problems]) between a parcel's shapes and its section-2 record: per
    class the shape link ids must be 1..n, and each link's two entries must sit at its drawn
    first and last point with END_FLAG on the last only (counted, not failed, when not strict_flag)."""
    bad = []; per = collections.defaultdict(list); pairing_counts.flag_off = 0
    for sh in shapes:
        per[sh['cls']] += sh['links']
    for cls, ids in sorted(per.items()):
        if sorted(i & 0x1fff for i in ids) != list(range(1, len(ids) + 1)):
            bad.append('class %d: %d links with ids %s, want 1..%d' % (cls, len(ids), sorted(i & 0x1fff for i in ids)[:8], len(ids)))
    ends = collections.defaultdict(list)
    for nd in rec['nodes']:
        for e in nd['entries']:
            if e['cls'] & 0x8000: continue
            ends[(e['cls'] & 0xf, e['id'] & 0x1fff)].append(((nd['x'], nd['y']), bool(e['id'] & END_FLAG)))
    n = 0
    for sh in shapes:
        for lid, (first, last) in zip(sh['links'], sh['ends']):
            key = (sh['cls'], lid & 0x1fff); en = ends.get(key, [])
            if len(en) != 2:
                bad.append('link %d/%d: %d section-2 entries, want 2' % (key + (len(en),))); continue
            at = dict(en)
            if set(at) != {first, last}:
                bad.append('link %d/%d: drawn %s..%s, entries at %s' % (key + (first, last, sorted(at)))); continue
            if at[last] is not True or at[first] is not False:
                pairing_counts.flag_off += 1
                if strict_flag:
                    bad.append('link %d/%d: end flag at %s, drawn last point is %s' % (key + ([p for p, f in en if f], last)))
            n += 1
    return n, bad


def part_a(plain, level):
    """The graph part of a record: level 1 is one zlib stream, level 2 ships part a raw then part b."""
    if level == 1: return plain
    units = [struct.unpack_from('>II', plain, 12 + 8 * i) for i in range(5)]
    return plain[:2 * max(o + n for o, n in units if o != 0xffffffff)]


def check(plain: bytes, level=1, country=None):
    """(header problems, body problems) for one inflated record, both empty when it passes."""
    check_counts.clear()
    pa = part_a(plain, level)
    w = struct.unpack('>%dH' % (len(pa) // 2), pa[:len(pa) // 2 * 2])
    hp, bp = [], []
    if w[2:6] != (0, 0, 0, 0): hp.append('words 2-5 %r, want zero' % (w[2:6],))
    rec = clarion_rd.parse_record(pa)
    if 'nnodes' not in rec: return hp + ['no unit 0'], bp
    if country is not None and list(rec['countries']) != [country]:
        hp.append('countries %r, want [%d]' % (list(rec['countries']), country))
    ends = [o + n for o, n in rec['pairs'] if o != 0xffffffff]
    if not 27 <= rec['pairs'][0][0] <= 30 or max(ends) != len(w):
        hp.append('unit 0 at %r, units end at %d of %d words' % (rec['pairs'][0], max(ends), len(w)))
    if rec.get('error') or rec['consumed'] != rec['unit_len']:
        return hp, ['body does not parse: %s' % (rec.get('error') or 'stops at %d of %d' % (rec['consumed'], rec['unit_len']))]
    u = rec['units'][0]
    nn, nl, pairs = expected(rec)
    if (rec['nnodes'], rec['nlinks']) != (nn, nl):
        hp.append('totals (%d, %d), body gives (%d, %d)' % (rec['nnodes'], rec['nlinks'], nn, nl))
    if rec['classes'] != pairs:
        hp.append('pairs %s, body gives %s' % (fmt(rec['classes']), fmt(pairs)))
    nodes = rec['nodes']
    for i, nd in enumerate(nodes):
        ents = real_entries(nd)
        if not ents: continue
        low = min(e['cls'] & 0xf for e in ents)
        if nd['ncls'] != low: bp.append('node %d class %d, its links say %d' % (i, nd['ncls'], low))
        for e in ents:
            if e['other'] & 0x4000: continue      # a node in another record, seen on factory cards
            if e['other'] >= len(nodes): bp.append('node %d entry points at node %d of %d' % (i, e['other'], len(nodes))); continue
            far = nodes[e['other']]['ncls']
            if (e['cls'] >> 8) & 0xf != far:
                bp.append('node %d entry class %04x, far node class %d' % (i, e['cls'], far))
    ow, bad = oneway_links(rec)
    check_counts.oneway = len(ow)
    check_counts.no_entry, check_counts.beside, check_counts.barred = oneway_counts.no_entry, oneway_counts.beside, oneway_counts.barred
    return hp, bp + bad


SIDE = {0x8000: (1, 0), 0xa000: (0, 1), 0xc000: (-1, 0), 0xe000: (0, -1)}   # top, right, bottom, left


def rowcol(level, w0, w1):
    """Absolute parcel (row, col) from a level-1 or level-2 parcel code (clarion_bg.parcel_code)."""
    if level == 1:
        return (((w0 >> 8) & 0x7f) << 6 | ((w0 >> 4) & 0xf) << 2 | (w0 & 3),
                (w1 >> 8) << 6 | ((w1 >> 4) & 0xf) << 2 | (w1 & 3))
    return ((w0 >> 8) & 0x7f) << 4 | (w0 >> 4) & 0xf, (w1 >> 8) << 4 | (w1 >> 4) & 0xf


def components(tiles, level=1):
    """Connected pieces of one level's road graph over whole tiles (paths or bytes)."""
    def plains():
        for tile in tiles:
            with TileScan(tile) as t:
                for r in t.records(section=2, level=level):
                    yield r.plain()
    return pieces(plains(), level)


def pieces(plains, level=1):
    """[(set of (row, col, link id), node count)], joined across parcel edges, largest first."""
    parent = {}
    def find(a):
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]; a = parent[a]
        return a
    def union(a, b): parent[find(a)] = find(b)
    links = {}
    for plain in plains:
        rec = clarion_rd.parse_record(part_a(plain, level))
        if 'nnodes' not in rec: continue
        rc = rowcol(level, *rec['code'])
        for i, nd in enumerate(rec['nodes']):
            me = rc + (i,)
            find(me)
            for e in nd['entries']:
                if e['cls'] & 0x8000:
                    dr, dc = SIDE[e['cls'] & 0xe000]
                    union(me, (rc[0] + dr, rc[1] + dc, e['other'] & 0x3fff))
                else:
                    links.setdefault(rc + (e['cls'] & 0xf, e['id'] & 0x1fff), me)
                    if not e['other'] & 0x4000: union(me, rc + (e['other'],))
    groups = collections.defaultdict(lambda: Piece(set()))
    for n in list(parent):
        groups[find(n)].nodes += 1
    for lk, n in links.items(): groups[find(n)].links.add(lk)
    return sorted(((g.links, g.nodes) for g in groups.values()), key=lambda c: -c[1])

OPPOSITE = {0x8000: 0xc000, 0xc000: 0x8000, 0xa000: 0xe000, 0xe000: 0xa000}


def edge_joins(plains, level=1):
    """(edge entries read, [unanswered]) over a set of inflated records: each edge entry's
    far node must answer back on the opposite side. Each miss is (row, col, node, side, far node, why)."""
    edges, parcels = {}, set()
    for plain in plains:
        rec = clarion_rd.parse_record(part_a(plain, level))
        if 'nnodes' not in rec: continue
        rc = rowcol(level, *rec['code']); parcels.add(rc)
        for i, nd in enumerate(rec['nodes']):
            edges[rc + (i,)] = [(e['cls'] & 0xe000, e['other'] & 0x3fff) for e in nd['entries'] if e['cls'] & 0x8000]
    bad, n = [], 0
    for (r, c, i), ents in edges.items():
        for side, j in ents:
            n += 1
            dr, dc = SIDE[side]
            far = edges.get((r + dr, c + dc, j))
            if (r + dr, c + dc) not in parcels:
                bad.append((r, c, i, side, j, 'neighbour parcel not read'))
            elif far is None:
                bad.append((r, c, i, side, j, 'no such node across the edge'))
            elif (OPPOSITE[side], i) not in far:
                bad.append((r, c, i, side, j, 'far node does not answer: %s' % far))
    return n, bad


def fmt(pairs):
    return ' '.join('u%d:%d/%d' % (4 + 2 * i, n, l) for i, (n, l) in enumerate(pairs) if n or l) or 'empty'


def shape_records(t, level=1):
    """{parcel code: Rec} of a tile's 0x00fa records at one level (section 1, even slots)."""
    out = {}
    for r in t.records(section=1, level=level, even_only=True):
        try: pl = r.plain()
        except Exception: continue
        if len(pl) >= 44 and struct.unpack_from('>H', pl, 4)[0] == 0x00fa:
            out[struct.unpack_from('>HH', pl, 0)] = r
    return out


def check_tile(tile, country=None):
    """Tally one tile (path or bytes): {(level, part, ok): n}, countries seen, up to 20 failing examples."""
    tally, countries, bad = collections.Counter(), collections.Counter(), []
    with TileScan(tile) as t:
        for sid, lev, doff, _ in t._dirs(2):
            kind = struct.unpack_from('>H', t.m, doff)[0]
            assert kind == 0x1046, 'section-2 directory kind %#x; only 0x1046 is walked right' % kind
        shapes = {lev: shape_records(t, lev) for lev in (1, 2)}
        for r in t.records(section=2):
            plain = r.plain()
            hp, bp = check(plain, r.level, country)
            off = struct.unpack_from('>I', plain, 12)[0]
            countries[(r.level, struct.unpack_from('>%dH' % (off - 26), plain, 52))] += 1
            tally[(r.level, 'header', not hp)] += 1
            tally[(r.level, 'body', not bp)] += 1
            tally[(r.level, 'one-way links', True)] += check_counts.oneway
            tally[(r.level, 'one-way no-entry records', True)] += check_counts.no_entry
            tally[(r.level, 'entries beside a leaving one-way', True)] += check_counts.beside
            tally[(r.level, 'of them barred from it', True)] += check_counts.barred
            if not bp: tally[(r.level, 'header where the body is sound', not hp)] += 1
            pp = []
            sr = shapes.get(r.level, {}).get(struct.unpack_from('>HH', plain, 0)) if not bp else None
            if sr is not None:
                _, _, sh = fa_encode.parse_record(sr.plain(), r.level)
                if sh and all(x['ok'] for x in sh):
                    n, pp = link_pairing(sh, clarion_rd.parse_record(part_a(plain, r.level)), r.level == 1)
                    tally[(r.level, 'pairing', not pp)] += 1
                    tally[(r.level, 'links paired', True)] += n
                    tally[(r.level, 'end flag off', True)] += pairing_counts.flag_off
                else:
                    tally[(r.level, 'pairing skipped, a shape does not parse', True)] += 1
            if (hp or bp or pp) and len(bad) < 20: bad.append((r.level, r.slot, r.k, hp[:3], bp[:3] + pp[:3]))
    return tally, countries, bad


# a record that fails these cannot be vouched for; dense factory cities have a few (0.1%)
PARTS = ('header', 'body', 'header where the body is sound', 'pairing')


def main(argv):
    country = None; card = None; verbose = '-v' in argv
    if verbose: argv.remove('-v')
    if '--country' in argv:
        i = argv.index('--country'); country = int(argv[i + 1]); del argv[i:i + 2]
    if '--card' in argv:
        i = argv.index('--card'); card = argv[i + 1]; del argv[i:i + 2]
    shapes = []
    if '--graph' in argv:
        i = argv.index('--graph'); del argv[i]
        while i < len(argv) and argv[i].endswith('.json'): shapes.append(argv.pop(i))
        graph = True
    else:
        graph = False
    if not argv: raise SystemExit(__doc__)
    total = collections.Counter(); failed = False
    F = None
    if card:
        import fatread
        F = fatread.Fat32(card)
    for name in argv:
        tile = F.read(name if name.startswith('/') else '/MAPAL001/' + name) if F else name
        tally, countries, bad = check_tile(tile, country)
        total.update(tally)
        line = []
        for lev in (1, 2):
            for part in PARTS:
                ok, no = tally[(lev, part, True)], tally[(lev, part, False)]
                if ok or no: line.append('L%d %s %d/%d' % (lev, part, ok, ok + no))
            if tally[(lev, 'one-way links', True)]:
                line.append('L%d one-way links %d (no-entry on %d, barred %d/%d)' % (
                    lev, tally[(lev, 'one-way links', True)], tally[(lev, 'one-way no-entry records', True)],
                    tally[(lev, 'of them barred from it', True)], tally[(lev, 'entries beside a leaving one-way', True)]))
            if tally[(lev, 'links paired', True)]: line.append('L%d links paired %d' % (lev, tally[(lev, 'links paired', True)]))
            if tally[(lev, 'end flag off', True)]: line.append('L%d end flag off %d' % (lev, tally[(lev, 'end flag off', True)]))
            if tally[(lev, 'pairing skipped, a shape does not parse', True)]:
                line.append('L%d pairing skipped %d' % (lev, tally[(lev, 'pairing skipped, a shape does not parse', True)]))
        cs = ' '.join('L%d:%s x%d' % (l, '+'.join(map(str, c)), n) for (l, c), n in sorted(countries.items()))
        print('%s  %s  country %s' % (os.path.basename(name), ', '.join(line) or 'no records', cs))
        for b in bad if verbose else bad[:3]:
            print('   level %d slot %d col %d: %s %s' % b)
        failed |= any(not ok for (_, _, ok), n in tally.items() if n)
    if len(argv) > 1:
        print('all: ' + ', '.join('L%d %s %d/%d' % (lev, part, total[(lev, part, True)],
                                                     total[(lev, part, True)] + total[(lev, part, False)])
                                    for lev in (1, 2) for part in PARTS
                                    if total[(lev, part, True)] + total[(lev, part, False)]))
    if graph:
        import json
        names = {}
        for path in shapes:
            for R in json.load(open(path))['records']:
                at = rowcol(1, *R['code'])
                for S in R['shapes']:
                    for l in S['links']: names[at + (S.get('cls'), l['id'])] = S['name']
        tiles = [F.read(n if n.startswith('/') else '/MAPAL001/' + n) if F else n for n in argv]
        for k, (lks, nn) in enumerate(components(tiles)):
            named = collections.Counter(names.get(l, '?') or 'unnamed' for l in lks) if names else None
            print('piece %d: %d nodes, %d links%s' % (k, nn, len(lks), (': ' + ', '.join(
                '%s %d' % (n, c) for n, c in named.most_common())) if named else ''))
        for lev in (1, 2):
            def plains():
                for tile in tiles:
                    with TileScan(tile) as t:
                        for r in t.records(section=2, level=lev): yield r.plain()
            n, bad = edge_joins(plains(), lev)
            out = sum(b[5] == 'neighbour parcel not read' for b in bad)
            print('level %d edge entries %d, unanswered %d (%d into parcels not read)' % (lev, n, len(bad), out))
            for b in bad[:5] if not verbose else bad:
                print('   row %d col %d node %d side %#x far node %d: %s' % b)
            failed |= len(bad) > out
    if F: F.close()
    return 1 if failed else 0


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    sys.exit(main(sys.argv[1:]))
