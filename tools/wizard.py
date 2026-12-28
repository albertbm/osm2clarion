#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Set up a country update from a card image: the wizard behind `build.py init`.

    build.py init [--card IMAGE] [--country CODE|NAME] [--osm PBF] [--yes] [--no-doctor]
                  [--allow-neighbour CODE[,CODE]] [--cws-url URL] [--out IMAGE] [--local FILE]
                  [--data-dir DIR] [--local-dir DIR] [--index FILE] [--relation ID] [--iso NUMBER]
                  [--consent-tool PATH]

It reads the card, finds the country's Geofabrik extract (asking before it downloads), works out
the cells to rebuild and refuses when they overlap another country's, counts the addresses in
OSM, and writes local/NAME.profile.toml and local/NAME.toml. Then it runs `doctor` and prints
the build command. It builds nothing itself.

Every question has a flag. --yes takes each answer from the flags, from the file of an earlier
run (the newest local/*.toml with an [init] table, or --local FILE) or from what it detected, and
asks nothing. --no-doctor skips the check at the end.

    --card         the card image, read only
    --country      an ISO code (FI) or a Geofabrik name
    --osm          an extract you already have; nothing is downloaded
    --data-dir     where a download goes (default build/data)
    --local-dir    where the two files go (default local)
    --out          the image the printed command builds (default out/NAME-QY7.img)
    --cws-url      CARWINGS server URL; an empty value skips it
    --allow-neighbour  go on although the cells overlap that country's area
    --relation     OSM id of the country's boundary relation, when the extract has none
    --iso          ISO 3166 numeric code, for a country the built-in table lacks
    --index        a saved Geofabrik index-v1.json, instead of fetching one
    --consent-tool the consent tool (nissan-nav-tools), asked for on an e-NV200 (ME0) card only
"""
import argparse
import glob
import os
import shlex
import shutil
import sys
import tomllib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'addr'))
import cardinfo
import cells as cellmod
import doctor
import gen_profile
import geofab
import osm_cover

ROOT = gen_profile.ROOT
# ISO 3166 numeric codes, by alpha-2: the card's country field. Europe, where the databases are.
ISO_NUMERIC = {
    'AD': 20, 'AL': 8, 'AT': 40, 'AX': 248, 'BA': 70, 'BE': 56, 'BG': 100, 'BY': 112, 'CH': 756, 'CY': 196,
    'CZ': 203, 'DE': 276, 'DK': 208, 'EE': 233, 'ES': 724, 'FI': 246, 'FO': 234, 'FR': 250, 'GB': 826,
    'GG': 831, 'GI': 292, 'GR': 300, 'HR': 191, 'HU': 348, 'IE': 372, 'IM': 833, 'IS': 352, 'IT': 380,
    'JE': 832, 'LI': 438, 'LT': 440, 'LU': 442, 'LV': 428, 'MC': 492, 'MD': 498, 'ME': 499, 'MK': 807,
    'MT': 470, 'NL': 528, 'NO': 578, 'PL': 616, 'PT': 620, 'RO': 642, 'RS': 688, 'RU': 643, 'SE': 752,
    'SI': 705, 'SK': 703, 'SM': 674, 'TR': 792, 'UA': 804, 'VA': 336,
}


class Refuse(Exception):
    """The wizard stops here and says why; nothing past this point runs."""


class Env:
    """What the wizard touches outside itself, so a test can swap each piece."""

    def __init__(self, build=None, **over):
        self.build = build
        self.ask = input
        self.say = print
        self.fetch_index = geofab.fetch_index
        self.remote_size = geofab.remote_size
        self.download = geofab.download
        self.read_card = cardinfo.read
        self.card_tiles = self._card_tiles
        self.bbox_of = cellmod.bbox_of
        self.count = osm_cover.count
        self.find_relation = find_relation
        self.checks = lambda args: doctor.run_checks(args, self.build)
        self.free_bytes = lambda path: shutil.disk_usage(doctor.nearest(path)).free
        for k, v in over.items():
            if not hasattr(self, k):
                raise TypeError('no such hook: %s' % k)
            setattr(self, k, v)

    def _card_tiles(self, path):
        if self.build is None:
            raise TypeError('Env needs a build object or a card_tiles hook')
        return self.build.card_tiles(path)


def find_relation(pbf, iso2, name=None, iso2_sub=None, prefer_subregion=False):
    """The id of the admin_level 2 relation tagged with ISO code, or matching sub-region."""
    import osmium
    import osmium.filter
    import osmium.osm
    import unicodedata

    def _fold(txt):
        return ''.join(c for c in unicodedata.normalize('NFKD', txt or '') if not unicodedata.combining(c)).casefold().strip()

    def _parts(txt):
        return {_fold(p) for p in (txt or '').split('/') if _fold(p)} | ({_fold(txt)} if _fold(txt) else set())

    sub_set = set(iso2_sub) if isinstance(iso2_sub, list) else ({iso2_sub} if iso2_sub else set())
    want_name = _fold(name)
    by_country = None
    by_sub = None
    by_name = None
    flt = osmium.filter.KeyFilter('admin_level')
    for r in osmium.FileProcessor(pbf, osmium.osm.RELATION).with_filter(flt):
        t = r.tags
        if t.get('boundary') != 'administrative':
            continue
        if t.get('admin_level') == '2' and t.get('ISO3166-1') == iso2:
            if not prefer_subregion:
                return r.id
            if by_country is None:
                by_country = r.id
        if sub_set and t.get('ISO3166-2') in sub_set and by_sub is None:
            by_sub = r.id
        if want_name and t.get('admin_level') in ('3', '4', '5', '6') and by_name is None:
            if want_name in _parts(t.get('name')) or want_name in _parts(t.get('name:en')):
                by_name = r.id
    if prefer_subregion:
        return by_sub or by_name or by_country
    return by_country or by_sub or by_name


def parse(argv):
    ap = argparse.ArgumentParser(prog='build.py init', usage=(__doc__ or '').strip().splitlines()[0], add_help=False)
    for f in ('card', 'country', 'osm', 'data-dir', 'local-dir', 'out', 'cws-url', 'local', 'relation', 'iso',
              'index', 'consent-tool'):
        ap.add_argument('--' + f)
    ap.add_argument('--allow-neighbour', action='append', default=[])
    ap.add_argument('--yes', action='store_true')
    ap.add_argument('--no-doctor', action='store_true')
    a, rest = ap.parse_known_args(argv)
    if rest:
        raise SystemExit('init: unknown argument %s\n\n%s' % (rest[0], (__doc__ or '').strip()))
    return a


def human(n):
    return '%.1f GB' % (n / 1e9) if n >= 1e9 else '%.0f MB' % (n / 1e6)


class Session:
    """One run: the answers' sources in order flag, earlier file, detected default."""

    def __init__(self, args, env, earlier):
        self.a, self.env, self.earlier = args, env, earlier

    def say(self, *t):
        self.env.say(*t)

    def ask(self, flag, text, default=None, optional=False):
        """A flag's value, else the default under --yes, else the user's answer (Enter takes the default)."""
        v = getattr(self.a, flag)
        if v is not None:
            return v
        if self.a.yes:
            if default in (None, '') and optional:
                return ''
            if default in (None, ''):
                raise Refuse('--%s is needed: --yes asks nothing and there is no earlier answer.' % flag.replace('_', '-'))
            return default
        shown = ' [%s]' % default if default else ''
        try:
            got = self.env.ask('%s%s: ' % (text, shown)).strip()
        except EOFError:
            raise Refuse('Input ended before %s was answered.' % text.lower())
        return got or default or ''

    def yes(self, text, default=True):
        if self.a.yes:
            return default
        try:
            got = self.env.ask('%s [%s]: ' % (text, 'Y/n' if default else 'y/N')).strip().lower()
        except EOFError:
            raise Refuse('Input ended before a yes or no.')
        return default if not got else got.startswith('y')


def earlier_answers(a, local_dir):
    """The [init] table of --local FILE, else the newest local/*.toml that has one."""
    paths = [a.local] if a.local else sorted(glob.glob(os.path.join(local_dir, '*.toml')),
                                             key=os.path.getmtime, reverse=True)
    for p in paths:
        try:
            with open(p, 'rb') as f:
                d = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if 'init' in d:
            return dict(d['init'], cws_url=d.get('cws_url'))
    return {}


def index_bbox(feature):
    pts = [p for r in cellmod._rings(feature) for p in r]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def code_of(f):
    p = f['properties']
    return (p.get('iso3166-1:alpha2') or [p['id']])[0]


def card_step(s):
    e = s.env
    path = os.path.expanduser(s.ask('card', 'Card image', s.earlier.get('card')))
    if not os.path.isfile(path):
        raise Refuse('%s is not a file. Give the image of the whole card, not a device or a folder.' % path)
    try:
        info = e.read_card(path)
    except cardinfo.CardError as x:
        raise Refuse('%s is not a card image this tool can read: %s' % (path, x))
    if info.japanese:
        raise Refuse('Japanese cards are not supported.')
    if info.series not in gen_profile.FORMATS:
        raise Refuse('The card is not a QY7 or QY8 card, so nothing here can write it.')
    s.say('%s card, %s map %s, DATA VERSION %s, %d tiles.' % (
        info.series, info.market or 'unknown market', info.db_year or '', info.data_version or 'unknown', info.tiles))
    if info.series == 'QY8':
        s.say('Country updates are untested on QY8. Check the finished card on the unit before you rely on it.')
        s.say('POI search is not rebuilt on QY8; the card keeps its old POI data.')
        if not s.yes('Continue with a QY8 card?'):
            raise Refuse('Stopped. QY7 updates are the tested ones.')
    return os.path.abspath(path), info


def country_step(s, features):
    default = s.earlier.get('country')
    q = s.ask('country', 'Country to update (ISO code or name)', default)
    try:
        f = geofab.find(features, q)
    except geofab.GeofabError as x:
        raise Refuse('%s. Use a country with its own Geofabrik extract.' % x)
    p = f['properties']
    raw_iso2 = (p.get('iso3166-1:alpha2') or [None])[0]
    s.is_subregion = not bool(raw_iso2)
    iso2 = raw_iso2
    if not iso2 and not s.a.iso:
        raise Refuse('%s is not one country (no ISO code). Pick a country extract.' % p['name'])
    if not iso2:
        num_val = int(s.a.iso)
        iso2 = next((k for k, v in ISO_NUMERIC.items() if v == num_val), p['id'].upper()[:2])
    num = s.a.iso or ISO_NUMERIC.get(iso2)
    if not num:
        raise Refuse('No numeric code is known for %s. Pass --iso with its ISO 3166 number.' % iso2)
    return f, iso2, int(num)


def cells_step(s, f, bbox, tiles, name):
    """The cells for a bbox, clipping overseas extents to EUROPE_BOUNDS when continental land exists."""
    import clarion_profile
    hand = os.path.join(ROOT, 'profiles', gen_profile.slug(name) + '.toml')
    if not os.path.exists(hand):
        lo, hi = clarion_profile.EUROPE_BOUNDS[2] / 60, clarion_profile.EUROPE_BOUNDS[3] / 60
        if bbox[0] < lo or bbox[2] > hi:
            clipped = (max(bbox[0], lo), bbox[1], min(bbox[2], hi), bbox[3])
            if clipped[0] < clipped[2] and cellmod.land_cells(cellmod.cells_for_bbox(clipped, tiles), f):
                s.say('%s: clipped overseas extent to card database box (%g to %g E)' % (name, lo, hi))
                bbox = clipped
    try:
        gen_profile.check_box(name, bbox)
    except gen_profile.ProfileError as x:
        raise Refuse('%s. %s' % (x, 'profiles/%s.toml is a hand-made profile for it.' % os.path.basename(hand)[:-5]
                                 if os.path.exists(hand) else 'This wizard cannot do that country.'))
    cells = cellmod.cells_for_bbox(bbox, tiles)
    land = cellmod.land_cells(cells, f)
    if not land:
        raise Refuse('The card has no map tile in %s, so there is nothing to update. Adding a country is not '
                     'done by this wizard yet.' % name)
    dropped = [c for c in cells if c not in land]
    cells = land
    near = cellmod.neighbours(cells, s.features, f)
    by_id = {x['properties']['id']: x for x in s.features}
    allowed = {t.strip().lower() for v in s.a.allow_neighbour for t in v.split(',') if t.strip()}

    def top(k):
        """The widest neighbour that holds k: Norway for one of its regions."""
        while near[k]['parent'] in near:
            k = near[k]['parent']
        return k

    def ok(k):
        """Allowed by its id or code, or through a parent: allowing NO allows its regions."""
        while k:
            if k.lower() in allowed or (k in by_id and code_of(by_id[k]).lower() in allowed):
                return True
            k = by_id[k]['properties'].get('parent') if k in by_id else None
        return False
    left = {k: v for k, v in near.items() if not ok(k)}
    if left:
        tops = list(dict.fromkeys(top(k) for k in left))
        names = ', '.join('%s (%s)' % (near[k]['name'], code_of(by_id[k])) for k in tops)
        raise Refuse(
            "%s's cells overlap the areas of %s.\n"
            "Rebuilding a cell from one extract removes every road in it, the neighbour's too, and nothing puts "
            "them back. The check compares areas, not roads: the overlap can be open sea.\n"
            "Merging extracts is not supported yet. If the overlap is sea only, or you accept gaps there, "
            "run again with --allow-neighbour %s"
            % (name, names, ','.join(code_of(by_id[k]) for k in tops)))
    near = {k: v for k, v in near.items() if k == top(k)}
    return cells, [v['name'] for v in near.values()], dropped


def extract_step(s, f, iso2):
    """The extract's path: the user's file, a download that was there already, or a new download."""
    e = s.env
    if s.a.osm or (s.a.yes and s.earlier.get('osm') and os.path.isfile(s.earlier['osm'])):
        path = os.path.expanduser(s.a.osm or s.earlier['osm'])
        if not os.path.isfile(path):
            raise Refuse('No such extract: %s' % path)
        return os.path.abspath(path)
    data = os.path.abspath(os.path.expanduser(s.a.data_dir or os.path.join(ROOT, 'build', 'data')))
    dest = os.path.join(data, os.path.basename(geofab.path(f)))
    if os.path.exists(dest):
        s.say('%s is already there and is used as it is.' % dest)
        return dest
    try:
        size = geofab.size(f) or e.remote_size(geofab.url(f))
    except OSError:
        size = None
    free = e.free_bytes(data)
    if size and free < 2 * size:
        raise Refuse('The extract is %s and %s is free in %s. Free some space or pass --data-dir.'
                     % (human(size), human(free), data))
    if not s.yes('Download %s extract (%s) to %s?' % (f['properties']['name'], human(size) if size else 'size unknown', data)):
        raise Refuse('No extract. Download it yourself and pass --osm FILE.')
    os.makedirs(data, exist_ok=True)
    seen = [-1]

    def progress(done):
        pct = done * 10 // size if size else done >> 27
        if pct != seen[0]:
            seen[0] = pct
            s.say('  %s%s' % (human(done), ' of %s' % human(size) if size else ''))
    try:
        e.download(geofab.url(f), dest, progress=progress)
    except (geofab.GeofabError, OSError) as x:
        raise Refuse('The download failed: %s. Run again to resume it.' % x)
    return dest


def relation_step(s, pbf, iso2, name):
    prefer_sub = getattr(s, 'is_subregion', False)
    iso2_sub = s.feature['properties'].get('iso3166-2') if hasattr(s, 'feature') else None
    rel = s.a.relation
    if not rel and prefer_sub:
        rel = find_relation(pbf, iso2, name=name, iso2_sub=iso2_sub, prefer_subregion=True)
    if not rel:
        rel = s.env.find_relation(pbf, iso2)
    if not rel and hasattr(s, 'feature'):
        try:
            rel = find_relation(pbf, iso2, name=name, iso2_sub=iso2_sub)
        except TypeError:
            rel = None
    if rel:
        return int(rel)
    s.say('The extract holds no boundary relation tagged %s.' % iso2)
    return int(s.ask('relation', 'OSM relation id of the %s boundary' % name, s.earlier.get('relation')))


def address_step(s, pbf, iso2):
    c = s.env.count(pbf)
    pct, warn = osm_cover.report(c)
    s.say('%d of %d buildings have an address in OSM (%s). Street search is built from them.'
          % (c.addressed, c.buildings, pct))
    if warn:
        s.say('Warning: ' + warn)
    reg = osm_cover.register_for(iso2)
    if reg:
        s.say('A register exists: %s, %s, reader "%s". init does not use it yet; see docs/ADDRESS-IMPORT.md.'
              % (reg[1], reg[2], reg[0]))


def cws_step(s):
    if s.a.cws_url is None:
        s.say('The factory CARWINGS server is gone, so the card\'s update points nowhere unless you run one.')
    if s.a.yes and s.a.cws_url is None:
        return s.earlier.get('cws_url')
    v = s.ask('cws_url', 'CARWINGS server URL (Enter to skip)', s.earlier.get('cws_url'))
    return v.strip() or None


def is_me0(info):
    return info.series == 'QY8' and gen_profile.unit_for(info) == 'ME0'


def consent_step(s, info):
    """The consent tool's path for an ME0 card, or None. Other units need none and are not asked."""
    if not is_me0(info):
        return None
    s.say('An e-NV200 (ME0) unit asks for telematics consent at every start until the card carries a patch. '
          'The consent tool of nissan-nav-tools (github.com/albertbm/nissan-nav-tools) writes it into the '
          'finished image.')
    v = os.path.expanduser(s.ask('consent_tool', 'Path to the consent tool (Enter to skip)',
                                 s.earlier.get('consent_tool'), optional=True).strip())
    if not v:
        s.say('No consent tool: the ME0 setup check will fail until you set consent_cmd in the local file.')
        return None
    return shutil.which(v) or os.path.abspath(v)


def relpath(p):
    r = os.path.relpath(p, ROOT)
    return p if r.startswith('..') else r


def run(argv, build):
    import cli_help
    cli_help.help_exit(__doc__)
    return main_env(argv, Env(build))


def main_env(argv, env):
    a = parse(argv)
    local_dir = os.path.abspath(os.path.expanduser(a.local_dir or os.path.join(ROOT, 'local')))
    s = Session(a, env, earlier_answers(a, local_dir))
    try:
        return wizard(s, local_dir)
    except Refuse as x:
        env.say(str(x))
        return 1


def wizard(s, local_dir):
    e, a = s.env, s.a
    card, info = card_step(s)
    index = a.index or e.fetch_index(os.path.join(ROOT, 'build', 'geofabrik-index.json'))
    s.features = geofab.load_index(index)
    f, iso2, num = country_step(s, s.features)
    s.feature = f
    name = f['properties']['name']
    tiles = e.card_tiles(card)
    cells_step(s, f, index_bbox(f), tiles, name)      # refuse before a large download, not after
    pbf = extract_step(s, f, iso2)
    bbox = e.bbox_of(pbf)
    cells, near, dropped = cells_step(s, f, bbox, tiles, name)
    if dropped:
        s.say('Left out, no land of %s: %s.' % (name, ' '.join(dropped)))
    s.say('%s: %d cells to rebuild, %s.' % (name, len(cells), ' '.join(cells)))
    if near:
        s.say('Allowed: %s. Their roads in the shared cells are removed and not rebuilt, so the card has gaps '
              'there.' % ', '.join(near))
    rel = relation_step(s, pbf, iso2, name)
    address_step(s, pbf, iso2)
    tool = consent_step(s, info)
    cws = cws_step(s)
    key = gen_profile.slug(name)
    out = a.out or s.earlier.get('out') or os.path.join('out', '%s-%s.img' % (key, info.series.lower()))
    local = os.path.join(local_dir, key + '.toml')
    import clarion_profile
    lo, hi = clarion_profile.EUROPE_BOUNDS[2] / 60, clarion_profile.EUROPE_BOUNDS[3] / 60
    bbox = (max(bbox[0], lo), bbox[1], min(bbox[2], hi), bbox[3])
    try:
        prof = gen_profile.profile_data(info, name, num, [rel], cells, bbox, relpath(pbf),
                                        local=relpath(local))
    except gen_profile.ProfileError as x:
        raise Refuse(str(x))
    ldata = gen_profile.local_data(info, card, tool)
    if cws:
        ldata = dict({'cws_url': cws}, **ldata)
    ldata['init'] = {'card': card, 'country': iso2, 'osm': pbf, 'out': out, 'relation': rel}
    if tool:
        ldata['init']['consent_tool'] = tool
    if os.path.exists(local) and not a.yes and not s.yes('Replace %s from an earlier run?' % relpath(local)):
        raise Refuse('Nothing written.')
    paths = gen_profile.write(prof, ldata, local_dir)
    s.say('Wrote %s.' % ' and '.join(relpath(p) for p in paths))
    cmd = ['./build.py', '--profile', relpath(paths[0]), '--base', card, '--out', out]
    code = 0
    if not a.no_doctor:
        s.say('\nChecking the setup:')
        chk = {'profile': paths[0], 'base': card, 'out': os.path.abspath(out), 'osm': pbf, 'local': paths[1]}
        if info.series == 'QY8':
            chk['unit'] = gen_profile.unit_for(info)
        results = e.checks(chk)
        s.say(doctor.render(results))
        code = 1 if any(r.level == doctor.FAIL for r in results) else 0
    s.say('\n%s' % ('Fix the failures above, then build with:' if code else 'To build the card, run:'))
    s.say('  ' + ' '.join(shlex.quote(c) for c in cmd))
    if cws:
        s.say('The build writes the CARWINGS URL to the card (its cws step).')
    if tool:
        s.say('The country build does not run the consent step. When it has finished, run:\n  %s'
              % gen_profile.consent_cmd(tool).replace('{img}', shlex.quote(out)))
    s.say('A country the size of Finland takes hours and about %.1f GiB of work space.'
          % doctor.WORK_GIB['area'])
    return code


if __name__ == '__main__':
    import cli_help
    cli_help.help_exit(__doc__)
    sys.path.insert(0, ROOT)
    import build
    sys.exit(run(sys.argv[1:], build))
