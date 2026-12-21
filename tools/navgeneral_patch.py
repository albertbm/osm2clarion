#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One-time patch of getMapVersion in NaviGeneralCC.dll, inside the nav image (NK2 segment 0) of a
QY8 base card, so the Navigation Version screen shows the build label that version_label.py writes
into the map file headers. A card without a label still shows the stock year range.

    navgeneral_patch.py status IMAGE
    navgeneral_patch.py patch IMAGE

Run once by hand on a base card, never by a build. It needs the lz4 package (uv run --with lz4).
The 512-byte container header stays identical and a consent patch already on the card keeps
working: the loader's reserved word takes the sum drift as an addition.
"""
import hashlib
import importlib
import struct
import sys

SECTOR = 512
PROBE = 0x4d00000
SEG = 0x200            # MTCP header sector inside the .mod
OFF_SUM4, OFF_NAME, OFF_SEGTAB = 0x34, 0x16, 0x90
OFF_RESERVED, OFF_ENTS, LOADER_SPAN = 0x1c, 0x20, 0x1e0

# the two year-digit subtractions in getMapVersion; same code in .062, .150 and .120
SIG = bytes.fromhex('212e42e2217e43e2')
SIG_AT = 0xb4          # signature offset from the function start
PATCH_BNE = 0x80       # the stock bne that skips the year arithmetic
STOCK_BNE = 0x1a000034
CODE_AT, TAIL_AT = 0x84, 0x158      # the year arithmetic, from after the bne to the common tail
# bl offsets differ per build, so they are masked out of the stock check
STOCK_BL = (0x13c, 0x148, 0x154)
STOCK_SHA = 'aabef238e7d2f3ee'

PATCH = [
    0xe24b4078,  # sub   r4, fp, #0x78      header character 24 in the readDiscVol buffer
    0xe24b50e8,  # sub   r5, fp, #0xe8      text buffer, zeroed by the prologue
    0xe1d430b0,  # ldrh  r3, [r4]
    0xe30f2fff,  # movw  r2, #0xffff
    0xe1530002,  # cmp   r3, r2
    0x13530000,  # cmpne r3, #0
    0x0a000008,  # beq   year               no label on this card
    0xe3a01008,  # mov   r1, #8
    0xe0d430b2,  # ldrh  r3, [r4], #2
    0xe1530002,  # cmp   r3, r2
    0x13530000,  # cmpne r3, #0
    0x0a000028,  # beq   tail
    0xe4c53001,  # strb  r3, [r5], #1
    0xe2511001,  # subs  r1, r1, #1
    0x1afffff8,  # bne   loop
    0xea000024,  # b     tail
    # year: the stock "YY-YY" range, written straight into the text buffer
    0xe55b3088,  # ldrb  r3, [fp, #-0x88]   month tens
    0xe55b0086,  # ldrb  r0, [fp, #-0x86]   month ones
    0xe0833103,  # add   r3, r3, r3, lsl #2
    0xe0803083,  # add   r3, r0, r3, lsl #1
    0xe55b108e,  # ldrb  r1, [fp, #-0x8e]   year tens
    0xe55b008c,  # ldrb  r0, [fp, #-0x8c]   year ones
    0xe0811101,  # add   r1, r1, r1, lsl #2
    0xe0807081,  # add   r7, r0, r1, lsl #1
    0xe2433e21,  # sub   r3, r3, #0x210
    0xe2477e21,  # sub   r7, r7, #0x210
    0xe2433001,  # sub   r3, r3, #1
    0xe3530001,  # cmp   r3, #1
    0x92477001,  # subls r7, r7, #1         January and February count as the year before
    0xe3570000,  # cmp   r7, #0
    0x43a07063,  # movmi r7, #99
    0xe2878001,  # add   r8, r7, #1
    0xe3580063,  # cmp   r8, #99
    0xc3a08000,  # movgt r8, #0
    0xe3a020cd,  # mov   r2, #205           x * 205 >> 11 = x / 10 for x < 1029
    0xe0000297,  # mul   r0, r7, r2
    0xe1a005a0,  # lsr   r0, r0, #11
    0xe0801100,  # add   r1, r0, r0, lsl #2
    0xe0471081,  # sub   r1, r7, r1, lsl #1
    0xe2800030,  # add   r0, r0, #0x30
    0xe2811030,  # add   r1, r1, #0x30
    0xe5c50000,  # strb  r0, [r5]
    0xe5c51001,  # strb  r1, [r5, #1]
    0xe3a0002d,  # mov   r0, #0x2d
    0xe5c50002,  # strb  r0, [r5, #2]
    0xe0000298,  # mul   r0, r8, r2
    0xe1a005a0,  # lsr   r0, r0, #11
    0xe0801100,  # add   r1, r0, r0, lsl #2
    0xe0481081,  # sub   r1, r8, r1, lsl #1
    0xe2800030,  # add   r0, r0, #0x30
    0xe2811030,  # add   r1, r1, #0x30
    0xe5c50003,  # strb  r0, [r5, #3]
    0xe5c51004,  # strb  r1, [r5, #4]
]
PATCH_BYTES = struct.pack('<%dI' % len(PATCH), *PATCH)
PATCH_BYTES = struct.pack('<%dI' % len(PATCH), *PATCH)
assert CODE_AT + len(PATCH_BYTES) == TAIL_AT


def lz4_block():
    try:
        return importlib.import_module('lz4.block')
    except ImportError:
        raise SystemExit('the lz4 package is missing: uv run --with lz4 tools/navgeneral_patch.py ...')


def u32(b, o): return struct.unpack_from('<I', b, o)[0]
def p32(b, o, v): struct.pack_into('<I', b, o, v & 0xffffffff)
def wsum(b): return sum(struct.unpack_from('<%dI' % (len(b) // 4), b, 0)) & 0xffffffff


def find_mod(f):
    f.seek(PROBE)
    hdr = f.read(SEG + 8)
    if hdr[SEG:SEG + 4] != b'MTCP':
        raise SystemExit('no nav image at the usual card offset')
    name = hdr[OFF_NAME:OFF_NAME + 16].split(b'\0')[0].decode('ascii', 'replace')
    return PROBE, name, u32(hdr, 0) + SEG


def chunks(mod):
    n = u32(mod, SEG + 4)
    if not 1 <= n <= (LOADER_SPAN - OFF_ENTS) // 0x20:
        raise SystemExit('MTCP chunk count %d out of range' % n)
    out, at, plain_at = [], SEG + SECTOR, 0
    for i in range(n):
        sectors, plain, packed, csum = struct.unpack_from('<4I', mod, SEG + OFF_ENTS + i * 0x20)
        out.append(dict(i=i, at=at, sectors=sectors, plain=plain, packed=packed, sum=csum, plain_at=plain_at))
        at += sectors * SECTOR
        plain_at += plain
    return out


def unpack(mod, c):
    return bytearray(lz4_block().decompress(bytes(mod[c['at']:c['at'] + c['packed']]), uncompressed_size=c['plain']))


def sums(mod, cs):
    seg_len, seg_sum = u32(mod, OFF_SEGTAB + 8), u32(mod, OFF_SEGTAB + 12)
    loader = wsum(mod[SEG:SEG + LOADER_SPAN])
    for c in cs:
        loader = (loader + wsum(mod[c['at']:c['at'] + c['sectors'] * SECTOR])) & 0xffffffff
    return dict(seg_want=seg_sum, seg=wsum(mod[SEG:SEG + seg_len]), loader=loader,
                sum4_want=u32(mod, OFF_SUM4), sum4=wsum(mod[SEG:]),
                chunks_ok=all(wsum(mod[c['at']:c['at'] + c['sectors'] * SECTOR]) == c['sum'] for c in cs))


def sums_ok(s):
    return s['seg'] == s['seg_want'] == s['loader'] and s['sum4'] == s['sum4_want'] and s['chunks_ok']


def stock_sha(plain, fn):
    code = bytearray(plain[fn + CODE_AT:fn + TAIL_AT])
    for at in STOCK_BL:
        code[at - CODE_AT:at - CODE_AT + 3] = b'\0\0\0'
    return hashlib.sha256(code).hexdigest()[:16]


def site_state(plain, fn):
    """'patched', 'stock' or 'unknown' for the code at the patch site."""
    if u32(plain, fn + PATCH_BNE) != STOCK_BNE:
        return 'unknown'
    if bytes(plain[fn + CODE_AT:fn + TAIL_AT]) == PATCH_BYTES:
        return 'patched'
    return 'stock' if stock_sha(plain, fn) == STOCK_SHA else 'unknown'


def locate(mod, cs):
    """(chunk, plaintext, function offset in the chunk); the patch overwrites the stock signature, so either matches."""
    for c in cs:
        plain = unpack(mod, c)
        for sig, at in ((SIG, SIG_AT), (PATCH_BYTES, CODE_AT)):
            i = plain.find(sig)
            if i < 0:
                continue
            if plain.find(sig, i + 1) >= 0:
                raise SystemExit('getMapVersion signature is not unique')
            return c, plain, i - at
    raise SystemExit('getMapVersion not found in segment 0')


def card_state(f):
    """'patched', 'stock' or 'unknown' for an image or file object; None when the nav image is not found."""
    try:
        base, name, size = find_mod(f)
        f.seek(base)
        mod = bytearray(f.read(size))
        _, plain, fn = locate(mod, chunks(mod))
    except SystemExit:
        return None
    return site_state(plain, fn)


def write_chunk(f, base, size, mod, c, plain):
    """Recompress one chunk in place, fix the sums and write the changed pages."""
    before = bytes(mod)
    packed = lz4_block().compress(bytes(plain), mode='high_compression', compression=12, store_size=False)
    if lz4_block().decompress(packed, uncompressed_size=c['plain']) != bytes(plain):
        raise SystemExit('chunk does not round-trip')
    room = c['sectors'] * SECTOR
    print('chunk %d: %d -> %d bytes, sectors hold %d' % (c['i'], c['packed'], len(packed), room))
    if len(packed) > room:
        raise SystemExit('patched chunk is %d bytes over its sectors' % (len(packed) - room))
    mod[c['at']:c['at'] + room] = packed.ljust(room, b'\0')
    e = SEG + OFF_ENTS + c['i'] * 0x20
    p32(mod, e + 8, len(packed))
    p32(mod, e + 12, wsum(mod[c['at']:c['at'] + room]))
    # the loader sums this reserved word; add the drift so an earlier patch's share stays in
    seg_len, seg_sum = u32(mod, OFF_SEGTAB + 8), u32(mod, OFF_SEGTAB + 12)
    p32(mod, SEG + OFF_RESERVED, u32(mod, SEG + OFF_RESERVED) + seg_sum - wsum(mod[SEG:SEG + seg_len]))
    s = sums(mod, chunks(mod))
    if not sums_ok(s):
        raise SystemExit('sums drifted: %s' % s)
    if mod[:SEG] != before[:SEG]:
        raise SystemExit('the 512-byte header changed')
    diff = [i for i in range(size) if mod[i] != before[i]]
    for lo in range(diff[0] & ~0xfff, diff[-1] + 1, 0x1000):
        if mod[lo:lo + 0x1000] != before[lo:lo + 0x1000]:
            f.seek(base + lo)
            f.write(mod[lo:lo + 0x1000])
    f.flush()
    f.seek(base)
    if f.read(size) != bytes(mod):
        raise SystemExit('read-back differs')
    print('%d bytes changed in .mod %#x..%#x; reserved word %#010x; sha256 %s' % (
        len(diff), diff[0], diff[-1], u32(mod, SEG + OFF_RESERVED), hashlib.sha256(mod).hexdigest()[:16]))


def main(argv):
    if len(argv) != 3 or argv[1] not in ('status', 'patch'):
        raise SystemExit(__doc__)
    mode, path = argv[1], argv[2]
    with open(path, 'rb' if mode == 'status' else 'r+b') as f:
        base, name, size = find_mod(f)
        f.seek(base)
        mod = bytearray(f.read(size))
        cs = chunks(mod)
        s = sums(mod, cs)
        c, plain, fn = locate(mod, cs)
        st = site_state(plain, fn)
        print('%s at card %#x, %d bytes, %d chunks; sums %s' % (name, base, size, len(cs), 'ok' if sums_ok(s) else 'BAD %s' % s))
        print('getMapVersion: chunk %d +%#x: %s' % (c['i'], fn, st))
        if mode == 'status':
            return
        if st == 'patched':
            raise SystemExit('already patched, nothing to do')
        if st != 'stock':
            raise SystemExit('refusing: the code at the patch site is %s' % st)
        if not sums_ok(s):
            raise SystemExit('refusing to patch an image whose sums are already wrong')
        plain[fn + CODE_AT:fn + TAIL_AT] = PATCH_BYTES
        write_chunk(f, base, size, mod, c, plain)
        print('getMapVersion patched')


if __name__ == '__main__':
    main(sys.argv)
