#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply the cameras and the optional [dealer] to a generated BUILD_DIR, write them onto
CARD.img and refresh DRSTR: every camera the cards step extracted (camera_write.py) and,
for a dealer, a road-tile icon (poi_badge.py), a building-scale icon (house_badge.py) and a
POINT record anchored on ADDRE (point_add.py).

    poi_apply.py --config PATH BUILD_DIR CARD.img OUT_DIR
"""
import argparse
import hashlib
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import camera_write  # noqa: E402
import house_badge  # noqa: E402
import point_add  # noqa: E402
import poi_badge  # noqa: E402
from card_pack import wrap  # noqa: E402
from fatedit import Editor  # noqa: E402
import drstr_refresh  # noqa: E402


def sha(path):
    return hashlib.sha256(open(path, 'rb').read()).hexdigest()


def pos_arg(t):
    return ','.join(str(x) for x in t)


def run(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--config', required=False, help='build config (default: $O2C_CONFIG)')
    ap.add_argument('build_dir')
    ap.add_argument('card')
    ap.add_argument('out_dir')
    a = ap.parse_args(argv)
    cfg_path = a.config or os.environ.get('O2C_CONFIG')
    if not cfg_path:
        raise SystemExit('poi_apply.py needs --config PATH (or $O2C_CONFIG)')
    config = json.load(open(os.path.expanduser(cfg_path)))
    dealer = config.get('dealer')
    road_tiles = config['road_tiles']

    B, img, out = a.build_dir, a.card, a.out_dir
    os.makedirs(out, exist_ok=True)
    # a tile left in cam_out by an earlier build must not reach this card
    for d in ('cam_in', 'cam_out', 'dealer_out'):
        shutil.rmtree(os.path.join(out, d), ignore_errors=True)

    # 1: dealer/POI icon onto the road tile holding the dealer address
    badge_out = None
    if dealer:
        rd_in = B + '/rd/%s.DAT' % dealer['road_tile']
        badge_out = out + '/%s.badge.DAT' % dealer['road_tile']
        poi_badge.main([rd_in, badge_out, '--icon', dealer['icon'],
                        '--pos', pos_arg(dealer['tile_l1']), '--pos', pos_arg(dealer['tile_l2'])])
    else:
        print('no [dealer]: no dealer icon or POINT record')

    # 2: every OSM camera, at level 1 and level 2, over every road tile the build touches
    # (camera_write.py: several can share a parcel). The dealer tile goes in badged;
    # the rest go in as rd_build left them.
    cam_in, cam_out = out + '/cam_in', out + '/cam_out'
    os.makedirs(cam_in, exist_ok=True)
    if badge_out is not None:
        shutil.copy(badge_out, cam_in + '/%s.DAT' % dealer['road_tile'])
    for name in road_tiles:
        if not dealer or name != dealer['road_tile']:
            shutil.copy(B + '/rd/%s.DAT' % name, cam_in + '/%s.DAT' % name)
    cameras = []
    if config.get('cameras', True):
        cam_file = os.path.join(B, 'osm', 'cameras.json')
        if not os.path.exists(cam_file):
            raise SystemExit('no %s: the cards step extracts the cameras' % cam_file)
        with open(os.path.join(B, 'roads', 'roads.json')) as f:
            roads = json.load(f)
        cameras, filled = camera_write.load_cameras(cam_file, roads, config.get('speed_unit', 'km/h'))
        for cid, how in filled.items():
            print('camera %s: %d km/h, %s speed of %s %s (way %d, %.1f m)' % (
                cid, how['kmh'], how['source'], how['hw'], how['name'] or '(no name)', how['way'], how['metres']))
        print('cameras: %d, %d with a speed from their road, %d of those the class default' % (
            len(cameras), len(filled), sum(1 for h in filled.values() if h['source'] == 'class default')))
    else:
        print('[build] cameras = false: no camera icons')
    report, missing = camera_write.write_cameras(cameras, cam_in, cam_out)
    assert not missing, 'camera(s) outside the built tiles: %r' % missing
    final_tiles = {}
    for name, src in camera_write.sources(road_tiles, report, cam_in, cam_out).items():
        final_tiles[name] = out + '/%s.final.DAT' % name
        shutil.copy(src, final_tiles[name])
    print('cameras placed:', {cid: len(hits) for cid, hits in report.items()})

    placed = None
    if dealer:
        # 3: building-scale icon
        house_in = B + '/house/' + dealer['house_cell'] + '.DAT'
        house_out = out + '/' + dealer['house_cell'] + '.final.DAT'
        house_badge.main([house_in, house_out, '--lon', str(dealer['lon']), '--lat', str(dealer['lat']),
                          '--icon', dealer['icon']])

        # 4: dealer POINT record, ADDRE-anchored
        point_plain = B + '/addr/POINT001.DAT'
        addre_plain = B + '/addr/ADDRE001.DAT'
        pcmp, pind = wrap(open(point_plain, 'rb').read())
        acmp, aind = wrap(open(addre_plain, 'rb').read())
        open(out + '/POINT001.in.cmp', 'wb').write(pcmp)
        open(out + '/POINT001.in.ind', 'wb').write(pind)
        open(out + '/ADDRE001.cmp', 'wb').write(acmp)
        open(out + '/ADDRE001.ind', 'wb').write(aind)
        dealer_out = out + '/dealer_out'
        os.makedirs(dealer_out, exist_ok=True)
        point_add.main([out + '/POINT001.in.cmp', out + '/POINT001.in.ind', dealer_out,
                        str(dealer['lat']), str(dealer['lon']),
                        '--category', str(dealer['category']), '--name', dealer['name'],
                        '--street', dealer['street'], '--town', dealer['town'], '--house', dealer['house'],
                        '--addre', out + '/ADDRE001.cmp', out + '/ADDRE001.ind', '--data-id', '1'])
        placed = (house_out, dealer_out)

    # 5: write onto the card
    point_size = None
    ed = Editor(img)
    for name, path in final_tiles.items():
        ed.write('MAPAL001', '%s.DAT' % name, open(path, 'rb').read())
    if placed is not None:
        house_out, dealer_out = placed
        point_size = os.path.getsize(dealer_out + '/POINT001.DAT')
        ed.write('HOUSE001', dealer['house_cell'] + '.DAT', open(house_out, 'rb').read())
        ed.write('REFER001', 'POINT001.DAT.cmp', open(dealer_out + '/POINT001.DAT.cmp', 'rb').read())
        ed.write('REFER001', 'POINT001.DAT.ind', open(dealer_out + '/POINT001.DAT.ind', 'rb').read())
    ed.close()

    # 6: refresh DRSTR for every changed entry
    refresh: dict[tuple[str, str], int | None] = {('MAPAL001', '%s.DAT' % name): None for name in final_tiles}
    shown = list(final_tiles.values())
    if placed is not None:
        house_out, dealer_out = placed
        refresh[('HOUSE001', dealer['house_cell'] + '.DAT')] = None
        refresh[('REFER001', 'POINT001.DAT')] = point_size
        shown += [house_out, dealer_out + '/POINT001.DAT.cmp', dealer_out + '/POINT001.DAT.ind']
    sizes, free = drstr_refresh.refresh(img, refresh)
    # build.py records these in the manifest
    with open(os.path.join(out, 'applied.json'), 'w') as f:
        json.dump(dict(cameras=len(cameras), dealer='yes' if dealer else 'no'), f)
    print('drstr refreshed:', sizes, 'free', free)
    for p in shown:
        print(sha(p), p)


if __name__ == '__main__':
    run(sys.argv[1:])
