#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check a setup before a build: tools, disk space, base card, OSM extract, optional inputs.

    build.py doctor [--profile NAME] [--base CARD.img] [--out OUT.img] [--work DIR] [--osm FILE]
                    [--area A,B] [--local FILE] [--unit ZE1[,ZE0]] [--max-age DAYS]

Takes the flags a build takes, and the same profile and local file, and runs nothing. Each check
prints one line, OK, WARN or FAIL. A WARN is a build that runs but loses something; a FAIL is a
build that stops or makes a card the unit refuses. Each WARN and FAIL has a line saying what to
do. The exit code is 1 when any check fails.

    --unit      the unit to check the base card against; read from --out (IS-001-ZE1-slug.img),
                else from the card
    --max-age   days before an OSM extract counts as old (default 90)
"""
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import time
import zlib
from typing import Any
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cardinfo

GIB = 1 << 30
OK, WARN, FAIL = 'OK', 'WARN', 'FAIL'
Result = namedtuple('Result', 'level name text fix', defaults=(None,))

# Measured: an Iceland build keeps about 1 GiB in its work dir, a Finland build (area mode, whole
# factory tiles copied in) 4.6 GiB. A profile with other needs sets [build] work_gb.
WORK_GIB = {'generate': 1.0, 'area': 4.6}
# What a card copy costs where the filesystem shares blocks with the base: only what is written.
SHARED_COPY = 2 * GIB
HEADROOM = 1 * GIB
SHARING_FS = ('apfs', 'btrfs', 'xfs')
MIN_PYTHON = (3, 12)
DEFAULT_MAX_AGE = 90
# a stock card, when the base does not exist yet and a size is needed anyway
GUESS_CARD = 16 * GIB
TOLERANCE = 0.1       # degrees an area's box may reach past the extract's


def human(n):
    return '%.1f GiB' % (n / GIB)


# ---- tools ------------------------------------------------------------------------------

def dep_problems(pins, version=None):
    """['shapely missing (pinned 2.2.0)', ...] for pinned libraries this interpreter lacks."""
    from importlib import metadata
    off = []
    for name, want in sorted(pins.items()):
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            have = None
        if have != want:
            off.append('%s %s (pinned %s)' % (name, have or 'missing', want))
    return off


def check_tools(pins, which=shutil.which, py=sys.version_info, uv_version=None):
    out = []
    uv = which('uv')
    if uv_version is None and uv:
        try:
            uv_version = subprocess.run([uv, '--version'], capture_output=True, text=True,
                                        timeout=10).stdout.split()[1]
        except (OSError, IndexError, subprocess.SubprocessError):
            uv_version = None
    pyv = '%d.%d.%d' % tuple(py[:3])
    if tuple(py[:2]) < MIN_PYTHON:
        out.append(Result(FAIL, 'python', 'Python %s is too old; the build needs %d.%d or newer' % (
            pyv, *MIN_PYTHON), 'Install uv (https://docs.astral.sh/uv/) and start with `uv run build.py doctor`; '
                               'it fetches the right Python.'))
    else:
        out.append(Result(OK, 'python', 'Python %s' % pyv))
    off = dep_problems(pins)
    if off:
        out.append(Result(FAIL, 'libraries', 'this Python has %s; another version can change the card\'s bytes' %
                          ', '.join(off),
                          'Run it as `uv run build.py ...`, which installs the versions in uv.lock.'
                          if uv else 'Install uv (https://docs.astral.sh/uv/), then run `uv run build.py ...`.'))
    else:
        out.append(Result(OK, 'libraries', 'pinned versions of %s' % ', '.join(sorted(pins))))
    if uv:
        out.append(Result(OK, 'uv', 'uv %s' % (uv_version or 'found')))
    else:
        out.append(Result(WARN, 'uv', 'uv is not installed; it sets up the right Python and libraries',
                          'Install it from https://docs.astral.sh/uv/ and run builds as `uv run build.py ...`.'))
    if sys.platform != 'win32' and not which('cp'):
        out.append(Result(FAIL, 'cp', 'cp is not on the path; the build copies the base card with it',
                          'Install the system file tools (coreutils).'))
    if not which('git'):
        out.append(Result(WARN, 'git', 'git is not installed; the card\'s manifest will not name the code version',
                          'Install git if you want builds you can trace back to a commit.'))
    return out


def check_consent_cmd(unit, cmd, required, which=shutil.which):
    """The consent tool a unit's build runs on the finished card."""
    if not cmd:
        if required:
            return [Result(FAIL, 'consent', 'unit %s needs a consent tool and the local file names none' % unit,
                           'Set consent_cmd under [units.%s] in your local file; the build stops without it.' % unit)]
        return []
    try:
        exe = os.path.expanduser(shlex.split(cmd)[0])
    except ValueError:
        exe = os.path.expanduser(cmd.split()[0])
    found = os.access(exe, os.X_OK) if os.sep in exe else bool(which(exe))
    if found:
        return [Result(OK, 'consent', 'unit %s runs %s' % (unit, os.path.basename(exe)))]
    return [Result(FAIL if required else WARN, 'consent', 'the consent tool for %s is not there: %s' % (unit, exe),
                   'Fix consent_cmd under [units.%s] in your local file, or install the tool.' % unit)]


# ---- disk space -------------------------------------------------------------------------

def mounts_from(text, system):
    """[(mount point, fs type)] from `mount` output (macOS) or /proc/mounts (Linux)."""
    out = []
    for line in text.splitlines():
        if system == 'Darwin':
            m = re.match(r'.+ on (.+) \((\w+)', line)
            if m:
                out.append((m.group(1), m.group(2)))
        else:
            parts = line.split()
            if len(parts) >= 3:
                out.append((parts[1].replace('\\040', ' '), parts[2]))
    return out


def fs_type(path, mounts):
    """The filesystem type holding path: the longest mount point that is a prefix of it."""
    path = os.path.realpath(path)
    best = ('', None)
    for mp, t in mounts:
        if (path == mp or path.startswith(mp.rstrip('/') + '/') or mp == '/') and len(mp) >= len(best[0]):
            best = (mp, t)
    return best[1]


def system_mounts():
    try:
        if sys.platform == 'darwin':
            return mounts_from(subprocess.run(['mount'], capture_output=True, text=True).stdout, 'Darwin')
        with open('/proc/mounts') as f:
            return mounts_from(f.read(), 'Linux')
    except OSError:
        return []


def nearest(path):
    """The path or its nearest parent that exists, so free space can be asked of a dir not made yet."""
    path = os.path.abspath(path)
    while not os.path.exists(path):
        path = os.path.dirname(path)
    return path


def disk_needs(mode, card_bytes, shares, work_gib, cards=1):
    """(bytes in the work dir, bytes in the output dir) for `cards` cards. A card copy in the
    output dir is the finished card; generate mode also parks two in-between copies in the work
    dir (the stage dir)."""
    copy = SHARED_COPY if shares else card_bytes
    stage = 2 * copy if mode == 'generate' else 0
    return cards * (int(work_gib * GIB) + stage), cards * copy


def check_out_dir(path):
    """The output folder exists or can be made: the nearest existing parent is a writable folder."""
    near = nearest(path)
    if os.path.isdir(near) and os.access(near, os.W_OK | os.X_OK):
        return [Result(OK, 'output dir', path if near == os.path.abspath(path) else '%s (made at build)' % path)]
    return [Result(FAIL, 'output dir', 'cannot make %s: %s is not a writable folder' % (path, near),
                   'Pick another --out.')]


def check_disk(mode, card_bytes, work, out_dir, shares, work_gib, cards=1, usage=shutil.disk_usage,
               device=lambda p: os.stat(p).st_dev):
    need_work, need_out = disk_needs(mode, card_bytes, shares, work_gib, cards)
    wp, op = nearest(work), nearest(out_dir)
    spots = [(wp, need_work, 'work dir')]
    if device(wp) == device(op):
        spots = [(wp, need_work + need_out, 'work and output dirs')]
    else:
        spots.append((op, need_out, 'output dir'))
    out = []
    for path, need, label in spots:
        free = usage(path).free
        what = 'about %s' % human(need)
        how = ('card copies share blocks with the base here, so only the written files count'
               if shares else 'each card copy is %s' % human(card_bytes))
        if free < need:
            out.append(Result(FAIL, 'disk space', '%s free for the %s, the build needs %s (%s)' % (
                human(free), label, what, how),
                'Free up space, or point --work and --out at a bigger drive. A Mac APFS drive, or btrfs or '
                'XFS on Linux, shares blocks between card copies and needs far less.'))
        elif free < need + HEADROOM:
            out.append(Result(WARN, 'disk space', '%s free for the %s, the build needs %s; that leaves little '
                              'room' % (human(free), label, what),
                              'Free a few GiB more so a failed run can be retried.'))
        else:
            out.append(Result(OK, 'disk space', '%s free for the %s, the build needs %s' % (human(free), label, what)))
    return out


# ---- base card --------------------------------------------------------------------------

def check_base(path, profile_format, units, unit=None, info=None, writable=None):
    """The base card: it reads as a card image, it is the series, generation and DATA VERSION
    the profile builds for, and it is not Japanese. `units` is the profile's [units] tables
    ({NAME: {'version': ..., 'app': ...}}), {} for a profile without them."""
    if not path:
        return [Result(FAIL, 'base card', 'no base card given',
                       'Pass --base IMAGE: a whole-card copy of the SD card from your own unit (README, "The base card").')]
    if not os.path.isfile(path):
        return [Result(FAIL, 'base card', '%s is not a file' % path,
                       'Make a whole-card copy of your unit\'s SD card with dd and pass it as --base (README, '
                       '"The base card").')]
    if info is None:
        try:
            info = cardinfo.read(path)
        except cardinfo.CardError as e:
            return [Result(FAIL, 'base card', str(e),
                           'Copy the whole device (for example /dev/rdisk4), not a partition, and not a '
                           'mounted folder.')]
    out = []
    name = os.path.basename(path)
    desc = '%s, %s%s, map %s' % (info.series, 'G%d ' % info.generation if info.generation else '',
                                  info.app_version and 'app .%s' % info.app_version or 'app version not stored',
                                  info.data_version or 'unknown')
    if info.japanese:
        return [Result(FAIL, 'base card', '%s is a Japanese card; those hold the map as one file and are not '
                       'supported' % name, 'Use a card from a European or North American unit.')]
    if not info.tiles:
        return [Result(FAIL, 'base card', '%s has no map tiles in MAPAL001' % name,
                       'This is not a map card, or the copy is damaged. Copy the card again.')]
    want = {'x08-03': 'QY8', 'x08-02': 'QY7'}.get(profile_format)
    if want and info.series != want:
        return [Result(FAIL, 'base card', '%s is a %s card, the profile builds for %s' % (name, info.series, want),
                       'Use a base card from a %s unit, or another profile.' % want)]
    known = {u: t for u, t in units.items() if u in cardinfo.UNIT_GENERATION}
    if unit is None and known:
        guess = info.units(known)
        if len(guess) == 1:
            unit = guess[0]
    if units:
        if unit is None:
            return [Result(FAIL, 'base card', '%s (%s) matches none of the profile\'s units (%s), or more than one' % (
                name, desc, ', '.join(units)), 'Pass --unit NAME to say which unit you build for.')]
        if unit not in units:
            return [Result(FAIL, 'base card', 'the profile has no unit %s (it has %s)' % (unit, ', '.join(units)),
                           'Pass --unit with one of those names.')]
        gen = cardinfo.UNIT_GENERATION.get(unit)
        if gen and info.generation and info.generation != gen:
            return [Result(FAIL, 'base card', '%s is generation G%d; unit %s is G%d' % (name, info.generation, unit, gen),
                           'The unit refuses a card from another software version. Use a base card copied from '
                           'a %s unit.' % unit)]
        v = units[unit].get('version')
        if v and info.data_version and info.data_version != v:
            return [Result(FAIL, 'base card', '%s carries map version %s; the profile builds %s for %s' % (
                name, info.data_version, v, unit),
                'The unit checks the map version against its own memory and refuses a mismatch. Use a base '
                'card that came from a %s unit with version %s.' % (unit, v))]
        app = units[unit].get('app')
        if app and info.app and info.app != app:
            return [Result(FAIL, 'base card', '%s runs app %s; the profile expects %s for %s' % (
                name, info.app, app, unit),
                'The unit refuses a card whose app version differs from its own. Use a base card from your '
                'own unit.')]
    note = '; the unit refuses another app version, so use a card from your own unit' \
        if info.app and not (unit and units.get(unit, {}).get('app')) else ''
    out.append(Result(OK, 'base card', '%s: %s%s%s' % (name, desc, ', for unit %s' % unit if unit else '', note)))
    if not info.stock_size:
        out.append(Result(WARN, 'card size', 'the image is %.1f GiB; a stock %s card is %s' % (
            info.gib, info.series, '%d to %d GiB' % cardinfo.STOCK_GIB.get(info.series or '', (14.0, 16.0))),
            'Make sure the file is a copy of the whole card, not of one partition.'))
    if info.free_bytes is not None and info.free_bytes < 256 << 20:
        out.append(Result(WARN, 'card space', 'the base card has %d MiB free; the new map has to fit' % (
            info.free_bytes >> 20), 'A generate-mode build replaces the old map, so this is fine there. '
                                    'In area mode, expect the build to stop if the map grows.'))
    if writable is None:
        writable = os.access(path, os.W_OK)
    if writable:
        out.append(Result(WARN, 'base card', 'the base image is writable; the build only reads it',
                          'Run `chmod a-w %s` so nothing changes it by accident.' % path))
    return out


# ---- OSM extract ------------------------------------------------------------------------

def _varint(b, i):
    n = shift = 0
    while True:
        c = b[i]
        i += 1
        n |= (c & 0x7f) << shift
        if c < 0x80:
            return n, i
        shift += 7


def _fields(b):
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(b, i)
        elif wire == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        elif wire == 1:
            v, i = b[i:i + 8], i + 8
        elif wire == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError('wire type %d' % wire)
        yield num, v


def _zigzag(n):
    return (n >> 1) ^ -(n & 1)


def pbf_header(path):
    """{'bbox': (lon_min, lat_min, lon_max, lat_max) or None, 'timestamp': seconds or None} from the
    header block of an .osm.pbf; ValueError when the file is not one."""
    with open(path, 'rb') as f:
        raw = f.read(4)
        if len(raw) < 4:
            raise ValueError('empty file')
        n = struct.unpack('>I', raw)[0]
        if n > 1 << 16:
            raise ValueError('no PBF header')
        bh = dict(_fields(f.read(n)))
        if bh.get(1) != b'OSMHeader':
            raise ValueError('first block is not an OSM header')
        size = bh.get(3)
        if not isinstance(size, int):
            raise ValueError('bad header size')
        blob = dict(_fields(f.read(size)))
    data = blob[1] if 1 in blob else zlib.decompress(blob[3])
    out: dict[str, Any] = {'bbox': None, 'timestamp': None}
    for num, v in _fields(data):
        if num == 1:
            b = {k: _zigzag(x) * 1e-9 for k, x in _fields(v)}
            if len(b) == 4:
                out['bbox'] = (b[1], b[4], b[2], b[3])
        elif num == 32:
            if not isinstance(v, int):
                raise ValueError('bad header timestamp')
            out['timestamp'] = v
    return out


def norm_box(b):
    """(lon_min, lat_min, lon_max, lat_max) from a profile's list or lon_min/lat_min table."""
    if isinstance(b, dict):
        return (b['lon_min'], b['lat_min'], b['lon_max'], b['lat_max'])
    return tuple(b)


def outside(box, cover, tol=TOLERANCE):
    """True when box reaches more than tol degrees past cover."""
    return (box[0] < cover[0] - tol or box[1] < cover[1] - tol or box[2] > cover[2] + tol
            or box[3] > cover[3] + tol)


def check_osm(path, boxes, max_age: float = DEFAULT_MAX_AGE, now=None):
    """boxes: {area name: box}. The extract exists, is a PBF, is not old and covers the boxes."""
    if not path:
        return [Result(FAIL, 'OSM extract', 'no OSM extract named',
                       'Download your country from download.geofabrik.de and pass it as --osm FILE.osm.pbf, '
                       'or set `pbf` under [data] in your local file.')]
    if not os.path.isfile(path):
        return [Result(FAIL, 'OSM extract', '%s is not there' % path,
                       'Download your country from download.geofabrik.de (a .osm.pbf file) and pass it as --osm.')]
    try:
        h = pbf_header(path)
    except (OSError, ValueError, KeyError, zlib.error, struct.error, IndexError) as e:
        return [Result(FAIL, 'OSM extract', '%s is not a readable .osm.pbf (%s)' % (os.path.basename(path), e),
                       'Download the file again. It has to be the .osm.pbf form, not .osm.bz2 or .o5m.')]
    now = time.time() if now is None else now
    stamp = h['timestamp'] or os.path.getmtime(path)
    age = max(0, int((now - stamp) // 86400))
    out = []
    name = os.path.basename(path)
    if age > max_age:
        out.append(Result(WARN, 'OSM extract', '%s is %d days old; roads built since are missing' % (name, age),
                          'Download a fresh extract from download.geofabrik.de.'))
    else:
        out.append(Result(OK, 'OSM extract', '%s, %d days old' % (name, age)))
    cover = h['bbox']
    if cover is None:
        out.append(Result(WARN, 'OSM coverage', 'the extract names no bounding box, so its coverage was not checked',
                          'Use an extract from download.geofabrik.de, which states one.'))
    else:
        bad = [n for n, b in boxes.items() if outside(b, cover)]
        if bad:
            out.append(Result(FAIL, 'OSM coverage', 'the extract covers lon %.2f to %.2f, lat %.2f to %.2f; '
                              'area %s reaches outside it' % (cover[0], cover[2], cover[1], cover[3],
                                                              ', '.join(bad)),
                              'Roads outside the extract come out empty. Use the extract of the right country, '
                              'or build only the areas inside it with --area.'))
        else:
            out.append(Result(OK, 'OSM coverage', 'the extract covers %s' % (
                ', '.join(boxes) if boxes else 'the profile\'s region')))
    return out


# ---- optional inputs --------------------------------------------------------------------

def check_inputs(mode, data, addr_source=None, exists=os.path.exists):
    """data: {key: resolved path} of the profile's [data] table (with the local file over it)."""
    out = []
    need = mode == 'generate' or addr_source == 'register'
    for key, label, loss in (('addresses', 'address file', 'address search and house numbers'),
                             ('postcodes', 'postcode file', 'postcode search')):
        if key == 'postcodes' and mode != 'generate':
            continue
        p = data.get(key)
        if p and exists(p):
            out.append(Result(OK, label, os.path.basename(p)))
        elif mode == 'generate':
            out.append(Result(FAIL, label, '%s; the build stops at the addr step' % (
                '%s is not there' % p if p else 'no %s named in [data]' % label),
                'Set `%s` under [data] in your local file (docs/ADDRESS-IMPORT.md says where to get it).' % key))
        elif need:
            out.append(Result(WARN, label, '%s; without it the card has no %s' % (
                '%s is not there' % p if p else 'none named', loss), 'Set `%s` under [data] in your profile or local file, or pass --addresses.' % key
                if not p else 'Make the file (docs/ADDRESS-IMPORT.md) or fix the path under [data].'))
    for key, what in (('coast', 'coastline'), ('turns', 'turns file')):
        p = data.get(key)
        if p and not exists(p):
            out.append(Result(WARN, what, '%s is named but not there; the build makes it from the OSM extract, '
                              'which takes a few minutes longer' % p,
                              'Drop `%s` from [data], or point it at the file.' % key))
        elif p:
            out.append(Result(OK, what, os.path.basename(p)))
    return out


def check_local_inputs(local):
    """The local file's [data] keys, which a country build does not read; it reads cws_url and cws_apn."""
    keys = sorted(local.get('data', {}))
    if not keys:
        return []
    return [Result(WARN, 'local file', '[data] %s: a country build does not read these, it takes its inputs '
                   'from the profile' % ', '.join(keys),
                   'Set them in the profile, or pass --osm and --addresses to build.py.')]


def check_cws(cws_url):
    if cws_url:
        return [Result(OK, 'cws_url', 'set; the build writes it, so the card\'s CARWINGS update points at your server')]
    return [Result(WARN, 'cws_url', 'not set; the card\'s CARWINGS and charging-station update keeps pointing at '
                   'Nissan\'s server, which is gone',
                   'Set `cws_url` in your local file to a server you run. Skip this if you do not use that feature.')]


def check_cws_file(base, url, apn):
    """The cws step runs after the card is written, so a base that cannot take the value fails here."""
    if url is None and apn is None:
        return []
    import cws_sys
    try:
        cws_sys.write_card(base, url, apn, dry_run=True)
    except (SystemExit, OSError, ValueError, struct.error) as e:
        return [Result(FAIL, 'CWS_SYS', '%s; the build cannot write cws_url to this card' % e,
                       'Use a base card that holds PRIVATE/CWS/AP/CWS_SYS, fix the value, or take `cws_url` and '
                       '`cws_apn` out of the profile and the local file.')]
    return [Result(OK, 'CWS_SYS', 'the base card has the file the cws step writes')]


# ---- the command ------------------------------------------------------------------------

FLAGS = ('--profile', '--base', '--out', '--work', '--osm', '--area', '--local', '--unit', '--max-age')


def parse(argv):
    args, rest = {}, list(argv)
    for flag in FLAGS:
        if flag in rest:
            i = rest.index(flag)
            if i + 1 >= len(rest):
                raise SystemExit('%s needs a value' % flag)
            args[flag[2:]] = rest[i + 1]
            del rest[i:i + 2]
    if rest:
        raise SystemExit(__doc__)
    return args


def data_path(p, root):
    p = os.path.expanduser(p)
    return p if os.path.isabs(p) or '$' in p else os.path.join(root, p)


def area_boxes(P, raw, names):
    """{area name: box} of the areas a build would use."""
    areas = raw.get('areas', {})
    if names:
        missing = [n for n in names if n not in areas]
        if missing:
            raise SystemExit('the profile has no area %s (it has %s)' % (', '.join(missing), ', '.join(areas) or 'none'))
        areas = {n: areas[n] for n in names}
    elif P.build.get('mode') == 'area' and len(areas) > 1:
        areas = {}      # which area is picked is build.py's question; the grid box stands in
    boxes = {n: norm_box(a['bbox']) for n, a in areas.items() if a.get('bbox')}
    if not boxes and P.bbox:
        boxes = {P.name: norm_box(P.bbox)}
    return boxes


def run_checks(args, build, quick=False):
    """Every check for these flags, as a list of Result. `build` is the build.py module. `quick` keeps
    the ones a build start needs: tools, base card, its CWS_SYS when a cws_url is set, consent tool
    and an extract that is named."""
    import clarion_profile
    P = clarion_profile.load(args['profile']) if 'profile' in args else clarion_profile.default()
    mode = P.build.get('mode', 'generate')
    local = build.load_local(P, args.get('local'))
    raw = build.merge(P.raw, local)
    root = os.path.dirname(os.path.dirname(P.path)) if P.path else os.getcwd()
    units = raw.get('units', {})
    unit_names = [u for u in args.get('unit', '').split(',') if u]
    out_path = os.path.abspath(os.path.expanduser(args['out'])) if args.get('out') else None
    naming = raw.get('card_naming', {})
    if not unit_names and out_path and naming:
        m = re.match(r'%s-\d{3}-(%s)-' % (re.escape(naming.get('prefix', '')), '|'.join(naming.get('units', ['-']))),
                     os.path.basename(out_path))
        if m:
            unit_names = [m.group(1)]
    results = check_tools(build.pins())
    base = args.get('base')
    if base:
        base = os.path.abspath(os.path.expanduser(base))
    bases = []
    for i, u in enumerate(unit_names or [None]):
        b = base if i == 0 else None
        b = b or (units.get(u, {}).get('base') if u else None)
        bases.append((u, os.path.abspath(os.path.expanduser(b)) if b else None))
    info0 = None
    for u, b in bases:
        if b and os.path.isfile(b):
            try:
                info0 = info0 or cardinfo.read(b)
            except cardinfo.CardError:
                pass
        based = check_base(b, P.format, units, u)
        results += based
        if b and os.path.isfile(b) and not any(r.level == FAIL for r in based):
            # a unit's own value wins, as in the build; a country build has no unit name to look one up by
            own = units.get(u, {}) if u and mode != 'area' else {}
            results += check_cws_file(b, own.get('cws_url', raw.get('cws_url')), own.get('cws_apn', raw.get('cws_apn')))
        if u and units:
            results += check_consent_cmd(u, units.get(u, {}).get('consent_cmd'),
                                         units.get(u, {}).get('consent') == 'required')
    if P.build.get('point') and not P.fmt.refer_v5:
        results.append(Result(WARN, 'POI search', 'POINT is written for X08-02 cards only; on %s the build keeps '
                              'the card\'s POI search' % P.fmt.name,
                              'Nothing to do; POI search keeps the old data, so a POI may lead to the wrong road.'))
    # a country build reads its extract and data from the profile; the local file gives it the units only
    src = P.raw if mode == 'area' else raw
    pbf = args.get('osm') or (mode != 'area' and raw.get('data', {}).get('pbf') and data_path(raw['data']['pbf'], root)) or P.osm
    if quick:
        # a restamp or a map copy reads no extract; a build with none named fails in its own step
        if pbf and not args.get('no-extract'):
            results += check_osm(os.path.abspath(os.path.expanduser(pbf)), {}, float(args.get('max-age', DEFAULT_MAX_AGE)))
        return results
    card_bytes = os.path.getsize(base) if base and os.path.isfile(base) else (
        info0.size if info0 else GUESS_CARD)
    work = os.path.abspath(os.path.expanduser(args['work'])) if args.get('work') else os.path.abspath('build')
    out_dir = os.path.dirname(out_path) if out_path else os.getcwd()
    results += check_out_dir(out_dir)
    shares = False
    if base and os.path.isfile(base) and os.path.isdir(nearest(out_dir)):
        mounts = system_mounts()
        same = os.stat(base).st_dev == os.stat(nearest(out_dir)).st_dev
        shares = same and fs_type(base, mounts) in SHARING_FS
    work_gib = float(P.build.get('work_gb', WORK_GIB.get(mode, 1.0)))
    results += check_disk(mode, card_bytes, work, out_dir, shares, work_gib, cards=max(1, len(unit_names)))
    names = [n for n in args.get('area', '').split(',') if n]
    if pbf:
        pbf = os.path.abspath(os.path.expanduser(pbf))
    results += check_osm(pbf, area_boxes(P, raw, names), float(args.get('max-age', DEFAULT_MAX_AGE)))
    data = {k: data_path(v, root) for k, v in src.get('data', {}).items() if isinstance(v, str)}
    results += check_inputs(mode, data, src.get('addr', {}).get('source'))
    if mode == 'area':
        results += check_local_inputs(local)
    # a country build has no unit name to look a unit's own value up by
    cws = raw.get('cws_url') or (mode != 'area' and any(units.get(u, {}).get('cws_url') for u in unit_names))
    results += check_cws(cws)
    return results


def quick(args, build):
    """(text, failed) for the checks a build runs before it starts: only what is not OK is listed."""
    results = run_checks(args, build, quick=True)
    bad = [r for r in results if r.level != OK]
    return (render(bad).rsplit('\n\n', 1)[0] if bad else ''), any(r.level == FAIL for r in bad)


def render(results):
    lines = []
    for r in results:
        lines.append('%-5s %-13s %s' % (r.level, r.name, r.text))
        if r.level != OK and r.fix:
            lines.append('      Fix: %s' % r.fix)
    n = {k: sum(1 for r in results if r.level == k) for k in (OK, WARN, FAIL)}
    lines.append('')
    lines.append('%d ok, %d warnings, %d failures%s' % (n[OK], n[WARN], n[FAIL],
                                                      '; the build will not work yet' if n[FAIL] else ''))
    return '\n'.join(lines)


def main(argv, build):
    import cli_help
    cli_help.help_exit(__doc__)
    results = run_checks(parse(argv), build)
    print(render(results))
    return 1 if any(r.level == FAIL for r in results) else 0


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import build
    sys.exit(main(sys.argv[1:], build))
