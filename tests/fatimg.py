# SPDX-License-Identifier: GPL-3.0-or-later
"""A small FAT32 image for the FAT editors' tests: MBR, two FATs, FSInfo, 512-byte clusters.

    im = Img()
    root, d = im.take(1), im.take(1)
    im.directory([entry('A.DAT', im.file(b'abc'), 3)], d)
    im.directory([entry('MAPAL001', d[0], folder=True)], root, root=True)
    im.write(path)
"""
import struct

LBA, RESERVED = 64, 32
NCLUS = 66000          # 65525 and up, or the volume is FAT16 by the specification
CSZ = 512


def checksum(short11):
    s = 0
    for b in short11:
        s = ((s >> 1) | (s & 1) << 7) + b & 0xff
    return s


def short11(name):
    stem, _, ext = name.partition('.')
    return stem.ljust(8).encode('ascii') + ext.ljust(3).encode('ascii')


def entry(name, cluster, size=0, folder=False):
    """A 32-byte 8.3 entry dated 2020-01-01."""
    e = bytearray(32)
    e[0:11] = name if isinstance(name, bytes) else short11(name)
    e[11] = 0x10 if folder else 0x20
    struct.pack_into('<H', e, 20, cluster >> 16)
    struct.pack_into('<H', e, 26, cluster & 0xffff)
    struct.pack_into('<I', e, 28, 0 if folder else size)
    for at in (16, 18, 24):
        struct.pack_into('<H', e, at, 40 << 9 | 1 << 5 | 1)
    return bytes(e)


def long_entries(name, alias):
    """The long-name slots that go in front of the 8.3 entry `alias` (11 bytes)."""
    u = name.encode('utf-16-le')
    if len(name) % 13:
        u += b'\0\0'
        u += b'\xff' * (-len(u) % 26)
    parts = [u[i:i + 26] for i in range(0, len(u), 26)]
    out = []
    for n in range(len(parts), 0, -1):
        c, e = parts[n - 1], bytearray(32)
        e[0] = n | (0x40 if n == len(parts) else 0)
        e[1:11], e[11], e[13], e[14:26], e[28:32] = c[0:10], 0x0f, checksum(alias), c[10:22], c[22:26]
        out.append(bytes(e))
    return out


class Img:
    def __init__(self):
        self.spf = ((NCLUS + 2) * 4 + 511) // 512
        self.fat = {0: 0x0ffffff8, 1: 0x0fffffff}
        self.data = {}
        self.next = 2

    def take(self, n, at=None):
        """A chain of n clusters; `at` names them, for a fragmented chain."""
        cl = at if at is not None else list(range(self.next, self.next + n))
        if at is None:
            self.next += n
        for i, c in enumerate(cl):
            assert c not in self.fat, c
            self.fat[c] = cl[i + 1] if i < len(cl) - 1 else 0x0fffffff
        return cl

    def put(self, clusters, raw):
        for i, c in enumerate(clusters):
            self.data[c] = raw[i * CSZ:(i + 1) * CSZ].ljust(CSZ, b'\0')

    def file(self, raw, at=None):
        """Store a file's bytes and return its first cluster."""
        cl = self.take(-(-len(raw) // CSZ), at)
        self.put(cl, raw)
        return cl[0] if cl else 0

    def directory(self, entries, clusters, parent=0, root=False):
        raw = b'' if root else entry(b'.          ', clusters[0], folder=True) + entry(b'..         ', parent, folder=True)
        raw += b''.join(entries)
        assert len(raw) <= len(clusters) * CSZ
        self.put(clusters, raw)

    def write(self, path):
        total = RESERVED + 2 * self.spf + NCLUS
        boot = bytearray(512)
        boot[0:3], boot[3:11] = b'\xeb\x58\x90', b'MSDOS5.0'
        struct.pack_into('<HBHB', boot, 11, 512, 1, RESERVED, 2)
        boot[21] = 0xf8
        struct.pack_into('<HHII', boot, 24, 63, 255, LBA, total)
        struct.pack_into('<I', boot, 36, self.spf)
        struct.pack_into('<IHH', boot, 44, 2, 1, 6)
        boot[64], boot[66], boot[71:82], boot[82:90] = 0x80, 0x29, b'NO NAME    ', b'FAT32   '
        boot[510:512] = b'\x55\xaa'
        info = bytearray(512)
        struct.pack_into('<I', info, 0, 0x41615252)
        struct.pack_into('<III', info, 484, 0x61417272, NCLUS - (len(self.fat) - 2), 0xffffffff)
        info[510:512] = b'\x55\xaa'
        mbr = bytearray(512)
        mbr[446 + 4] = 0x0c
        struct.pack_into('<II', mbr, 446 + 8, LBA, total)
        mbr[510:512] = b'\x55\xaa'
        table = bytearray(self.spf * 512)
        for c, v in self.fat.items():
            struct.pack_into('<I', table, c * 4, v)
        with open(path, 'wb') as f:
            f.truncate((LBA + total) * 512)
            f.write(bytes(mbr))
            for sector in (LBA, LBA + 6):
                f.seek(sector * 512)
                f.write(bytes(boot) + bytes(info))
            f.seek((LBA + RESERVED) * 512)
            f.write(bytes(table) * 2)
            heap = (LBA + RESERVED + 2 * self.spf) * 512
            for c, raw in self.data.items():
                f.seek(heap + (c - 2) * CSZ)
                f.write(raw)
        return path


def volume(img, out):
    """The partition alone, which is what fsck_msdos checks."""
    with open(img, 'rb') as f, open(out, 'wb') as g:
        f.seek(LBA * 512)
        g.write(f.read())
    return out
