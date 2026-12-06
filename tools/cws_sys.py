#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write the CARWINGS server URL (and optionally the APN) into profile 1 of PRIVATE/CWS/AP/CWS_SYS.

    cws_sys.py IMAGE --url URL [--apn APN] [--profile N] [--dry-run]

The file sits on the card's second partition: exFAT on a ZE1 card, FAT32 on ZE0 and ME0 (inside
an extended partition on some). The partition is found from the MBR, the backup table in sector 1
and any extended chain. The file keeps its size, so the data is overwritten where it lies and no
directory or allocation table is touched. The fields have no checksum. Never mounts.
"""
import struct
import sys

SIZE = 16352
HEADER = 0x98
STRIDE = 0x438
# Offsets inside a profile: the OCW editor's profile 1 offsets (0x1d8, 0x13c) minus HEADER.
URL = (0x140, 0x84)
APN = (0xa4, 0x34)
PATH = ('PRIVATE', 'CWS', 'AP', 'CWS_SYS')
EXTENDED = (0x05, 0x0f, 0x85)


def field(buf, profile, spec):
    off = HEADER + (profile - 1) * STRIDE + spec[0]
    return off, spec[1]


def get(buf, profile, spec):
    off, n = field(buf, profile, spec)
    return bytes(buf[off:off + n]).split(b'\0')[0].decode('ascii')


def put(buf, profile, spec, value):
    """Set one text field in place; fails when value is not ASCII or leaves no room for the NUL."""
    off, n = field(buf, profile, spec)
    raw = value.encode('ascii')
    if len(raw) > n - 1:
        raise SystemExit('CWS_SYS: %r is %d characters; the field holds %d and a NUL' % (value, len(raw), n - 1))
    buf[off:off + n] = raw.ljust(n, b'\0')


def patch(buf, url=None, apn=None, profile=1):
    """Edit the buffer; returns [(name, old, new)]."""
    if len(buf) != SIZE:
        raise SystemExit('CWS_SYS is %d bytes, not %d' % (len(buf), SIZE))
    if not 1 <= profile <= 15:
        raise SystemExit('CWS_SYS has profiles 1 to 15, not %d' % profile)
    out = []
    for name, spec, value in (('url', URL, url), ('apn', APN, apn)):
        if value is not None:
            old = get(buf, profile, spec)
            put(buf, profile, spec, value)
            out.append((name, old, value))
    return out


class Volume:
    """One partition: what the walk to a file and a write of its bytes need."""

    def __init__(self, f, lba):
        self.f, self.base = f, lba * 512
        b = self.rd(0, 512)
        self.exfat = b[3:11] == b'EXFAT   '
        if self.exfat:
            self.bps = 1 << b[108]
            self.csz = self.bps << b[109]
            self.fat = struct.unpack_from('<I', b, 80)[0] * self.bps
            self.heap = struct.unpack_from('<I', b, 88)[0] * self.bps
            self.root = struct.unpack_from('<I', b, 96)[0]
        else:
            if b[510:512] != b'\x55\xaa' or struct.unpack_from('<H', b, 11)[0] != 512 or not b[13]:
                raise ValueError('not a FAT or exFAT volume')
            self.bps = 512
            self.csz = 512 * b[13]
            resv, nfat = struct.unpack_from('<H', b, 14)[0], b[16]
            rootents = struct.unpack_from('<H', b, 17)[0]
            spf = struct.unpack_from('<H', b, 22)[0]
            self.fat32 = spf == 0
            spf = spf or struct.unpack_from('<I', b, 36)[0]
            self.fat = resv * 512
            self.rootents = rootents
            self.rootoff = (resv + nfat * spf) * 512
            self.heap = self.rootoff + (rootents * 32 + 511) // 512 * 512
            self.root = struct.unpack_from('<I', b, 44)[0] if self.fat32 else 0

    def rd(self, off, n):
        self.f.seek(self.base + off)
        return self.f.read(n)

    def coff(self, c):
        return self.heap + (c - 2) * self.csz

    def nxt(self, c):
        if self.exfat or self.fat32:
            v = struct.unpack('<I', self.rd(self.fat + c * 4, 4))[0] & 0x0fffffff
            return v if v < 0x0ffffff8 else 0
        v = struct.unpack('<H', self.rd(self.fat + c * 2, 2))[0]
        return v if v < 0xfff8 else 0

    def chain(self, c, size=None, contiguous=False):
        if contiguous:
            if size is None:
                raise ValueError('a contiguous chain needs its size')
            return list(range(c, c + -(-size // self.csz)))
        out = []
        while c and len(out) < 1 << 22:
            out.append(c)
            c = self.nxt(c)
        return out

    def dir_bytes(self, c, size=None, contiguous=False):
        if c == 0:
            return self.rd(self.rootoff, self.rootents * 32)
        return b''.join(self.rd(self.coff(k), self.csz) for k in self.chain(c, size, contiguous))

    def entries(self, c, size=None, contiguous=False):
        """[(name, isdir, first cluster, size, contiguous)] of one directory."""
        data = self.dir_bytes(c, size, contiguous)
        return self._exfat_entries(data) if self.exfat else self._fat_entries(data)

    @staticmethod
    def _exfat_entries(data):
        out, i = [], 0
        while i + 32 <= len(data) and data[i]:
            if data[i] == 0x85:
                n = data[i + 1]
                st = data[i + 32:i + 64]
                if st[0] == 0xc0:
                    name = b''.join(data[i + 64 + 32 * k + 2:i + 64 + 32 * k + 32] for k in range(n - 1))
                    name = name.decode('utf-16-le', 'replace')[:st[3]]
                    out.append((name, bool(struct.unpack_from('<H', data, i + 4)[0] & 0x10),
                                struct.unpack_from('<I', st, 20)[0], struct.unpack_from('<Q', st, 24)[0],
                                bool(st[1] & 2)))
                i += 32 * (n + 1)
            else:
                i += 32
        return out

    @staticmethod
    def _fat_entries(data):
        out, lfn = [], {}
        for i in range(0, len(data) - 31, 32):
            e = data[i:i + 32]
            if e[0] == 0:
                break
            if e[0] == 0xe5:
                lfn = {}
            elif e[11] == 0x0f:
                s = (e[1:11] + e[14:26] + e[28:32]).decode('utf-16-le', 'replace')
                lfn[e[0] & 0x3f] = s.split('￿')[0].split('\0')[0]
            elif e[11] & 0x08 and not e[11] & 0x10:
                lfn = {}
            else:
                name = ''.join(lfn[k] for k in sorted(lfn)) if lfn else (
                    e[0:8].decode('latin1').rstrip() + ('.' + e[8:11].decode('latin1').rstrip()
                                                        if e[8:11].strip() else ''))
                lfn = {}
                if name not in ('.', '..'):
                    out.append((name, bool(e[11] & 0x10),
                                struct.unpack_from('<H', e, 20)[0] << 16 | struct.unpack_from('<H', e, 26)[0],
                                struct.unpack_from('<I', e, 28)[0], False))
        return out

    def find(self, path):
        """(first cluster, size, contiguous) of the file at path, or None."""
        c, size, contig = self.root, None, False
        for k, part in enumerate(path):
            hit = [e for e in self.entries(c, size, contig) if e[0].upper() == part.upper()]
            if not hit or hit[0][1] != (k < len(path) - 1):
                return None
            _, _, c, size, contig = hit[0]
        return c, size, contig


def partitions(f):
    """LBAs from the MBR, the backup table in sector 1 and any extended chain, in that order."""
    seen = []

    def add(lba):
        if lba and lba not in seen:
            seen.append(lba)

    for sector in (0, 1):
        f.seek(sector * 512)
        s = f.read(512)
        for i in range(4):
            e = s[446 + 16 * i:462 + 16 * i]
            lba, cnt = struct.unpack_from('<II', e, 8)
            if not (e[4] and cnt):
                continue
            if e[4] in EXTENDED:
                ebr, first = lba, lba
                for _ in range(64):
                    f.seek(ebr * 512)
                    t = f.read(512)
                    if t[510:512] != b'\x55\xaa':
                        break
                    add(ebr + struct.unpack_from('<I', t, 446 + 8)[0])
                    nxt = struct.unpack_from('<I', t, 462 + 8)[0]
                    if not nxt:
                        break
                    ebr = first + nxt
            else:
                add(lba)
    return seen


def locate(f):
    """(Volume, first cluster, size, contiguous) of CWS_SYS, or a SystemExit naming where it looked."""
    tried = []
    for lba in partitions(f):
        try:
            v = Volume(f, lba)
            hit = v.find(PATH)
        except (ValueError, struct.error):
            tried.append('%d (not a volume)' % lba)
            continue
        if hit:
            return (v,) + hit
        tried.append('%d (%s, no file)' % (lba, 'exFAT' if v.exfat else 'FAT'))
    raise SystemExit('no %s on the card; looked at partitions at LBA %s' % ('/'.join(PATH), ', '.join(tried) or 'none'))


def write_card(path, url=None, apn=None, profile=1, dry_run=False):
    """Set the fields on the card image; returns [(name, old, new)]."""
    with open(path, 'rb' if dry_run else 'r+b') as f:
        v, c, size, contig = locate(f)
        if size != SIZE:
            raise SystemExit('CWS_SYS on %s is %d bytes, not %d' % (path, size, SIZE))
        clusters = v.chain(c, size, contig)
        buf = bytearray(b''.join(v.rd(v.coff(k), v.csz) for k in clusters)[:SIZE])
        changes = patch(buf, url, apn, profile)
        if not dry_run:
            for i, k in enumerate(clusters):
                f.seek(v.base + v.coff(k))
                f.write(bytes(buf[i * v.csz:(i + 1) * v.csz]))
            f.flush()
            import os
            os.fsync(f.fileno())
        return changes


def report(changes):
    for name, old, new in changes:
        print('CWS_SYS %s: %r -> %r' % (name, old, new))


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('image')
    ap.add_argument('--url')
    ap.add_argument('--apn')
    ap.add_argument('--profile', type=int, default=1)
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args(argv)
    if a.url is None and a.apn is None:
        ap.error('give --url or --apn')
    report(write_card(a.image, a.url, a.apn, a.profile, a.dry_run))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
