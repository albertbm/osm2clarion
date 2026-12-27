#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Where every drawn road shape sits inside the level-1 0x00fa records of a tile.

An address record names a point by its word offset from the record's geometry unit
; rd_build.py --shape-index writes the sidecar this checks
tiles against. Link ids restart at 1 per class, so (cls, id) names a link within a record."""
import json, os, re, struct, sys, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format, clarion_tile, fa_encode

ZLIB = {f.zmagic for f in clarion_format.FORMATS.values()}


def inflate(raw):
    return zlib.decompress(raw) if raw[:2] in ZLIB else raw


def label_text(name):
    """A street name as a road label spells it. A colon parts two names in a label
    (MANNERHEIMINTIE:MANNERHEIMVÄGEN), so the factory writes KAARLE IX'N KATU."""
    return name.replace(':', "'")


# One road number as the 2014 QY7 card writes it over all of Europe: capitals and digits, and in some countries
# a hyphen (A-1), a suffix after a space (D104 A), brackets (A1(M)), a slash or a dot, and Ü once (MÜ32). Of
# 7,967 level-4 labels none has a space between the letters and the digits they stand before.
NUMBER_PART = re.compile(r'[A-Z0-9Ü][A-Z0-9Ü ()./-]*')
LINK_NUMBER = re.compile(r'E[0-9]+\.[0-9]+')   # Sweden's numbers for the side roads of an E-road; the stock card has none


# Between a number's letters and digits: nothing in Europe (E20), a hyphen in North America (US-277).
MARKET_JOIN = {'usa': '-'}
JOIN = ''


def use_market(name):
    global JOIN
    JOIN = MARKET_JOIN.get(name or '', '')


use_market(clarion_format.MARKET)


def label_number(ref):
    """A way's ref tag as a road label writes it: 'E 20;26' is E20:26, None when nothing is left.

    Several numbers are joined by a colon, and the space after a number's letters goes. A part
    with any other sign than NUMBER_PART has (a name, a Cyrillic letter) is left out, and so
    is a LINK_NUMBER."""
    gap = r'(?<=[A-Z]) +(?=[A-Z]?[0-9])' if JOIN else r'(?<=[A-Z]) +(?=[0-9])'    # I H1 is I-H1
    parts = (re.sub(gap, JOIN, ' '.join(p.upper().split())) for p in (ref or '').split(';'))
    return ':'.join(dict.fromkeys(p for p in parts if NUMBER_PART.fullmatch(p) and not LINK_NUMBER.fullmatch(p))) or None


def label_name(label):
    """The street name of a `1=NAME;2=REF` label, or the label itself, spelt as text() spells
    it: a map_letters slot is read back as its letter (clarion_format.unslot)."""
    part = clarion_format.unslot(label.split(';')[0])
    return part[2:] if part.startswith('1=') else part


def bg_labels(bg, codec='utf-8'):
    # only the names section: some factory backgrounds have a layer table parse_record refuses
    w = struct.unpack_from('>22H', bg)
    assert w[2] in (0x19, 0x3e8, 0xfa, 0xfa0), 'not a background record (w2=%#x)' % w[2]
    out = {}
    if w[11] == 0xffff or not w[12]: return out
    s = bg[4 * w[11]:4 * w[11] + 4 * w[12]]
    nl = struct.unpack_from('>H', s, 2)[0]; p = 24
    for _ in range(nl):
        if p + 10 > len(s): break
        typ, flags = struct.unpack_from('>HH', s, p)
        q = p + 8 + (2 if flags & 0x4000 else 0); ln = struct.unpack_from('>H', s, q)[0]
        out[p // 2] = s[q + 2:q + 2 + ln].rstrip(b'\0').decode(codec, 'replace')
        p = q + 2 + ln + (ln & 1)
    return out


def tile_records(d) -> dict[tuple[int, int], tuple[bytes, bytes | None]]:
    t = clarion_tile.read_tile(d)
    out: dict[tuple[int, int], tuple[bytes, bytes | None]] = {}
    for sec in t['sections']:
        if sec['id'] != 1: continue
        for L in sec['levels']:
            if L['level'] != 1: continue
            for D in L['dirs']:
                for s in D['slots'].values():
                    byk = {r['k']: r for r in s['recs']}
                    for k, r in byk.items():
                        if k % 2: continue
                        plain = inflate(r['raw'])
                        if len(plain) < 44 or struct.unpack_from('>H', plain, 4)[0] != 0x00fa: continue
                        bg = inflate(byk[k + 1]['raw']) if k + 1 in byk else None
                        out[struct.unpack_from('>HH', plain, 0)] = (plain, bg)
    return out


def bg_countries(bg):
    """The country of each names item of a background record, in shape order (word 5 of an item)."""
    w = struct.unpack_from('>22H', bg)
    if w[11] == 0xffff or not w[12]: return []
    s = bg[4 * w[11]:4 * w[11] + 4 * w[12]]
    at = struct.unpack_from('>H', s, 8)[0]
    if at == 0xffff: return []
    sub = s[4 * at:]; out = []; o = 16
    for _ in range(struct.unpack_from('>H', sub, 2)[0]):
        if o + 12 > len(sub): break
        ln, c = struct.unpack_from('>H', sub, o + 2)[0], struct.unpack_from('>H', sub, o + 10)[0]
        if ln < 6: break
        out.append(c); o += 2 * ln
    return out


def shapes_of(plain, bg, codec='utf-8'):
    """Each shape also gets its label and, on a tile of ours, its road's country (None where
    the record's names items do not go one to a shape)."""
    code, unit, shapes = fa_encode.parse_record(plain)
    names = bg_labels(bg, codec) if bg else {}
    lands = bg_countries(bg) if bg else []
    for i, s in enumerate(shapes):
        s['label'] = names.get(s['name'], '')
        s['country'] = lands[i] if len(lands) == len(shapes) else None
    return code, unit, shapes


def own(shapes, country):
    """The shapes a country's search file may point at: its own roads, in a cell it shares.
    A shape that names no country counts as its own."""
    return shapes if not country else [s for s in shapes if s.get('country') in (None, country)]


def verify(side, d):
    """[] when every indexed word matches the tile: same shape, label, class, points."""
    recs = tile_records(d); bad = []
    codec = clarion_format.of_header(d).codec
    for R in side['records']:
        code = tuple(R['code'])
        if code not in recs:
            bad.append('%04x %04x: no 0x00fa record' % code); continue
        _, unit, shapes = shapes_of(*recs[code], codec)
        if unit != R['unit']: bad.append('%04x %04x: unit %d, index says %d' % (code + (unit, R['unit'])))
        for S in R['shapes']:
            got = next((s for s in shapes if s['at'] == S['at']), None)
            if got is None:
                bad.append('%04x %04x: no shape at word %d' % (code + (S['at'],))); continue
            if got['label'] != S['label']:
                bad.append('%04x %04x @%d: label %r, index says %r' % (code + (S['at'], got['label'], S['label'])))
            if 'cls' in S and got['cls'] != S['cls']:
                bad.append('%04x %04x @%d: class %d, index says %d' % (code + (S['at'], got['cls'], S['cls'])))
            for P in S['points']:
                if got['points'].get(P['word']) != (P['role'], P['link']):
                    bad.append('%04x %04x @%d: word %d is %s, index says %s link %d'
                               % (code + (S['at'], P['word'], got['points'].get(P['word']), P['role'], P['link'])))
            if len(got['points']) != len(S['points']):
                bad.append('%04x %04x @%d: %d points, index has %d' % (code + (S['at'], len(got['points']), len(S['points']))))
    return bad


def main(argv):
    if argv[:1] == ['verify']:
        side = json.load(open(argv[1])); bad = verify(side, open(argv[2], 'rb').read())
        n = sum(len(S['points']) for R in side['records'] for S in R['shapes'])
        print('%s: %d records, %d shapes, %d points; %d problems'
              % (argv[2], len(side['records']), sum(len(R['shapes']) for R in side['records']), n, len(bad)))
        for b in bad: print('  ' + b)
        return 1 if bad else 0
    if argv[:1] == ['dump']:
        d = open(argv[1], 'rb').read()
        for code, (plain, bg) in sorted(tile_records(d).items()):
            _, unit, shapes = shapes_of(plain, bg, clarion_format.of_header(d).codec)
            print('%04x %04x unit %d, %d shapes' % (code + (unit, len(shapes))))
            for s in shapes:
                print('  @%-5d layer %d %-28s links %s points %d%s' % (s['at'], s['layer'], s['label'], s['links'],
                                                                       len(s['points']), '' if s['ok'] else ' (parse)'))
        return 0
    sys.exit(__doc__)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    sys.exit(main(sys.argv[1:]))
