#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the offsets that tie a parcel's section-4 record to its 0x00fa road record.

A wrong one hangs guidance in the car, so every link is walked both ways: ring keys land on
a node record at the same x,y and come back round; each G names a sub-record whose node
key names that node back; each (flag, ref) names the node record next along the approach
link string; an entry's dir counts the ring steps from the sub-record's node to the in
link's and names the side its far node lies on; a group header names the side the out link
leaves on; sub-records come in key order with a contiguous chain and a text block the
header agrees with. A lane list is checked by lane_problems. On our tiles every sign must
also come back out of read_sign and every lane exit out of read_lanes, ports of the unit's
readers. Works on our tiles and on factory ones (mmap walk, no read_tile).

    sec4_check.py tile.DAT [--sidecar side.json] [-v] [--factory]

--factory relaxes the one check factory data does not meet, that every occurrence of an
x,y is on one ring; it keeps a flyover's two nodes apart.
"""
import os, struct, sys, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format, fa_encode, sec4_write
from tile_scan import TileScan


def read_sign(road, sec4, in_node, in_dir, out_node, out_dir):
    """The unit's signpost reader (Navi.exe 0x53a484): (status, text, in-link words).
    road: words of the 0x00fa record from its geometry unit on; sec4: words of the section-4
    record. Nodes are word offsets into road; in_dir and out_dir are 0 for travel in storage
    order, 1 against it. Status 4 is no sign, 1 a bad node. It stops at the first entry that fits, and
    reads a group's count from two bits and at most 50 list words, as the unit does."""
    if road[out_node] & 0x1800 == 0x1800: return 1, None, None
    y = road[out_node + 1]
    if not y & 0x1000: return 4, None, None
    L = road[out_node + 3 + (y >> 13 & 1)]
    if sec4[L + 6] == 0xffff: return 4, None, None
    hops, cur = 0, out_node
    if in_node != out_node:
        for hops in range(1, 17):
            cur = road[cur + 2 + (road[cur + 1] >> 13 & 1)]
            if cur in (in_node, 0xffff): break
    xf = road[in_node] & 0x1800
    if xf == 0x1800: return 1, None, None
    side = 1 if xf == 0x0800 else 2 if xf == 0x1000 else 2 - in_dir
    p = L + sec4[L + 6]
    for _ in range(sec4[L + 7]):
        fits = (sec4[p] >> 12 & 3) in (2 - (out_dir == 0), 3); count = sec4[p] & 3; p += 2
        for _ in range(count):
            n, size = min(sec4[p + 1] & 0xff, 50), min(sec4[p] & 0xff, 127)
            q = p + (6 if sec4[p] & 0x2000 else 3)
            p = q + n
            if fits and size and sec4[q] >> 12 == hops and sec4[q] >> 10 & 3 == side:
                t = sec4[6] + sec4[p]
                raw = struct.pack('>%dH' % ((size + 1) // 2), *sec4[t:t + (size + 1) // 2])[:size]
                return 0, raw[:-1] if size > 1 and raw.endswith(b'\0') else raw, sec4[q:q + n]
            p += 1
    return 0, None, None

def ext_word(sec4, L):
    """Where the unit looks for a sub-record's extended-record word (Navi.exe 0x5388c0), or
    None: after the key, past the signpost groups if it has any. The forms we write only."""
    if sec4[L + 12] & 0xc000 != 0x4000: return None
    if any(sec4[L + i] != 0xffff and sec4[L + i + 1] for i in (2, 4, 8, 10)): return None
    p = L + 16
    if sec4[L + 6] != 0xffff and sec4[L + 7]:
        p = L + sec4[L + 6]
        for _ in range(sec4[L + 7]):
            n = sec4[p] & 7; p += 2
            for _ in range(n): p += (6 if sec4[p] & 0x2000 else 3) + (sec4[p + 1] & 0xff) + 1
    return p + 1


def read_lanes(road, sec4, in_node, in_dir, out_node, out_dir):
    """The unit's lane reader (Navi.exe 0x53b81c and 0x53b440): (status, [(lanes, masks,
    route)]), one per entry that fits the in link; masks are those of the exits it keeps and
    route indexes the one the out link takes, or is None. Arguments and status as read_sign.
    The arrows the unit then works out from the road shapes are not ported."""
    xf = road[in_node] & 0x1800
    if xf == 0x1800: return 1, []
    end = 2 if xf == 0x0800 else 1 if xf == 0x1000 else 1 + in_dir
    y = road[in_node + 1]
    if not y & 0x1000: return 4, []
    at = ext_word(sec4, road[in_node + 3 + (y >> 13 & 1)])
    if at is None: return 4, []
    E = sec4[at]
    if sec4[E + 8] == 0xffff or not sec4[E + 9]: return 4, []
    out = []; status = 0; q = E + sec4[E + 8]
    for _ in range(sec4[E + 9]):
        if sec4[q + 1] >> 14 != 3 - end:
            masks = []; route = None; p = q + 10
            for _ in range(sec4[q + 9]):
                a, mask = sec4[p], sec4[p + 1]
                nxt = p + 4 + 2 * min(sec4[p + 2] >> 8, 8) + {1: 2, 2: 3, 3: 5}.get(a >> 9 & 7, 0)
                if mask and a >> 12:
                    node = in_node
                    for _ in range(a >> 5 & 15):
                        node = road[node + 2 + (road[node + 1] >> 13 & 1)]
                        if node == in_node: break
                    side = a >> 3 & 3
                    if side not in (1, 2): return 1, out
                    if side == out_dir + 1 and node == out_node: route = len(masks)
                    masks.append(mask)
                    if len(masks) == 16: break
                p = nxt
            status = 0 if masks else 4
            out.append((sec4[q + 2] >> 12, masks, route))
        if sec4[q] == 0xffff: break
        q = E + sec4[q]
    return status, out


def key_base(plain):
    """Node keys and refs count record words from the geometry unit, 2 * w7 (22 in every record we write)."""
    return 2 * struct.unpack_from('>H', plain, 14)[0]


def on_edge(pt):
    return pt[1] in (0, 2047) or pt[2] in (0, 2047)


def nodes_of(strings):
    """{x-word offset: (string index, point index)} for every node record."""
    out = {}
    for si, s in enumerate(strings):
        for k, pt in enumerate(s['pts']):
            if pt[5] is not None: out[pt[0]] = (si, k)
    return out


def ring_problems(strings, nodes, base, strict=True):
    """Identical-node rings: every key lands on a node record with the same x,y; following
    keys returns to the start within 10 hops; and (strict) every occurrence of a point is on
    its ring. A parcel-edge node may point out of the record: the factory links it into the
    neighbouring record, we write ffff. strict is for our records, where one x,y is one node;
    the factory keeps a flyover's two nodes at one x,y on separate rings."""
    bad = []
    by_xy = {}
    for off, (si, k) in nodes.items():
        by_xy.setdefault(strings[si]['pts'][k][1:3], []).append(off)
    for off, (si, k) in nodes.items():
        pt = strings[si]['pts'][k]; key = pt[5]['key']
        if key == 0xffff:
            if len(by_xy[pt[1:3]]) > 1:
                bad.append('node w%d (%d,%d) has key ffff but %d other occurrences' % (off, pt[1], pt[2], len(by_xy[pt[1:3]]) - 1))
            continue
        seen = [off]; cur = key + base
        for _ in range(10):
            if cur not in nodes:
                if not on_edge(pt): bad.append('node w%d key %04x -> w%d is not a node record' % (off, key, cur))
                break
            si2, k2 = nodes[cur]; pt2 = strings[si2]['pts'][k2]
            if pt2[1:3] != pt[1:3]:
                if not on_edge(pt): bad.append('node w%d (%d,%d) key -> w%d (%d,%d): different point' % (off, pt[1], pt[2], cur, pt2[1], pt2[2]))
                break
            if cur == off: break
            seen.append(cur); cur = pt2[5]['key'] + base
        else:
            bad.append('node w%d: ring does not close in 10 hops' % off)
        if strict and (not bad or not bad[-1].startswith('node w%d' % off)):
            if set(seen) != set(by_xy[pt[1:3]]):
                bad.append('node w%d (%d,%d): ring has %d of %d occurrences' % (off, pt[1], pt[2], len(seen), len(by_xy[pt[1:3]])))
    return bad


def lane_problems(strings, nodes, base, fa_plain, w, sub, L, strict=True, fmt=clarion_format.DEFAULT):
    """Problems in the lane list of one sub-record: an entry's end code names the end of
    the string its node is on; every exit's hops stay on the ring and the out link has a
    point on its side; the masks cover every lane. On our tiles each exit must also come
    back out of read_lanes with its mask, no mask may be empty or name a lane the approach
    does not have, and an entry has two exits or more unless the format writes single ones."""
    try: entries = sec4_write.lane_entries(w, sub['ext'])
    except IndexError: return ['sub L=%d: the lane list at %d runs off the record' % (L, sub['ext'])]
    off = sub['key'] + base; si, k = nodes[off]; bad = []
    end = 2 if k == 0 else 1 if k == len(strings[si]['pts']) - 1 else None
    road = struct.unpack('>%dH' % ((len(fa_plain) - 2 * base) // 2), fa_plain[2 * base:]) if strict else None
    for e in entries or ():
        if end not in (None, e['end']) and (strict or e['end'] in (1, 2)):
            bad.append('sub L=%d lane entry end %d: w%d is on the other end of its string' % (L, e['end'], off))
        full = 0xffff << 16 - e['lanes'] & 0xffff; got = 0
        for x in e['exits']: got |= x['mask']
        if got & full != full: bad.append('sub L=%d: masks %04x leave one of %d lanes with no exit' % (L, got, e['lanes']))
        if strict and (got != full or not 0 < e['lanes'] <= sec4_write.MAX_LANES or e['end'] not in (1, 2)):
            bad.append('sub L=%d: lane entry end %d, %d lanes, masks %04x' % (L, e['end'], e['lanes'], got))
        if strict and len(e['exits']) < 2 and not fmt.lane_one_exit:
            bad.append('sub L=%d: lane entry with one exit' % L)
        for x in e['exits']:
            cur = off
            for _ in range(x['hops']):
                key = strings[nodes[cur][0]]['pts'][nodes[cur][1]][5]['key'] if cur in nodes else 0xffff
                cur = key + base if key != 0xffff else None
                if cur == off: cur = None
            if cur not in nodes:
                bad.append('sub L=%d lane exit %04x: %d steps along the ring leave it' % (L, x['a'], x['hops'])); continue
            so, ko = nodes[cur]
            if x['side'] not in (1, 2) or not 0 <= ko + (1 if x['side'] == 1 else -1) < len(strings[so]['pts']):
                bad.append('sub L=%d lane exit %04x: w%d has no link on side %d' % (L, x['a'], cur, x['side'])); continue
            if not strict: continue
            if not x['mask']: bad.append('sub L=%d lane exit %04x has no lane' % (L, x['a']))
            try: status, read = read_lanes(road, w, off - base, e['end'] - 1, cur - base, x['side'] - 1)
            except IndexError: status, read = 1, []
            if status or not any(n == e['lanes'] and r is not None and m[r] == x['mask'] for n, m, r in read):
                bad.append('sub L=%d lane exit %04x: the reader returns status %d, %s' % (L, x['a'], status, read))
    return bad


def check_pair(fa_plain, sec4_plain, sidecar_subs=None, strict=True, fmt=clarion_format.DEFAULT):
    """Problems in one parcel: the road record alone, then its section-4 record if any."""
    strings = fa_encode.link_strings(fa_plain)
    nodes = nodes_of(strings)
    base = key_base(fa_plain)
    bad = ring_problems(strings, nodes, base, strict)
    g_nodes = {off: strings[si]['pts'][k][5]['G'] for off, (si, k) in nodes.items() if strings[si]['pts'][k][5]['G'] is not None}
    if sec4_plain is None:
        return bad + ['node w%d carries G=%d but the parcel has no section-4 record' % (o, g) for o, g in g_nodes.items()]
    rec = sec4_write.decode(sec4_plain)
    w = struct.unpack('>%dH' % (len(sec4_plain) // 2), sec4_plain)
    if (w[0], w[1]) != struct.unpack_from('>HH', fa_plain, 0): bad.append('parcel codes differ')
    if rec['toff'] != 0xffff and w[3] != rec['toff'] - 9: bad.append('w3 %d is not text offset - 9' % w[3])
    if rec['toff'] == 0xffff and not 0 <= rec['nwords'] - 9 - w[3] < fmt.sec4_pad // 2: bad.append('w3 %d is not the record length - 9' % w[3])
    Ls = sec4_write.sub_offsets(rec['subs'])
    L = sec4_write.FIRST_L
    for n, s in enumerate(rec['subs']):
        if L != Ls[n]: bad.append('sub %d at L=%d, layout says %d' % (n, L, Ls[n]))
        L = w[L] if w[L] != 0xffff else None
        if L is None and n + 1 < len(rec['subs']): bad.append('chain ends after sub %d of %d' % (n + 1, len(rec['subs'])))
    keys = [s['key'] for s in rec['subs'] if 'groups' in s or 'ext' in s]
    if keys != sorted(keys): bad.append('sub-record keys not in increasing order: %s' % keys)
    signed = {}
    for n, s in enumerate(rec['subs']):
        if 'groups' not in s and 'ext' not in s: continue
        off = s['key'] + base
        if off not in nodes: bad.append('sub L=%d key %04x -> w%d is not a node record' % (Ls[n], s['key'], off)); continue
        si, k = nodes[off]; nd = strings[si]['pts'][k][5]
        if nd['G'] != Ls[n]: bad.append('sub L=%d key -> w%d whose G is %s' % (Ls[n], off, nd['G']))
        signed[off] = Ls[n]
        if 'ext' in s: bad += lane_problems(strings, nodes, base, fa_plain, w, s, Ls[n], strict, fmt)
        J = strings[si]['pts'][k][1:3]
        end = 1 if k == 0 else 2 if k == len(strings[si]['pts']) - 1 else None
        for g in s.get('groups', ()):
            out_side = g['hdr'] >> 4 & 3
            if out_side not in (1, 2) or end not in (None, out_side):
                bad.append('sub L=%d group header %02x: the out link cannot leave on side %d' % (Ls[n], g['hdr'], out_side))
            if strict and len(g['entries']) > sec4_write.MAX_ENTRIES:
                bad.append('sub L=%d group of %d entries, the unit reads %d' % (Ls[n], len(g['entries']), sec4_write.MAX_ENTRIES))
            for e in g['entries']:
                if e['dir'] & 0x0c00 not in (sec4_write.APPROACH_FWD, sec4_write.APPROACH_BWD):
                    bad.append('sub L=%d dir %04x has no approach bits' % (Ls[n], e['dir']))
                # dir bits 15-12: ring steps from this node record to the in link's
                cur = off
                for _ in range(e['dir'] >> 12):
                    key = strings[nodes[cur][0]]['pts'][nodes[cur][1]][5]['key'] if cur in nodes else 0xffff
                    cur = key + base if key != 0xffff else None
                    if cur == off: cur = None   # round the ring and back: the unit stops counting here
                if cur not in nodes:
                    bad.append('sub L=%d dir %04x: %d steps along the ring leave it' % (Ls[n], e['dir'], e['dir'] >> 12)); continue
                ii, ki = nodes[cur]
                in_end = sec4_write.APPROACH_BWD if ki == 0 else sec4_write.APPROACH_FWD if ki == len(strings[ii]['pts']) - 1 else None
                if in_end not in (None, e['dir'] & 0x0c00):
                    bad.append('sub L=%d dir %04x: the in link is on the other side of w%d' % (Ls[n], e['dir'], cur))
                if strict:
                    road = struct.unpack('>%dH' % ((len(fa_plain) - 2 * base) // 2), fa_plain[2 * base:])
                    try:
                        got = read_sign(road, w, cur - base, int(e['dir'] & 0x0c00 == sec4_write.APPROACH_BWD), off - base, out_side - 1)[1]
                    except (IndexError, struct.error):
                        got = None
                    want = sec4_write.text_bytes(e['text'])
                    if got != (want[:-1] if len(want) > 1 and want.endswith(b'\0') else want):
                        bad.append('sub L=%d dir %04x: the reader returns %r' % (Ls[n], e['dir'], got and got[:24]))
                if len(e['pairs']) != 1: continue   # a multi-hop approach may leave the parcel; we write one hop or none
                _, ref = e['pairs'][0]
                if nodes.get(ref + base, (None,))[0] != ii:
                    bad.append('sub L=%d dir %04x: ref %04x is not on the in link of w%d' % (Ls[n], e['dir'], ref, cur))
                roff = ref + base
                if roff not in nodes: bad.append('sub L=%d ref %04x -> w%d is not a node record' % (Ls[n], ref, roff)); continue
                ai, ka = nodes[roff]; a = strings[ai]
                kj = [i for i, pt in enumerate(a['pts']) if pt[1:3] == J]
                if not kj: bad.append('sub L=%d ref -> w%d: string w%d does not pass the node' % (Ls[n], roff, a['at'])); continue
                kj = kj[0]
                if kj == ka: bad.append('sub L=%d ref -> w%d is the node itself' % (Ls[n], roff)); continue
                lo, hi = sorted((ka, kj))
                if any(a['pts'][i][5] is not None for i in range(lo + 1, hi)):
                    bad.append('sub L=%d ref -> w%d: another node record between it and the node' % (Ls[n], roff))
                want = sec4_write.APPROACH_FWD if ka < kj else sec4_write.APPROACH_BWD
                if e['dir'] & 0x0c00 != want and e['dir'] & 0x0c00 in (sec4_write.APPROACH_FWD, sec4_write.APPROACH_BWD):
                    bad.append('sub L=%d dir %04x disagrees with the ref side' % (Ls[n], e['dir']))
                tb = sec4_write.text_bytes(e['text'])
                if not tb or tb.rstrip(b'\0')[:2] not in (b'0=', b'2=', b'4='): bad.append('sub L=%d text %r' % (Ls[n], e['text'][:20]))
    for off, G in g_nodes.items():
        if signed.get(off) != G: bad.append('node w%d G=%d names no sub-record with that key' % (off, G))
    if sidecar_subs is not None:
        want = sec4_write.encode(dict(code=(w[0], w[1]), country=w[8], subs=sidecar_subs), fmt)
        if want != sec4_plain: bad.append('record differs from the sidecar')
    return bad


def check_tile(path, sidecar=None, verbose=False, strict=True):
    """(parcels checked, section-4 records, [problem strings]) over a whole tile."""
    signs = {}
    with open(path, 'rb') as f: fmt = clarion_format.of_header(f.read(0x1000))
    if sidecar:
        _, per = sec4_write.load_signs(sidecar, fmt)
        signs = {(y * 32 + r, x * 32 + c): subs for (y, x), m in per.items() for (r, c), subs in m.items()}
    probs = []; n4 = 0; npar = 0
    with TileScan(path) as t:
        fa = {}
        for r in t.records(section=1, level=1, even_only=True):
            if not r.is_zlib: continue
            d = zlib.decompressobj(); head = d.decompress(r.raw(), 6)
            if struct.unpack_from('>H', head, 4)[0] != 0x00fa: continue
            fa[struct.unpack_from('>HH', head, 0)] = r
        s4 = {}
        for r in t.records(section=4):
            if r.n > 65536 or not r.is_zlib: continue
            try: p = r.plain()
            except zlib.error: continue
            if len(p) < 24 or struct.unpack_from('>H', p, 4)[0] != 9: continue
            s4[struct.unpack_from('>HH', p, 0)] = p
        for code, p in s4.items():
            # road_strip keeps a country-only record where the factory had one, roads or not
            if code not in fa and any('groups' in s or 'ext' in s for s in sec4_write.decode(p)['subs']):
                probs.append('%04x %04x: section-4 record for a parcel with no 0x00fa record' % code)
        for code, r in fa.items():
            npar += 1
            p4 = s4.get(code)
            if p4 is not None: n4 += 1
            row, col = decode_code(code)
            try:
                bad = check_pair(r.plain(), p4, signs.get((row, col)) if signs else None, strict, fmt)
            except (ValueError, IndexError, zlib.error) as e:
                bad = ['not checked: %s' % e]
            probs += ['%04x %04x: %s' % (code + (b,)) for b in bad]
            if verbose and p4 is not None: print('%04x %04x: %d sub-records, %d problems' % (code + (len(sec4_write.decode(p4)['subs']), len(bad))))
        for key in signs:
            if sec4_write.parcel_code(*key) not in s4: probs.append('sidecar parcel %s has no section-4 record' % (key,))
    return npar, n4, probs


def decode_code(code):
    """(row, col) back from a level-1 parcel code, the inverse of sec4_write.parcel_code."""
    w0, w1 = code
    row = ((w0 >> 8) & 0x7f) * 64 + ((w0 >> 4) & 0xf) * 4 + (w0 & 3)
    col = (w1 >> 8) * 64 + ((w1 >> 4) & 0xf) * 4 + (w1 & 3)
    return row, col


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    argv = sys.argv[1:]
    side = None
    if '--sidecar' in argv:
        i = argv.index('--sidecar'); side = argv[i + 1]; del argv[i:i + 2]
    verbose = '-v' in argv
    if verbose: argv.remove('-v')
    strict = '--factory' not in argv
    if not strict: argv.remove('--factory')
    npar, n4, probs = check_tile(argv[0], side, verbose, strict)
    print('%s: %d road parcels, %d with a section-4 record, %d problems' % (argv[0].split('/')[-1], npar, n4, len(probs)))
    for p in probs[:40]: print('  ' + p)
    sys.exit(1 if probs else 0)
