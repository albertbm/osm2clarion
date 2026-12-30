#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Replace one country's whole area tree (ICODE001.DAT, ICADMnnn.DAT) with one built from a spec.

The country's subtree is written anew, so every unit is as the spec has it (for Poland:
voivodeships, counties and gminas from the OSM boundaries' TERYT codes, settlements from
OSM place nodes inside each gmina, tree_osm.py). The other countries stay byte for byte.

- Lists are in the card's order: by name with a hyphen read as a space (every one of the
  2,875 lists under Poland on the 2011 card is in that order).
- Every language frame gets the same tree. The local frame carries the spec's names (the
  2011 card's local frame still calls gmina Wroclaw BRESLAU); another frame keeps its own
  name for a row the card had where it differs from the card's local name (VARSOVIE).
- Every file built from the tree reads the card's own files through a remap (moves.json,
  icode_remap.Remap): each old ladder goes to the new row that stands for it, matched by
  name level by level (same parent first, then anywhere in the grandparent, then by the
  children the two rows share), and an old row with no counterpart goes to its matched
  parent's first child, so a ladder keeps its depth.

The spec is nested: {name: {name: ... {name: [settlement names]}}}, one level per tier
under the country.

    icode_rebuild.py ICODE001.DAT OUT.DAT --iso 616 --spec spec.json [--icadm ICADM021.DAT OUT2]
                     [--moves-out moves.json] [--old-points POINT021.DAT]
    icode_rebuild.py CARD.img OUTDIR --iso 616 --spec spec.json     (the build's icode step)
"""
import collections
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format
import icode_tree

import icode_io as ic

LOCAL = 20


def order(name):
    """The card's list order: a hyphen sorts as a space."""
    return (name.replace('-', ' '), name)


def spec_rows(spec):
    """[(name, sub spec or None)] in card order; a list is the deepest level, each entry a
    name or [name, lat, lon] (a place of that name, whose coordinates go to moves.json)."""
    if isinstance(spec, dict):
        return sorted(spec.items(), key=lambda kv: order(kv[0]))
    return [(n, None) for n in sorted((e if isinstance(e, str) else e[0] for e in spec), key=order)]


def spec_points(spec):
    """{name: [positions, ...]} of a deepest-level list, in card order within a name: each entry's
    (lat, lon) pairs, its own first and then those of the namesakes merged into it."""
    out = collections.defaultdict(list)
    for e in spec:
        if not isinstance(e, str) and len(e) > 2 and e[1] is not None:
            out[e[0]].append(tuple((e[i], e[i + 1]) for i in range(1, len(e) - 1, 2)))
    return out


def old_tree(node):
    """{index: (name, subtree)} of a Node, recursively."""
    if node is None:
        return None
    return [(node.name(i), old_tree(sub)) for i, (_p, sub) in enumerate(node.kids)]


def names_under(tree, depth):
    """Names `depth` levels under a tree ({index: (name, sub)} lists)."""
    if tree is None:
        return set()
    if depth == 0:
        return {n for n, _s in tree}
    return set().union(*[names_under(s, depth - 1) for _n, s in tree]) if tree else set()


def words(name, twin=''):
    if twin and name.endswith(twin):
        name = name[:-len(twin)]
    return name.replace('-', ' ').split()


def match(old, new, prefix_old, prefix_new, pairs, scope=None, near=None, kept=True, twin=''):
    """Pair old rows with new rows under two matched parents; record (old ladder, new ladder,
    found) for every old row at every depth. An old row goes to, in this order: the new row
    of its name; a row of its name elsewhere in the grandparent (scope: [(new ladder prefix,
    new tree)] of the matched grandparent's children); a new row no old row has by name that
    shares its children or, failing that, its first word (renamed: SITKOWKA-NOWINY to
    NOWINY); near(old ladder, parent) (the nearest new row by coordinates: under the new
    parent where the old parent was found, anywhere where it is gone); the first row."""
    if old is None:
        return
    new = new or []
    by_name = {}
    for j, (n, _s) in enumerate(new):
        by_name.setdefault(n, j)
    taken = {by_name[n] for n, _s in old if n in by_name}
    free = [k for k in range(len(new)) if k not in taken]
    for i, (name, sub) in enumerate(old):
        lad_old = prefix_old + (i,)
        j = by_name.get(name)
        target, found = None, True
        if j is not None:
            target = (prefix_new + (j,), new[j][1])
        elif scope:
            hit = [(p + (k,), t[k][1]) for p, t in scope for k, (n, _s) in enumerate(t or []) if n == name]
            if hit:
                target = hit[0]
        if target is None and free:
            mine = names_under(sub, 0)
            best = max(free, key=lambda k: len(mine & names_under(new[k][1], 0)))
            if mine & names_under(new[best][1], 0):
                target = (prefix_new + (best,), new[best][1])
            else:
                first = [k for k in free if words(new[k][0], twin)[:1] == words(name, twin)[:1]]
                if first:
                    target = (prefix_new + (first[0],), new[first[0]][1])
        if target is None:
            found = False
            got = near(lad_old, prefix_new if kept and new else None) if near else None
            if got is not None:
                target = got
            elif new:
                target = (prefix_new + (0,), new[0][1])
            else:
                continue
        pairs.append((lad_old, target[0], found))
        sibs = [(prefix_new + (k,), s) for k, (_n, s) in enumerate(new)]
        if target[0][:-1] != prefix_new:
            sibs = None
        match(sub, target[1], lad_old, target[0], pairs, sibs, near, found and kept, twin)


def build_node(rows, deepest_at, depth, names_for, terminator=lambda lad: True):
    """A Node for spec rows at `depth` (1 = the country's children); names_for(ladder, names
    from the country down to the row) gives the name to write (another language's own name for a row the card had);
    terminator(ladder of the parent row) whether a deepest-level list carries its row-count
    terminator (the 2011 card leaves it out of 73 of Poland's 2,479 settlement lists, all of
    them one settlement named like its gmina; a new list gets it, as most have)."""
    def make(rows, depth, prefix, path=()):
        deepest = depth == deepest_at and terminator(prefix)
        packed, kids = [], []
        for k, (name, sub) in enumerate(rows):
            lad = prefix + (k,)
            child = make(spec_rows(sub), depth + 1, lad, path + (name,)) if sub is not None else None
            nm = clarion_format.list_text(names_for(lad, path + (name,))).encode('latin-1', 'replace')
            packed.append(ic.pack_row(nm, 0, 0, k, leaf=child is None))
            kids.append(child)
        raw = ic.pack_list(packed, 0, deepest)
        off, ks = 0, []
        for p, child in zip(packed, kids):
            ks.append([off, child])
            off += len(p)
        return icode_tree.Node(raw, ks)
    return make(rows, depth, ())


def new_points(spec, ordinal):
    """{ladder: ((lat, lon), ...)} of the deepest rows the spec gives coordinates for."""
    out = {}

    def walk(spec, prefix):
        if isinstance(spec, dict):
            for k, (_n, sub) in enumerate(spec_rows(spec)):
                walk(sub, prefix + (k,))
            return
        pts, seen = spec_points(spec), collections.Counter()
        for k, (n, _s) in enumerate(spec_rows(spec)):
            if seen[n] < len(pts.get(n, ())):
                out[prefix + (k,)] = pts[n][seen[n]]
            seen[n] += 1
    walk(spec, (ordinal,))
    return out


def rebuild(d, ordinal, spec, nlabels, old_points=None, twin=''):
    """(new bytes, pairs, new tree): the country's subtree replaced in every area frame; pairs
    [(old ladder, new ladder, by name)] from the local frame. old_points {old ladder:
    (lat, lon)} sends an old row with no counterpart to the nearest new row with coordinates."""
    spec = dict(spec)
    own = spec.pop('_names', None)        # [[names path, {frame language: name}]] from OSM
    own = None if own is None else {tuple(p): {int(k): v for k, v in t.items()} for p, t in own}
    spell = {tuple(p): d for p, d in spec.pop('_spell', [])}   # names path: ŁÓDŹ for LODZ
    rows = spec_rows(spec)
    places = new_points(spec, ordinal)
    pts = {lad: p[0] for lad, p in places.items()}      # a row's own position, for matching old rows

    under = collections.defaultdict(list)
    for lad, ll in pts.items():
        under[lad[:-1]].append((lad, ll))
    grid = collections.defaultdict(list)          # new rows with coordinates by 0.1 degree cell
    for lad, (la, lo) in pts.items():
        grid[(int(la * 10), int(lo * 10))].append((la, lo, lad))

    def near(lad_old, parent):
        if not old_points or lad_old not in old_points:
            return None
        la, lo = old_points[lad_old]
        k = math.cos(math.radians(la))          # a degree of longitude in degrees of latitude, here
        if parent is not None:
            got = [((la - p) ** 2 + ((lo - q) * k) ** 2, lad) for lad, (p, q) in under.get(parent, ())]
            return (min(got)[1], None) if got else None
        for r in range(1, 6):
            cells = [(int(la * 10) + a, int(lo * 10) + b) for a in range(-r, r + 1) for b in range(-r, r + 1)]
            got = [((la - p) ** 2 + ((lo - q) * k) ** 2, lad) for c in cells for p, q, lad in grid.get(c, ())]
            if got:
                lad = min(got)[1]
                return lad, None
        return None

    def tree_of(rows):
        return [(n, tree_of(spec_rows(s)) if s is not None else None) for n, s in rows]
    new_tree = tree_of(rows)
    frames = icode_tree.area_frames(d)
    _e, _l, base, _t = next((f for f in frames if f[1] == LOCAL), frames[0])
    top = icode_tree.frame_tree(d, base)
    pn, pi = icode_tree.country(top, ordinal)
    pairs = []
    match(old_tree(pn.kids[pi][1]), new_tree, (ordinal,), (ordinal,), pairs, near=near, twin=twin)
    old_local = pn.kids[pi][1]

    def local_name(lad):
        node, nm = old_local, None
        for k in lad[1:]:
            nm, node = node.name(k), node.kids[k][1]
        return nm
    back = {}
    for o, n, named in pairs:
        if named:
            back.setdefault(n, o)

    def edit(top, lang):
        pn, pi = icode_tree.country(top, ordinal)
        old = pn.kids[pi][1]

        def name_at(lad):
            node, nm = old, None
            for k in lad[1:]:
                if node is None or k >= len(node.kids):
                    return None
                nm, node = node.name(k), node.kids[k][1]
            return nm

        def names_for(lad, path):
            # the local frame has today's names; another frame the spec's own name for the
            # row (OSM name:de and the like: BRESLAU, VARSOVIE), else the local one. A spec
            # without such names keeps each frame's own name for a row the card had where
            # it differs from the card's local one
            name = path[-1]
            if clarion_format.LIST_LETTERS:
                # a frame with no name of its own for the row shows the local one, letters and all
                name = spell.get(path, name)
            if own is not None:
                return name if lang == LOCAL else own.get(path, {}).get(lang, name)
            o = back.get((ordinal,) + lad)
            if o is None or lang == LOCAL:
                return name
            theirs = name_at(o)
            return theirs if theirs and theirs != local_name(o) else name
        def terminator(lad):
            o = back.get((ordinal,) + lad)
            if o is None:
                return True
            node = old
            for k in o[1:]:
                node = node.kids[k][1]
            return node is None or node.deepest()
        pn.kids[pi][1] = build_node(rows, nlabels - 1, 1, names_for, terminator)
        pn.set_sub(pi, pn.kids[pi][1])
    return icode_tree.edit_frames(d, edit), pairs, (new_tree, places, own, spell)


def moves_json(pairs, new, ordinal):
    """moves.json for a rebuilt tree: every old ladder's new one, and every new row with the
    coordinates the spec gave (the POINT build writes the ADM names and settlements from it)."""
    new_tree, pts, own, spell = new
    rows, names, shown = [], [], []

    def walk(t, prefix, path):
        for k, (n, s) in enumerate(t or []):
            lad = prefix + (k,)
            rows.append([list(lad), n] + [v for ll in pts.get(lad, ()) for v in ll])
            if clarion_format.LIST_LETTERS and path + (n,) in spell:      # without it moves.json is as before
                shown.append([list(lad), spell[path + (n,)]])
            if own and own.get(path + (n,)):
                names.append([list(lad), own[path + (n,)]])
            walk(s, lad, path + (n,))
    walk(new_tree, (ordinal,), ())
    return {'remap': [[list(o), list(n)] for o, n, _ in pairs],
            'unmatched': [list(o) for o, _n, named in pairs if not named], 'tree': rows,
            **({'own_names': names} if own is not None else {}), **({'spell': shown} if shown else {})}


def settlement_points(point):
    """{ladder: (lat, lon)} of the settlement records of a POINTnnn.DAT."""
    from build_point import point_ll

    import point_v5
    out = {}
    for r in point_v5.Point(point).names:
        f = point_v5.parse_name_record(r)
        if f['category'] == point_v5.SETTLEMENT:
            out.setdefault(tuple(f['levels']), point_ll(f['lat'], f['lon'], f['xw'] & 0x7ff, f['y']))
    return out


def report(pairs):
    st = collections.Counter((len(o), named) for o, _n, named in pairs)
    for (depth, named), n in sorted(st.items()):
        print('depth %d: %d rows %s' % (depth, n, 'matched by name or children' if named else 'with no counterpart'))


def from_card(img, outdir, iso, spec, twin=''):
    """The build's icode step: the card's ICODE001.DAT and ICADMnnn.DAT rebuilt, written to
    outdir as the card stores them, with card.json and moves.json; the old rows with no
    counterpart are placed by the card's own POINTnnn.DAT settlements. The card's
    ZCODEnnn.DAT (postcode search) is written with its ladders in the new tree."""
    import card_pack
    import fatread

    def read(fs, name):
        try:
            return fs.read('/REFER001/' + name), False
        except FileNotFoundError:
            return card_pack.unwrap(fs.read('/REFER001/%s.cmp' % name), fs.read('/REFER001/%s.ind' % name)), True
    with fatread.Fat32(img) as fs:
        d, packed = read(fs, 'ICODE001.DAT')
        ordinal = ic.iso_ordinal(d, iso)
        names = {'ICODE001.DAT': (d, packed), 'ICADM%03d.DAT' % (ordinal + 1): read(fs, 'ICADM%03d.DAT' % (ordinal + 1))}
        point = read(fs, 'POINT%03d.DAT' % (ordinal + 1))[0]
        try:
            zcode = read(fs, 'ZCODE%03d.DAT' % (ordinal + 1))
        except FileNotFoundError:
            zcode = None
    nlabels = len(ic.iso_entry(d, ordinal)[1])
    old_points = settlement_points(point)
    os.makedirs(outdir, exist_ok=True)
    files, index = {}, {}

    def put(name, new, packed):
        with open(os.path.join(outdir, name), 'wb') as f:
            f.write(new)
        index['REFER001:' + name] = len(new)
        if not packed:
            files['REFER001/' + name] = name
            return
        for x, part in zip(('cmp', 'ind'), card_pack.wrap(new)):
            with open(os.path.join(outdir, '%s.%s' % (name, x)), 'wb') as f:
                f.write(part)
            files['REFER001/%s.%s' % (name, x)] = '%s.%s' % (name, x)
    for name, (blob, packed) in names.items():
        new, pairs, tree = rebuild(blob, ordinal, spec, nlabels, old_points, twin)
        if name == 'ICODE001.DAT':
            report(pairs)
            with open(os.path.join(outdir, 'moves.json'), 'w') as f:
                json.dump(moves_json(pairs, tree, ordinal), f)
        put(name, new, packed)
    if zcode is not None:
        # the postcode search names rows of the tree too: its ladders go the way the
        # streets' do (a municipality-wide code keeps the nameless entry past the rows)
        import zcode_io
        from icode_remap import Remap, child_counts, remap_ladder, tree_counts
        with open(os.path.join(outdir, 'moves.json')) as f:
            m = json.load(f)
        r = Remap(m['remap'], m['tree'])
        old_counts, new_counts = child_counts(d, ordinal, nlabels), tree_counts(r)
        name = 'ZCODE%03d.DAT' % (ordinal + 1)
        try:
            remapped = zcode_io.remap(zcode[0], lambda lad: remap_ladder(r, lad, old_counts, new_counts))
        except ValueError as e:
            print('leaving %s as it is on the card: %s' % (name, e))
        else:
            put(name, remapped, zcode[1])
    with open(os.path.join(outdir, 'card.json'), 'w') as f:
        json.dump(dict(files=files, index=index), f, indent=1)
    return 0


def is_card(path):
    """A card image (a partition table: the boot signature and a partition in its first
    sector, which fatread opens), not an ICODE001.DAT, whatever the file is called."""
    with open(path, 'rb') as f:
        b = f.read(512)
    if len(b) < 512 or b[510:512] != b'\x55\xaa':
        return False
    return any(b[446 + 16 * i + 4] and int.from_bytes(b[446 + 16 * i + 12:446 + 16 * i + 16], 'little') for i in range(4))


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('icode')
    ap.add_argument('out')
    ap.add_argument('--iso', type=int)
    ap.add_argument('--spec')
    ap.add_argument('--icadm', nargs=2, metavar=('IN', 'OUT'))
    ap.add_argument('--moves-out', help='write moves.json here')
    ap.add_argument('--twin-suffix', default='', help="[addr.tree] twin.suffix: left out of a name when rows are matched by their first word")
    ap.add_argument('--old-points', help="the card's POINTnnn.DAT: its settlements' coordinates place an old row with no counterpart")
    a = ap.parse_args(argv)
    if is_card(a.icode):
        return from_card(a.icode, a.out, a.iso, json.load(open(a.spec)), a.twin_suffix)
    d = open(a.icode, 'rb').read()
    ordinal = ic.iso_ordinal(d, a.iso)
    nlabels = len(ic.iso_entry(d, ordinal)[1])
    spec = json.load(open(a.spec))
    old_points = settlement_points(open(a.old_points, 'rb').read()) if a.old_points else None
    new, pairs, tree = rebuild(d, ordinal, spec, nlabels, old_points, a.twin_suffix)
    open(a.out, 'wb').write(new)
    if a.icadm:
        adm, _p, _t = rebuild(open(a.icadm[0], 'rb').read(), ordinal, spec, nlabels, old_points, a.twin_suffix)
        open(a.icadm[1], 'wb').write(adm)
    report(pairs)
    if a.moves_out:
        json.dump(moves_json(pairs, tree, ordinal), open(a.moves_out, 'w'))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
