#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One country's charging stations (REFER002/POINT<nnn>.DAT, X08-02) from OSM.

The unit lists charging stations from REFER002, a layer apart from the POI search: one
POINT file per country that has any, and COORD001.DAT with a bounding box per file. A
country the card has no file for (Poland on the 2011 card) gets both: the file, with its
frames laid out as ev_point reads the factory's, and its entry in COORD001.

A station keeps its own position. Its references are the nearest link in its level-1
parcel or the eight around it, as a settlement's are in build_point; one with no road
within ROAD_M of it is left out, so a station is written only where the tiles were
rebuilt. Its ladder is that of the nearest record in the card's POI file of the country.
The header, the nearby table's head and the definition region are those of the card's
first REFER002 POINT file.

Where the card has the country's file already, the stations of it outside the rebuilt
cells (--tiles) stay as the card has them; those inside a rebuilt cell go, because the
strip step took their roads, and the OSM stations stand in. So an area build of one region
keeps the rest of the country's stations. extract_ev.py --relations keeps a station across
the border out.

QY7 cards from 2014 use a short form (ev_point) with its own place numbers, and name only the
places that have a station. There a new station takes the ladder of the nearest station the
card has in the rebuilt cells and goes into that one's file, so one near a border can land in
the neighbour's. Every file with a station in those cells is written again without them:
other countries' stations go too, because their roads are gone. A country with no station
file is not added.

    build_ev.py OUTDIR --profile NAME --card CARD.img --stations STATIONS.json --tiles TILE.DAT ...

Writes POINT<ordinal + 1>.DAT, COORD001.DAT and card.json naming what goes on the card.
"""
import argparse
import collections
import json
import math
import struct
import sys
import zlib
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'addr'))
import addre_io  # noqa: E402
import clarion_profile  # noqa: E402
import ev_point  # noqa: E402
import fatread  # noqa: E402
import icode_io  # noqa: E402
import point_v5  # noqa: E402
import poi_point  # noqa: E402
from phone_number import phone_text  # noqa: E402
from build_inter import card_file  # noqa: E402
from addr_resolve import code_rc  # noqa: E402
from build_point import Ladders, StreetLadders, link_refs, point_ll  # noqa: E402

NAME_MAX, STREET_MAX = 46, 40
# Plug codes as the unit names them (leaf-hu-emulator, Charging Station Info): 0x0601 Quick
# charge, 0x8697-0x8699 Domestic connector, 0x86ff 3-pin blue industrial connector. A
# station with a quick plug has detailed code 0x205, with both kinds 0x215, and draws the
# quick-charger icon.
PLUG_NORMAL, PLUG_QUICK = 0x8698, 0x0601
FEE = {False: 1, True: 2, None: 3}      # Charge-free, Charged, not said
COORD_AT, COORD_HEAD, COORD_ENTRY = 0x1000, 10, 14
ROAD_M = 300        # a station further than this from every rebuilt road is left out


def extended(quick, normal, fee, always):
    """The extended string: 'class fee;' per plug class (1 quick, 3 normal), then six marks.
    The unit shows the fee per class and, for &1, Open 24 hours: Yes; &3 shows nothing. No
    factory string has a value after one of the other five marks."""
    groups = ['1 %d;' % FEE[fee]] * bool(quick) + ['3 %d;' % FEE[fee]] * bool(normal)
    return (''.join(groups) + '@;*;&%d;!;%%;?' % (1 if always else 3)).encode('ascii')


def latin(s, limit):
    """Upper-case Latin-1 as the factory stores names, cut at a word where it is too long."""
    s = s.translate({0x2013: '-', 0x2014: '-', 0x2018: "'", 0x2019: "'", 0x201c: '"', 0x201d: '"', 0x2026: '...'})
    t = point_v5.facility_text(' '.join(s.upper().split()))
    if t is None:
        return None
    t = t.replace(b'@', b' ')
    if len(t) > limit:
        t = t[:limit + 1].rsplit(b' ', 1)[0][:limit]
    return t.strip()


def near_road(tile_recs, la, lo, x, y, lat):
    """(metres, refs, parcel code of the link) of the nearest link in the point's parcel or the
    eight around it; None when none has a road."""
    got = link_refs(tile_recs, la, lo, x, y, lat, around=True)
    if got is None:
        return None
    refs, fx, fy, code = got
    here, there = code_rc(la, lo), code_rc(*code)
    if here is None or there is None:
        return None
    (row, col), (frow, fcol) = here, there
    mx, my = poi_point.parcel_metres(lat)
    return math.hypot(((fcol - col) * 2048 + fx - x) * mx, ((frow - row) * 2048 + fy - y) * my), refs, code


def plug_words(quick, normal, code=PLUG_NORMAL):
    groups = [(PLUG_QUICK, quick)] * bool(quick) + [(code, normal)] * bool(normal)
    return struct.pack('>H', len(groups)) + b''.join(struct.pack('>HH', code, n) for code, n in groups)


def build(template, ladder, stations, tile_recs, area, old=None, boxes=()):
    """(the new content, the stats, the stations skipped). old is the card's own file of the
    country, where it has one: its stations outside the rebuilt cells' (lon0, lat0, lon1, lat1)
    boxes are kept."""
    st, skipped, recs = collections.Counter(), [], []
    short = bool(getattr(template, 'names', None)) and template.names[0][10] == 0
    for r in (old.names if old is not None else ()):
        f = ev_point.parse_station(r)
        lat, lon = point_ll(f['lat'], f['lon'], f['xw'] & 0x7ff, f['y'])
        if any(a <= lon < c and b <= lat < d for a, b, c, d in boxes):
            st["the card's stations in the rebuilt cells, replaced"] += 1
            continue
        if old is not None:
            recs.append((f, old.infos[f['info']], r))
        st["the card's stations outside the rebuilt cells, kept"] += 1
    for s in stations:
        la, lo, y, x = addre_io.parcel_point(s['lat'], s['lon'])
        got = near_road(tile_recs, la, lo, x, y, s['lat'])
        if got is None or got[0] > ROAD_M:
            skipped.append(dict(id=s['id'], name=s['name'], why='no road within %d m' % ROAD_M))
            st['stations without a road within %d m' % ROAD_M] += 1
            continue
        _dist, refs, (gla, glo) = got
        if short:
            refs, gla, glo = (), None, None
        name = latin(s['name'], NAME_MAX)
        street = latin(s.get('street', ''), STREET_MAX)
        if name is None:
            name = b''
            st['names outside Latin-1 left empty'] += 1
        house = (s.get('housenumber') or '').upper()
        address = b''
        if street:
            address = (house.encode('ascii') if house.isascii() and len(house) <= 8 else b'') + b'@' + street
        if short:       # the card's addresses all have their @; a nameless station goes by its street
            name, address = name or street or b'CHARGING STATION', address or b'@'
        quick, normal = s['quick'], s['normal']
        detail = 0x215 if quick and normal else 0x205 if quick else 0x211
        post = (s.get('postcode') or '').encode('ascii', 'ignore')[:8]
        phone = phone_text(s.get('phone') or '') or b''
        info = ev_point.info_record(postcode=post, phone=phone, installed=name, plug=plug_words(quick, normal, 0x8694 if short else PLUG_NORMAL),
                                    extended=extended(quick, normal, s.get('fee'), s.get('always')))
        recs.append((ev_point.Station(name=name, levels=tuple(ladder(s['lat'], s['lon'])), detail=detail, lat=la, lon=lo,
                                      xw=0x800 | x, y=y, glat=gla, glon=glo, refs=tuple(refs), info=0, address=address,
                                      items=b'', arrival=0, parking=0, flags=0x0c), info, None))
        st['stations'] += 1
        st['with quick charging'] += bool(quick)
        st['named'] += bool(name)
    recs.sort(key=lambda t: (() if short else t[0]['levels'], t[0]['name'], t[0]['lat'], t[0]['lon'], t[0]['xw'], t[0]['y']))
    out = ev_point.Content()
    out.prefix, out.near_head, out.df, out.area = template.prefix, template.near_head, template.df, area
    # a kept station goes over as its stored bytes, with only its INFORMATION index changed
    out.names = [ev_point.station_record(**ev_point.with_info(f, i)) if raw is None else ev_point.reindexed(raw, i)
                 for i, (f, _info, raw) in enumerate(recs)]
    out.infos = [info for _f, info, _raw in recs]
    out.rows = [ev_point.row(f['levels'], i, f['detail']) for i, (f, _info, _raw) in enumerate(recs)]
    out.near = [(i, f['lat'], f['lon'], f['xw'], f['y'], f['detail']) for i, (f, _info, _raw) in enumerate(recs)]
    return out, st, skipped


# the 2014 card counts 3 words at the end of the area table, others 4; the bytes are the same
def coord_tail(d):
    words, n = struct.unpack_from('>HH', d, COORD_AT + 2)
    return words * 2 - COORD_HEAD - COORD_ENTRY * n


def coord_areas(d):
    """[(area, (la0, lo0, la1, lo1))] of a REFER002 COORD001.DAT."""
    _z, words, n, ew, _z2 = struct.unpack_from('>5H', d, COORD_AT)
    if ew * 2 != COORD_ENTRY or coord_tail(d) not in (6, 8):
        raise ev_point.OtherForm('COORD001.DAT says %d words for %d entries of %d words; the cards read here have %d or %d'
                                 % (words, n, ew, *((COORD_HEAD + COORD_ENTRY * n + t) // 2 for t in (6, 8))))
    out = []
    for i in range(n):
        o = COORD_AT + COORD_HEAD + COORD_ENTRY * i
        mask = int.from_bytes(d[o:o + 6], 'big')
        assert bin(mask).count('1') == 1, hex(mask)
        out.append((48 - mask.bit_length(), struct.unpack_from('>4H', d, o + 6)))
    return out


def coord_with(d, area, box):
    """COORD001.DAT with the area's entry set: one bit per area, counted from the top of
    six bytes, and the corners of its box as parcel codes; the entries are in area order."""
    areas, tail = dict(coord_areas(d)), coord_tail(d)
    areas[area] = box
    body = b''.join((1 << 47 - a).to_bytes(6, 'big') + struct.pack('>4H', *areas[a]) for a in sorted(areas))
    words = (COORD_HEAD + len(body) + tail) // 2
    blob = struct.pack('>5H', 0, words, len(areas), COORD_ENTRY // 2, 0) + body + struct.pack('>HHI', 0, words, 0)[:tail]
    room = -(-struct.unpack_from('>H', d, COORD_AT + 2)[0] * 2 // addre_io.ALIGN) * addre_io.ALIGN
    assert len(blob) <= room and COORD_AT + room <= len(d), 'the area table outgrows its block'
    out = bytearray(d)
    out[COORD_AT:COORD_AT + room] = blob + b'\0' * (room - len(blob))
    return bytes(out)


def short_main(a, P, name, own, other, coord, stations, tile_recs):
    """The step on a card of the short form. A new station goes into the file of the card station
    it takes its ladder from: Northern Ireland is in the United Kingdom's."""
    if own is None:
        raise SystemExit('the card has no REFER002 file for this country to take the places from; '
                         'build without [build] ev on this card')
    boxes = [clarion_profile.cell_box(Path(t).name.split('.')[0]) for t in a.tiles]
    ev = {own.area: own}
    seeds = []
    for s in [own] + [ev_point.Stations(d) for d in other]:
        for r in s.names:
            f = ev_point.parse_station(r)
            lat, lon = point_ll(f['lat'], f['lon'], f['xw'] & 0x7ff, f['y'])
            if any(x0 <= lon < x1 and y0 <= lat < y1 for x0, y0, x1, y1 in boxes):
                ev[s.area] = s
                seeds.append((lat, lon, f['levels']))

    if stations and not seeds:
        raise SystemExit('the card has no charging station in the rebuilt cells to take a place from; '
                         'build without [build] ev on this card')

    def ladder(lat, lon):
        k = math.cos(math.radians(lat)) ** 2
        return min(seeds, key=lambda s: ((s[0] - lat) ** 2 + (s[1] - lon) ** 2 * k, s[2]))[2]

    share = {area: [] for area in ev}
    for s in stations:
        share[ladder(s['lat'], s['lon'])[0]].append(s)
    od = Path(a.outdir)
    od.mkdir(parents=True, exist_ok=True)
    files, index, missed = {}, {}, []
    for area, old in sorted(ev.items()):
        new, st, skipped = build(old, ladder, share[area], tile_recs, area, old, boxes)
        missed += skipped
        if not new.names:
            raise SystemExit('no station of area %d lands on a road of these tiles' % area)
        assert all(ev_point.parse_station(r)['levels'][0] == area for r in new.names)
        ev_point.check_form(new.names)
        out = ev_point.assemble(new, P.fmt.deflate)
        back = ev_point.Stations(out)
        assert (back.area, back.rows, back.names, back.infos, sorted(back.near)) == \
            (area, new.rows, new.names, new.infos, sorted(new.near))
        was = dict(coord_areas(coord))[area]
        pts = [(n[1], n[2]) for n in new.near]
        box = [min([was[0]] + [p[0] for p in pts]), min([was[1]] + [p[1] for p in pts]),
               max([was[2]] + [p[0] for p in pts]), max([was[3]] + [p[1] for p in pts])]
        coord = coord_with(coord, area, box)
        fn = 'POINT%03d.DAT' % (area + 1)
        assert area != own.area or fn == name
        (od / fn).write_bytes(out)
        files['REFER002/' + fn], index['REFER002:' + fn] = fn, len(out)
        print('%s: area %d; %s' % (fn, area, ', '.join('%s %d' % kv for kv in sorted(st.items()))))
        print('%s %d B, %d records' % (fn, len(out), len(new.names)))
    (od / 'COORD001.DAT').write_bytes(coord)
    files['REFER002/COORD001.DAT'], index['REFER002:COORD001.DAT'] = 'COORD001.DAT', len(coord)
    (od / 'card.json').write_text(json.dumps(dict(files=files, index=index), indent=1))
    (od / 'ev_skipped.json').write_text(json.dumps(missed, ensure_ascii=False, indent=1))
    print('COORD001.DAT lists %d areas' % len(coord_areas(coord)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('outdir')
    ap.add_argument('--profile', required=True)
    ap.add_argument('--card', required=True, help='the base card image')
    ap.add_argument('--stations', required=True, help="extract_ev.py's output")
    ap.add_argument('--tiles', nargs='+', required=True, help='the rebuilt level-1 tiles, named by their cell')
    ap.add_argument('--streets', help="the addr step's street_ladders.json (a tree written anew): the ladder of the nearest addresses")
    a = ap.parse_args()
    P = clarion_profile.load(a.profile)
    if not P.fmt.refer_v5:
        raise SystemExit('profile %s is format %s; this writes X08-02 files only' % (P.name, P.fmt.name))
    with fatread.Fat32(a.card) as fs:
        ic, _ = card_file(fs, '/REFER001/ICODE001.DAT')
        ordinal = icode_io.iso_ordinal(ic, P.country)
        name = 'POINT%03d.DAT' % (ordinal + 1)
        poi, _ = card_file(fs, '/REFER001/' + name)
        coord, _ = card_file(fs, '/REFER002/COORD001.DAT')
        have = sorted(p for p, sz, _c, _ in fs.walk() if sz is not None and p.startswith('/REFER002/POINT'))
        if not have:
            raise SystemExit('the card has no REFER002 POINT file to take the frame layout from')
        template, _ = card_file(fs, have[0])
        own = card_file(fs, '/REFER002/' + name)[0] if '/REFER002/' + name in have else None
        other = [card_file(fs, p)[0] for p in have if p != '/REFER002/' + name]
    # a form this cannot give back byte for byte is not built on
    try:
        coord_areas(coord)
        template, own = ev_point.Stations(template), ev_point.Stations(own) if own is not None else None
        for p in (template, own):
            if p is not None:
                ev_point.check_form(p.names)
    except (ev_point.OtherForm, AssertionError, struct.error, IndexError, zlib.error) as e:
        raise SystemExit("the card's REFER002 is not in a form this step writes (%s); "
                         'build without [build] ev on this card' % (e or type(e).__name__))
    fields = [point_v5.parse_name_record(r) for r in point_v5.Point(poi).names]
    stations = json.load(open(a.stations))
    tile_recs = poi_point.road_tile_records(a.tiles)
    poi_point.OWN = P.country
    if template.names[0][10] == 0:
        return short_main(a, P, name, own, other, coord, stations, tile_recs)
    ladders = StreetLadders(a.streets) if a.streets else Ladders(fields)
    new, st, skipped = build(template, ladders, stations, tile_recs, ordinal, own,
                             [clarion_profile.cell_box(Path(t).name.split('.')[0]) for t in a.tiles])
    if not new.names:
        raise SystemExit('no station lands on a road of these tiles')
    out = ev_point.assemble(new, P.fmt.deflate)
    back = ev_point.Stations(out)
    assert (back.area, back.rows, back.names, back.infos, sorted(back.near)) == \
        (ordinal, new.rows, new.names, new.infos, sorted(new.near))
    box = [f(v) for f, v in zip((min, min, max, max), zip(*[(x['lat'], x['lon'], x['lat'], x['lon']) for x in fields]
                                                           + [(n[1], n[2], n[1], n[2]) for n in new.near]))]
    coord_new = coord_with(coord, ordinal, box)

    od = Path(a.outdir)
    od.mkdir(parents=True, exist_ok=True)
    (od / name).write_bytes(out)
    (od / 'COORD001.DAT').write_bytes(coord_new)
    (od / 'card.json').write_text(json.dumps(dict(
        files={'REFER002/' + name: name, 'REFER002/COORD001.DAT': 'COORD001.DAT'},
        index={'REFER002:' + name: len(out), 'REFER002:COORD001.DAT': len(coord_new)}), indent=1))
    (od / 'ev_skipped.json').write_text(json.dumps(skipped, ensure_ascii=False, indent=1))
    print('%s: area %d; %s' % (name, ordinal, ', '.join('%s %d' % kv for kv in sorted(st.items()))))
    print('%s %d B, %d records; COORD001.DAT lists %d areas, box %s'
          % (name, len(out), len(new.names), len(coord_areas(coord_new)), ' '.join('%04x' % v for v in box)))


if __name__ == '__main__':
    main()
