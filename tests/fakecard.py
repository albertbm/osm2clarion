# SPDX-License-Identifier: GPL-3.0-or-later
"""Small card images built in code: an MBR and one FAT32 volume holding a given tree.

    make('card.img', {'VER_INFO': {'DB_INFO.TXT': b'GEURX-30-105-100\\r\\n'}})

A dict value is a directory, bytes are a file. Names are stored as long names. One sector per
cluster, so a file longer than 512 bytes spans clusters and a tail read has to cross them.
"""
import struct

LBA = 64
RESERVED = 32
CLUSTERS = 400


def lfn_entries(name, short):
    chars = name + '\0' + '￿' * ((-(len(name) + 1)) % 13)
    parts = [chars[i:i + 13] for i in range(0, len(chars), 13)]
    out = []
    for n, part in reversed(list(enumerate(parts, 1))):
        b = part.encode('utf-16-le')
        e = bytearray(32)
        e[0] = n | (0x40 if n == len(parts) else 0)
        e[1:11], e[11], e[14:26], e[28:32] = b[0:10], 0x0f, b[10:22], b[22:26]
        out.append(bytes(e))
    return out


def short_entry(short, is_dir, cluster, size):
    e = bytearray(32)
    e[0:11] = short.encode('ascii')
    e[11] = 0x10 if is_dir else 0x20
    struct.pack_into('<H', e, 20, cluster >> 16)
    struct.pack_into('<H', e, 26, cluster & 0xffff)
    struct.pack_into('<I', e, 28, 0 if is_dir else size)
    return bytes(e)


def make(path, tree, size=8 << 20, clusters=CLUSTERS):
    spf = (clusters + 2) * 4 // 512 + 1
    heap = (RESERVED + spf) * 512
    fat = {0: 0x0ffffff8, 1: 0x0fffffff}
    data = {}
    nxt = [2]

    def alloc(raw):
        n = max(1, -(-len(raw) // 512))
        first = nxt[0]
        for i in range(n):
            c = first + i
            fat[c] = c + 1 if i < n - 1 else 0x0fffffff
            data[c] = raw[i * 512:(i + 1) * 512].ljust(512, b'\0')
        nxt[0] += n
        return first

    counter = [0]

    def write_dir(entries_tree, parent):
        # a directory's clusters are taken first so its number is known to the children
        first = nxt[0]
        nxt[0] += 1
        fat[first] = 0x0fffffff
        raw = b''
        for name, v in entries_tree.items():
            counter[0] += 1
            short = ('F%06d~1   ' % counter[0])[:11]
            if isinstance(v, dict):
                c = write_dir(v, first)
                raw += b''.join(lfn_entries(name, short)) + short_entry(short, True, c, 0)
            else:
                c = alloc(v)
                raw += b''.join(lfn_entries(name, short)) + short_entry(short, False, c, len(v))
        n = max(1, -(-len(raw) // 512))
        if n > 1:        # more than one cluster of entries: chain what follows
            raise ValueError('directory too big for the test builder')
        data[first] = raw.ljust(512, b'\0')
        return first

    root = write_dir(tree, 0)
    assert root == 2
    boot = bytearray(512)
    boot[3:11] = b'MSDOS5.0'
    struct.pack_into('<H', boot, 11, 512)
    boot[13] = 1
    struct.pack_into('<H', boot, 14, RESERVED)
    boot[16] = 1
    struct.pack_into('<I', boot, 32, RESERVED + spf + clusters)
    struct.pack_into('<I', boot, 36, spf)
    struct.pack_into('<I', boot, 44, 2)
    boot[510:512] = b'\x55\xaa'
    mbr = bytearray(512)
    mbr[446 + 4] = 0x0c
    struct.pack_into('<II', mbr, 446 + 8, LBA, RESERVED + spf + clusters)
    mbr[510:512] = b'\x55\xaa'
    with open(path, 'wb') as f:
        f.truncate(size)
        f.write(bytes(mbr))
        f.seek(LBA * 512)
        f.write(bytes(boot))
        f.seek(LBA * 512 + RESERVED * 512)
        table = bytearray((clusters + 2) * 4)
        for c, v in fat.items():
            struct.pack_into('<I', table, c * 4, v)
        f.write(bytes(table))
        for c, raw in data.items():
            f.seek(LBA * 512 + heap + (c - 2) * 512)
            f.write(raw)
    return clusters - (nxt[0] - 2)      # free clusters


def stamp(version):
    return b'\0' * 224 + ('DATA VERSION ' + version).encode('utf-16-be')


def qy8(db='GEURX-30-105-100', year='17-33', skin='SK18ENNI.120', version='17/09/01/01', tiles=('B58R078R',)):
    """The tree of a QY8 card: VER_INFO, a tile per name, and a skin file that ends in its version name."""
    skn = b'\x01\x02' * 700 + b'-43\0\x93' + ('SKIN' + skin).encode()
    tree = {'VER_INFO': {'DB_INFO.TXT': ('%s\r\n0100\r\n%s\r\n485342301-033\r\n201700000\r\n' % (db, year)).encode()},
            'MAPAL001': {t + '.DAT': stamp(version) + b'\0' * 60 for t in tiles},
            'SkinChange': {'002': {'substance.skn': skn}}}
    return tree


def qy7(version='14/04/12/01'):
    return {'VER_INFO': {'HDD_INFO.TXT': b'QSD-302-100\r\nQSD-357-101\r\n02-140300-00\r\nSDC08-EVEUR\r\n14-06\r\n'},
            'MAPAL001': {'B28R070R.DAT': stamp(version) + b'\0' * 60}}
